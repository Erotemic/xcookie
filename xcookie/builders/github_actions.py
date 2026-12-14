from __future__ import annotations

from typing import (
    Any,
    Mapping,
    MutableMapping,
    MutableSequence,
    Sequence,
    TypeAlias,
    cast,
)

import ubelt as ub

from xcookie.builders import ci_model, common_ci
from xcookie.builders.action_versions import ACTION_VERSIONS
from xcookie.builders.ci_plan import (
    CIArtifact,
    CIPlan,
    CISourceCheck,
    WorkspaceMember,
)
from xcookie.publishing import trusted_publishing_enabled
from xcookie.util_yaml import Yaml

# Type alias for json / yaml data structure
JSON_Terminal: TypeAlias = str | int | float | bool | None
JSON_MutableSequence: TypeAlias = MutableSequence['JSON_Mutable']
JSON_MutableMapping: TypeAlias = MutableMapping[str, 'JSON_Mutable']
JSON_Mutable: TypeAlias = (
    JSON_Terminal | JSON_MutableSequence | JSON_MutableMapping
)

JSON_Sequence: TypeAlias = Sequence['JSON']
JSON_Mapping: TypeAlias = Mapping[str, 'JSON']
JSON: TypeAlias = JSON_Terminal | JSON_Sequence | JSON_Mapping


class GitHubActionsRenderer:
    """Render GitHub Actions workflows from a provider-neutral CI plan."""

    def __init__(self, applier, plan: CIPlan | None = None):
        self.applier = applier
        self.plan = (
            plan if plan is not None else common_ci.make_ci_plan(applier)
        )

    def render_default(self) -> str:
        """Render the default GitHub workflow.

        The historical default workflow is the test workflow.  Keep that policy
        here so module-level wrappers are thin aliases around the renderer.
        """
        return self.render_tests()

    def render_tests(self) -> str:
        name, jobs = _collect_test_jobs(self.applier, self.plan)
        on_lines, concurrency_lines = _normal_validation_triggers(self.applier)
        return _render_workflow_text(
            name,
            on_lines,
            jobs,
            footer='',
            concurrency_lines=concurrency_lines,
        )

    def render_checks(self) -> str:
        """Render project-owned source checks in their own workflow."""
        name, jobs = _collect_source_check_jobs(self.applier, self.plan)
        on_lines, concurrency_lines = _normal_validation_triggers(self.applier)
        on_lines = ub.codeblock(on_lines).strip() + '\nworkflow_dispatch:'
        return _render_workflow_text(
            name,
            on_lines,
            jobs,
            footer='',
            concurrency_lines=concurrency_lines,
        )

    def render_release(self) -> str:
        name, jobs, release_build_needs = _collect_release_jobs(
            self.applier, self.plan
        )

        release_artifacts = tuple(
            artifact for artifact in self.plan.ci_artifacts if artifact.release
        )
        if self.applier.config['deploy']:
            jobs['test_deploy'] = build_deploy(
                self.applier,
                mode='test',
                needs=release_build_needs,
                release_artifacts=release_artifacts,
                workspace_members=self.plan.workspace_members,
            )
            jobs['live_deploy'] = build_deploy(
                self.applier,
                mode='live',
                needs=release_build_needs,
                release_artifacts=release_artifacts,
                workspace_members=self.plan.workspace_members,
            )
            jobs['release'] = build_github_release(
                self.applier,
                needs=['live_deploy'],
                release_artifacts=release_artifacts,
                workspace_members=self.plan.workspace_members,
            )

        # IMPORTANT RELEASE POLICY:
        # Live publication is branch-driven and provider-neutral:
        # `git push <remote> main:release` is the release operation whether
        # <remote> is GitHub or GitLab. Pushes to the default branch
        # intentionally enter this release workflow and, when deployment is
        # enabled, publish the resulting artifacts to TestPyPI. This is a
        # deliberate continuous packaging smoke test of the same build/sign/
        # trusted-publishing path used before a live release. Do not remove
        # the default branch trigger or make TestPyPI dispatch-only unless
        # intentionally changing this release policy. Tags are outputs of a
        # live release, never workflow entry points.
        defaultbranch = self.applier.config['defaultbranch']
        release_branches = ub.oset([defaultbranch, 'main', 'release'])
        release_branches_str = ', '.join(release_branches)
        on_lines = f"""
        # MAINTAINER INTENT: pushes to the default branch intentionally enter
        # this release workflow. With deployment enabled, test_deploy publishes
        # those artifacts to TestPyPI so every mainline merge exercises the
        # release packaging/signing/trusted-publishing path before promotion.
        # Do not make TestPyPI manual-only or remove the default-branch trigger
        # unless intentionally changing that release policy.
        push:
          branches: [ {release_branches_str} ]
        workflow_dispatch:
          inputs:
            publish_target:
              description: Optional non-production publish target
              required: true
              default: build-only
              type: choice
              options:
                - build-only
                - testpypi
        """
        footer = _build_github_footer(self.applier)
        return _render_workflow_text(name, on_lines, jobs, footer=footer)


def _normal_validation_triggers(applier) -> tuple[str, str]:
    """Shared trigger/concurrency policy for tests and source checks."""
    defaultbranch = applier.config['defaultbranch']
    run_on_branches = ub.oset([defaultbranch, 'main'])
    run_on_branches_str = ', '.join(run_on_branches)
    on_lines = f"""
    push:
      # Restricting push triggers to the default branch avoids running
      # validation twice (push + pull_request events) for every push to a PR
      # branch. Feature branches are covered by pull_request; release refs are
      # handled by release.yml.
      branches: [ {run_on_branches_str} ]
    pull_request:
      branches: [ {run_on_branches_str} ]
    """
    concurrency_lines = """
    group: ${{ github.workflow }}-${{ github.ref }}
    cancel-in-progress: true
    """
    return on_lines, concurrency_lines


def _action_ref(name: str) -> str:
    """Return the pinned GitHub Action ref for an ``owner/repo`` name."""
    return f'{name}@{ACTION_VERSIONS[name]}'


def _version_assign_command(applier, varname: str = 'VERSION') -> str:
    """Return a shell command that assigns the project version."""
    return common_ci.make_project_version_assignment(applier, varname)


def _setup_python_inputs(
    configured_version: str, *, rendered_version: str | None = None
) -> dict[str, str]:
    """Build setup-python inputs, including prerelease resolution flags."""
    from xcookie.constants import is_prerelease_python_version

    inputs = {
        'python-version': rendered_version or configured_version,
    }
    if is_prerelease_python_version(configured_version):
        inputs['allow-prereleases'] = 'true'
        inputs['check-latest'] = 'true'
    return inputs


class Actions:
    """
    Help build Github Action JSON objects

    Example:
        >>> from xcookie.builders.github_actions import Actions
        >>> import types
        >>> for attr_name in dir(Actions):
        >>>     if not attr_name.startswith('_'):
        >>>         attr = getattr(Actions, attr_name)
        >>>         if isinstance(attr, types.MethodType):
        >>>             print(attr_name)
        >>>             action = attr()

    Example:
        >>> action = Actions.codecov_action(Yaml.coerce(
            '''
            name: Codecov Upload
            with:
              file: ./coverage.xml
              token: ${{ secrets.CODECOV_TOKEN }}
            '''))
        >>> print(type(action))
        >>> print(f'action = {ub.urepr(action, nl=1)}')
    """

    action_versions = {
        'checkout': _action_ref('actions/checkout'),
        'setup-python': _action_ref('actions/setup-python'),
    }

    @classmethod
    def _available_action_methods(Actions):
        import types

        for attr_name in dir(Actions):
            if not attr_name.startswith('_'):
                attr = getattr(Actions, attr_name)
                if isinstance(attr, types.MethodType):
                    if attr.__self__ is Actions:
                        yield attr

    @classmethod
    def _check_for_updates(Actions):
        # List all actions
        # https://api.github.com/repos/pypa/cibuildwheel/releases/latest
        import requests

        update_lines = []
        for attr in Actions._available_action_methods():
            action = attr()
            if 'uses' in action:
                suffix, current = action['uses'].split('@')
                url = f'https://api.github.com/repos/{suffix}/releases/latest'
                resp = requests.get(url)
                data = resp.json()
                latest = data['tag_name']
                if current != latest:
                    update_line = f'Update: {suffix} from {current} to {latest}'
                    update_lines.append(update_line)
                    print(update_line)
                    print('data = {}'.format(ub.urepr(data, nl=1)))
        print('\n'.join(update_lines))

    @classmethod
    def action(cls, *args, **kwargs) -> JSON_Mapping:
        """
        The generic action.

        TODO: support commented YAML maps
        """
        action = ub.udict(kwargs.copy())
        for _ in args:
            if _ is not None:
                action.update(_)
        if 'name' in action:
            reordered = action & ['name', 'uses']  # type: ignore
            action = reordered | (action - reordered)
        return dict(action)

    @classmethod
    def checkout(cls, *args, **kwargs) -> JSON_Mapping:
        return cls.action(
            {
                'name': 'Checkout source',
                'uses': _action_ref('actions/checkout'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def setup_python(cls, *args, **kwargs) -> JSON_Mapping:
        return cls.action(
            {
                'name': 'Setup Python',
                'uses': _action_ref('actions/setup-python'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def codecov_action(cls, *args, **kwargs) -> JSON_Mapping:
        """
        References:
            https://github.com/codecov/codecov-action
        """
        return cls.action(
            {
                'uses': _action_ref('codecov/codecov-action'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def combine_coverage(cls, *args, **kwargs) -> JSON_Mapping:
        return cls.action(
            {
                'name': 'Combine coverage Linux',
                'if': "runner.os == 'Linux'",
                'run': ub.codeblock(
                    """
                echo '############ PWD'
                pwd
                cp .wheelhouse/.coverage* . || true
                ls -al
                uv pip install coverage[toml] | pip install coverage[toml]
                echo '############ combine'
                coverage combine . || true
                echo '############ XML'
                coverage xml -o ./coverage.xml || true
                echo '### The cwd should now have a coverage.xml'
                ls -altr
                pwd
                """
                ),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def upload_artifact(cls, *args, **kwargs) -> JSON_Mapping:
        return cls.action(
            {
                'uses': _action_ref('actions/upload-artifact')
                # Rollback to 3.x due to
                # https://github.com/actions/upload-artifact/issues/478
                # todo: migrate
                # https://github.com/actions/upload-artifact/blob/main/docs/MIGRATION.md#multiple-uploads-to-the-same-named-artifact
                # 'uses': 'actions/upload-artifact@v3.1.3'
            },
            *args,
            **kwargs,
        )

    @classmethod
    def download_artifact(cls, *args, **kwargs) -> JSON_Mapping:
        return cls.action(
            {
                'uses': _action_ref('actions/download-artifact'),
                # 'uses': 'actions/download-artifact@v2.1.1',
            },
            *args,
            **kwargs,
        )

    @classmethod
    def msvc_dev_cmd(
        cls, *args, osvar=None, bits=None, test_condition=None, **kwargs
    ) -> JSON_Mapping:
        if osvar is not None:
            # hack, just keep it this way for now
            windows_con = "${{ startsWith(matrix.os, 'windows-') }}"
            if bits == 32:
                # windows_con = "matrix.os == 'windows-latest'"  # OLD
                # FIXME; we dont want to rely on the cibw_skip variable
                # kwargs['if'] = "matrix.os == 'windows-latest' && matrix.cibw_skip == '*-win_amd64'"
                if test_condition is not None:
                    kwargs['if'] = windows_con + ' && ' + test_condition
                else:
                    kwargs['if'] = windows_con
            else:
                if test_condition is not None:
                    kwargs['if'] = windows_con + ' && ' + test_condition
                else:
                    kwargs['if'] = windows_con

        if bits is None:
            name = 'Enable MSVC'
        else:
            name = rf'Enable MSVC {bits}bit'
            if str(bits) == '64':
                # As noted in msvc-dev-cmd #90 (and the Action docs), it currently
                # # assumes `arch=x64`, so we have to manually set it here...
                kwargs['with'] = {
                    'arch': "${{ contains(matrix.os, 'arm') && 'arm64' || 'x64' }}",
                }
            elif str(bits) == '32':
                kwargs['with'] = {'arch': 'x86'}
            else:
                raise NotImplementedError(str(bits))

        return cls.action(
            {
                'name': name,
                'uses': _action_ref('ilammy/msvc-dev-cmd'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def setup_qemu(cls, *args, sensible=False, **kwargs) -> JSON_Mapping:
        if sensible:
            kwargs.update(
                {
                    'if': "runner.os == 'Linux' && matrix.arch != 'auto'",
                    'with': {'platforms': 'all'},
                }
            )

        # Emulate aarch64 ppc64le s390x under linux
        return cls.action(
            {
                'name': 'Set up QEMU',
                'uses': _action_ref('docker/setup-qemu-action'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def setup_xcode(cls, *args, sensible=False, **kwargs) -> JSON_Mapping:
        if sensible:
            kwargs.update(
                {
                    'if': "matrix.os == 'macOS-latest'",
                    'with': {'xcode-version': 'latest-stable'},
                }
            )

        # Emulate aarch64 ppc64le s390x under linux
        return cls.action(
            {
                'name': 'Install Xcode',
                'uses': _action_ref('maxim-lobanov/setup-xcode'),
            },
            *args,
            **kwargs,
        )

    @classmethod
    def setup_ipfs(cls, *args, **kwargs) -> JSON_Mapping:
        # https://github.com/marketplace/actions/ipfs-setup-action
        return cls.action(
            {
                'name': 'Set up IPFS',
                'uses': _action_ref('ibnesayeed/setup-ipfs'),
                'with': {
                    'ipfs_version': '0.14.0',
                    'run_daemon': True,
                },
            },
            *args,
            **kwargs,
        )

    @classmethod
    def cibuildwheel(cls, *args, sensible=False, **kwargs):
        if sensible:
            kwargs.update(
                {
                    'with': {
                        'output-dir': 'wheelhouse',
                        'config-file': 'pyproject.toml',
                    },
                    'env': {
                        # 'CIBW_BUILD_VERBOSITY': 1,
                        'CIBW_SKIP': '${{ matrix.cibw_skip }}',
                        # We're building on Windows-x64, so ARM64 wheels can't be tested
                        # locally by `cibuildwheel` (don't worry, we're testing them
                        # later though in `test_binpy_wheels`)
                        'CIBW_TEST_SKIP': '*-win_arm64',
                        # 'CIBW_BUILD': '${{ matrix.cibw_build }}',
                        # 'CIBW_TEST_REQUIRES': '-r requirements/tests.txt'0
                        # 'CIBW_TEST_COMMAND': 'python {project}/run_tests.py',
                        # configure cibuildwheel to build native archs ('auto'), or emulated ones
                        'CIBW_ARCHS_LINUX': '${{ matrix.arch }}',
                        'PYTHONUTF8': '1',  # for windows
                        # TODO: only include this if we are building on windows arm
                        # `msvc-dev-cmd` sets this envvar, which interferes with
                        # cross-architecture building...
                        # just let `cibuildwheel` handle that
                        'VSCMD_ARG_TGT_ARCH': '',
                    },
                }
            )

        # Emulate aarch64 ppc64le s390x under linux
        return cls.action(
            {
                'name': 'Build binary wheels',
                # 'uses': 'pypa/cibuildwheel@v2.16.2',
                # 'uses': 'pypa/cibuildwheel@v2.17.0',
                # 'uses': 'pypa/cibuildwheel@v2.21.0',
                'uses': _action_ref('pypa/cibuildwheel'),
            },
            *args,
            **kwargs,
        )


def _render_workflow_text(
    name, on_lines, jobs, footer='', concurrency_lines=None
):
    if name.endswith('Release'):
        workflow_kind = 'release'
    elif name == 'SourceChecks':
        workflow_kind = 'checks'
    else:
        workflow_kind = 'tests'
    header = ub.codeblock(
        f"""
        # This workflow is autogenerated by xcookie.
        # File kind: {workflow_kind}
        # For more information see: https://help.github.com/actions/language-and-framework-guides/using-python-with-github-actions
        # Based on ~/code/xcookie/xcookie/builders/github_actions.py
        # See: https://github.com/Erotemic/xcookie

        name: {name}
        """
    ).rstrip()

    on_text = ub.indent(ub.codeblock(on_lines).strip(), '  ')
    concurrency_text = ''
    if concurrency_lines:
        concurrency_text = '\n\nconcurrency:\n' + ub.indent(
            ub.codeblock(concurrency_lines).strip(), '  '
        )

    walker = ub.IndexableWalker(jobs)
    for p, v in walker:  # type: ignore
        k = p[-1]
        if k == 'run' and isinstance(v, list):
            walker[p] = '\n'.join(v)

    body = {'jobs': jobs}
    text = (
        header
        + '\n\non:\n'
        + on_text
        + concurrency_text
        + '\n\n'
        + Yaml.dumps(body)
        + '\n\n'
        + footer
    )
    return text.rstrip() + '\n'


def _normalize_cibuildwheel_skip_selector(selector: str) -> str:
    selector = selector.strip()
    if not selector:
        return selector
    if '{' not in selector and '}' not in selector:
        return selector
    if selector.count('{') != selector.count('}'):
        raise ValueError(f'Unbalanced cibuildwheel skip selector: {selector!r}')
    if selector.count('{') != 1 or selector.count('}') != 1:
        raise ValueError(
            f'Unsupported cibuildwheel skip selector: {selector!r}'
        )
    lpos = selector.index('{')
    rpos = selector.index('}')
    if rpos < lpos:
        raise ValueError(
            f'Unsupported cibuildwheel skip selector: {selector!r}'
        )
    inner = selector[lpos + 1 : rpos]
    if not inner or '{' in inner or '}' in inner:
        raise ValueError(
            f'Unsupported cibuildwheel skip selector: {selector!r}'
        )
    options = [part.strip() for part in inner.split(',') if part.strip()]
    if not options:
        raise ValueError(
            f'Unsupported cibuildwheel skip selector: {selector!r}'
        )
    if len(options) == 1:
        return selector[:lpos] + options[0] + selector[rpos + 1 :]
    return selector


def _normalize_cibuildwheel_skip_string(skip: str) -> str:
    if not skip:
        return skip
    parts = [
        _normalize_cibuildwheel_skip_selector(part) for part in skip.split()
    ]
    return ' '.join(parts)


def _matrix_needs_qemu(matrix: Mapping[str, JSON]) -> bool:
    arches: list[JSON] = []

    matrix_arches = matrix.get('arch', None)
    if isinstance(matrix_arches, Sequence) and not isinstance(
        matrix_arches, (str, bytes)
    ):
        matrix_arches = cast(Sequence[JSON], matrix_arches)
        arches.extend(matrix_arches)

    matrix_include = matrix.get('include', None)
    if isinstance(matrix_include, Sequence) and not isinstance(
        matrix_include, (str, bytes)
    ):
        include_items = cast(Sequence[Mapping[str, JSON]], matrix_include)
        for item in include_items:
            if 'arch' in item:
                arches.append(item['arch'])

    return any(str(arch) not in {'auto', 'auto64', 'native'} for arch in arches)


def _build_github_footer(self):
    use_trusted_publishing = trusted_publishing_enabled(
        self.config, 'github'
    )
    ci_gpg_transport = self.config.get(
        'ci_gpg_secret_transport', 'encrypted_repo'
    )
    use_direct_gpg = ci_gpg_transport == 'direct_ci'
    enable_gpg = self.config['enable_gpg']

    if use_trusted_publishing:
        from urllib.parse import quote

        from packaging.utils import canonicalize_name

        github_url = self.config.get('github_url', None)
        if github_url:
            from xcookie.vcs.url import GitURL

            github_url = GitURL(github_url).to_https()
            github_info = github_url.info
            host = 'https://' + github_info['host']
            group = github_info['group']
            repo_name = github_info['repo_name'].removesuffix('.git')
        else:
            host = self.remote_info.get('host', 'https://github.com')
            if not str(host).startswith(('http://', 'https://')):
                host = 'https://' + str(host)
            group = self.remote_info.get('group', '<OWNER>')
            repo_name = self.remote_info.get('repo_name', self.repo_name)
        repo_url = f'{host}/{group}/{repo_name}'
        workflow_relpath = '.github/workflows/release.yml'
        workflow_basename = ub.Path(workflow_relpath).name
        workflow_filename = 'release.yml'
        defaultbranch = self.config.get('defaultbranch', 'main')

        project_name = canonicalize_name(self.pkg_name)
        project_name_quoted = quote(project_name, safe='')

        pypi_project_url = (
            f'https://pypi.org/manage/project/'
            f'{project_name_quoted}/settings/publishing/'
        )
        testpypi_project_url = (
            f'https://test.pypi.org/manage/project/'
            f'{project_name_quoted}/settings/publishing/'
        )

        footer_text = ub.codeblock(
            f"""
            Trusted publishing setup checklist

            This release workflow file:
              {workflow_relpath}
            Workflow page:
              {repo_url}/actions/workflows/{workflow_filename}
            Workflow source:
              {repo_url}/blob/{defaultbranch}/{workflow_relpath}
            GitHub environments:
              {repo_url}/settings/environments

            Official references:
              https://docs.pypi.org/trusted-publishers/
              https://docs.pypi.org/trusted-publishers/using-a-publisher/
              https://docs.pypi.org/trusted-publishers/security-model/
              https://docs.github.com/actions/deployment/security-hardening-your-deployments/about-security-hardening-with-openid-connect
              https://docs.github.com/actions/deployment/targeting-different-environments/using-environments-for-deployment

            If trusted publishing is not configured yet:

              1. In GitHub, create or review these protected environments:
                   - testpypi
                   - pypi
                 URL:
                   {repo_url}/settings/environments

                Some xcookie setups will expect a setup like:

                   - testpypi:
                       * environment name: testpypi
                       * used automatically for default-branch packaging smoke tests
                         and optionally for explicit workflow_dispatch probes
                       * usually no manual approval is needed
                       * this environment is never part of a live release push

                   - pypi:
                       * environment name: pypi
                       * use for real releases only
                       * require manual approval / required reviewers
                       * prevent self-review if your org supports it
                       * restrict deployments to the exact release branch

                   - do not put TWINE_* secrets in these environments when using
                     trusted publishing

                   - if enable_gpg=true and ci_gpg_secret_transport=encrypted_repo:
                     store CI_SECRET as an environment secret (not repo-wide)
                   - if enable_gpg=true and ci_gpg_secret_transport=direct_ci:
                     store GPG_SECRET_SIGNING_SUBKEY_B64, GPG_PUBLIC_KEY_B64, and
                     GPG_OWNER_TRUST_B64 as environment secrets; no CI_SECRET needed

              2. In PyPI, add a trusted publisher for this project:
                   owner: {group}
                   repository: {repo_name}
                   workflow filename: {workflow_basename}
                   environment: pypi
                 Project publishing page:
                   {pypi_project_url}
                 Account publishing page:
                   https://pypi.org/manage/account/publishing/

                 If workspace_members publishes additional distributions,
                 register this same repository/workflow/environment tuple as a
                 trusted publisher for each workspace PyPI project as well.

              3. In TestPyPI, add a trusted publisher for this project:
                   owner: {group}
                   repository: {repo_name}
                   workflow filename: {workflow_basename}
                   environment: testpypi
                 Project publishing page:
                   {testpypi_project_url}
                 Account publishing page:
                   https://test.pypi.org/manage/account/publishing/

            Notes:
              - Keep the workflow filename stable after registration.
              - The PyPI/TestPyPI project pages may not exist until the project
                exists there; use the account publishing pages for pending publishers.
              - Trusted publishing removes TWINE_* secrets.
              - When enable_gpg=true and ci_gpg_secret_transport="encrypted_repo":
                CI_SECRET is still required (environment-scoped to pypi/testpypi).
              - When enable_gpg=true and ci_gpg_secret_transport="direct_ci":
                GPG_SECRET_SIGNING_SUBKEY_B64, GPG_PUBLIC_KEY_B64, and GPG_OWNER_TRUST_B64
                are required (environment-scoped to pypi/testpypi). No CI_SECRET.
            """
        )

        footer = ub.indent(footer_text, '# ').rstrip()
        footer = '###\n' + footer
        footer_lines = [line.strip() for line in footer.splitlines()]

        if 'erotemic' in self.tags:
            footer_lines.extend(
                [
                    '#',
                    '# Local act note:',
                    '#   Trusted publishing cannot be fully emulated with local act secrets.',
                    '#   The local approximation is to run the signing / build portions only.',
                    '#   load_secrets',
                    '#   unset GITHUB_TOKEN',
                    '#   $HOME/.local/opt/act/act \\',
                ]
            )
            if enable_gpg and use_direct_gpg:
                footer_lines.extend(
                    [
                        '#       --secret=GPG_SECRET_SIGNING_SUBKEY_B64=$GPG_SECRET_SIGNING_SUBKEY_B64 \\',
                        '#       --secret=GPG_PUBLIC_KEY_B64=$GPG_PUBLIC_KEY_B64 \\',
                        '#       --secret=GPG_OWNER_TRUST_B64=$GPG_OWNER_TRUST_B64',
                    ]
                )
            else:
                footer_lines.extend(
                    [
                        '#       --secret=EROTEMIC_CI_SECRET=$EROTEMIC_CI_SECRET',
                    ]
                )

        footer = '\n'.join(footer_lines)
    elif 'erotemic' in self.tags and use_direct_gpg:
        footer = ub.codeblock(
            r"""
            ###
            # Unfortunately we cant (yet) use the yaml docstring trick here
            # https://github.community/t/allow-unused-keys-in-workflow-yaml-files/172120
            #__doc__: |
            #    # How to run locally
            #    # https://packaging.python.org/guides/using-testpypi/
            #    git clone https://github.com/nektos/act.git $HOME/code/act
            #    chmod +x $HOME/code/act/install.sh
            #    (cd $HOME/code/act && ./install.sh -b $HOME/.local/opt/act)
            #
            #    load_secrets
            #    unset GITHUB_TOKEN
            #    $HOME/.local/opt/act/act \
            #        --secret=EROTEMIC_TWINE_PASSWORD=$EROTEMIC_TWINE_PASSWORD \
            #        --secret=EROTEMIC_TWINE_USERNAME=$EROTEMIC_TWINE_USERNAME \
            #        --secret=EROTEMIC_TEST_TWINE_USERNAME=$EROTEMIC_TEST_TWINE_USERNAME \
            #        --secret=EROTEMIC_TEST_TWINE_PASSWORD=$EROTEMIC_TEST_TWINE_PASSWORD \
            #        --secret=GPG_SECRET_SIGNING_SUBKEY_B64=$GPG_SECRET_SIGNING_SUBKEY_B64 \
            #        --secret=GPG_PUBLIC_KEY_B64=$GPG_PUBLIC_KEY_B64 \
            #        --secret=GPG_OWNER_TRUST_B64=$GPG_OWNER_TRUST_B64
            """
        )
    elif 'erotemic' in self.tags:
        footer = ub.codeblock(
            r"""
            ###
            # Unfortunately we cant (yet) use the yaml docstring trick here
            # https://github.community/t/allow-unused-keys-in-workflow-yaml-files/172120
            #__doc__: |
            #    # How to run locally
            #    # https://packaging.python.org/guides/using-testpypi/
            #    git clone https://github.com/nektos/act.git $HOME/code/act
            #    chmod +x $HOME/code/act/install.sh
            #    (cd $HOME/code/act && ./install.sh -b $HOME/.local/opt/act)
            #
            #    load_secrets
            #    unset GITHUB_TOKEN
            #    $HOME/.local/opt/act/act \
            #        --secret=EROTEMIC_TWINE_PASSWORD=$EROTEMIC_TWINE_PASSWORD \
            #        --secret=EROTEMIC_TWINE_USERNAME=$EROTEMIC_TWINE_USERNAME \
            #        --secret=EROTEMIC_CI_SECRET=$EROTEMIC_CI_SECRET \
            #        --secret=EROTEMIC_TEST_TWINE_USERNAME=$EROTEMIC_TEST_TWINE_USERNAME \
            #        --secret=EROTEMIC_TEST_TWINE_PASSWORD=$EROTEMIC_TEST_TWINE_PASSWORD
            """
        )
    else:
        footer = ''
    return footer


def build_ci_artifact_job(
    self,
    artifact: CIArtifact,
    *,
    release: bool = False,
) -> JSON_MutableMapping:
    """Render one project-owned artifact build job."""
    steps: list[JSON_Mapping] = [Actions.checkout()]
    if artifact.python_version is not None:
        steps.append(
            Actions.setup_python(
                {
                    'with': {
                        'python-version': artifact.python_version,
                    }
                }
            )
        )
    if artifact.setup_commands:
        steps.append(
            {
                'name': f'Set up {artifact.name} build',
                'shell': artifact.shell,
                'run': '\n'.join(artifact.setup_commands),
            }
        )
    steps.append(
        {
            'name': f'Build {artifact.name}',
            'shell': artifact.shell,
            'run': '\n'.join(artifact.build_commands),
        }
    )
    if artifact.post_build_commands:
        steps.append(
            {
                'name': f'Inspect {artifact.name} outputs',
                'shell': artifact.shell,
                'run': '\n'.join(artifact.post_build_commands),
            }
        )

    paths = artifact.release_paths if release else artifact.artifact_paths
    artifact_name = (
        artifact.release_artifact_name if release else artifact.artifact_name
    )
    steps.append(
        Actions.upload_artifact(
            {
                'name': f'Upload {artifact.name} artifact',
                'with': {
                    'name': artifact_name,
                    'if-no-files-found': 'error',
                    'path': '\n'.join(paths),
                },
            }
        )
    )
    return Yaml.Dict(
        {
            'name': f'Build {artifact.name}',
            'runs-on': artifact.runner,
            'steps': steps,
        }
    )


def build_workspace_member_job(
    self,
    member: WorkspaceMember,
    *,
    release: bool = False,
) -> JSON_MutableMapping:
    """Build and optionally test one Python workspace distribution."""
    if member.package_kind == 'binpy':
        return build_workspace_binpy_member_job(
            self, member, release=release
        )

    supported_platform_info = common_ci.get_supported_platform_info(self)
    main_python_version = supported_platform_info['main_python_version']
    outdir = f'workspace_wheelhouse/{member.key}'
    build_commands = [
        f'{self.UPDATE_PIP}',
        f'{self.PIP_INSTALL} "setuptools>=77" wheel build twine',
        f'python -m build --sdist --wheel --outdir {outdir} ./{member.path}',
        f'python -m twine check {outdir}/*',
    ]
    steps: list[JSON_Mapping] = [
        Actions.checkout(),
        Actions.setup_python(
            {
                'name': f'Set up Python {main_python_version}',
                'with': _setup_python_inputs(main_python_version),
            }
        ),
        {
            'name': f'Build {member.pkg_name}',
            'shell': 'bash',
            'run': '\n'.join(build_commands),
        },
    ]

    if not release:
        test_commands = [
            'python -m pip install pytest ty',
            f'WHEEL_FPATH=$(ls {outdir}/{member.dist_prefix}*.whl | head -n 1)',
            'test -n "$WHEEL_FPATH"',
            'python -m pip install --prefer-binary "$WHEEL_FPATH"',
            f'python -c "import {member.mod_name}; print({member.mod_name}.__file__)"',
        ]
        if member.dependency_free:
            test_commands.extend(
                [
                    "python - <<'PY'",
                    'import email',
                    'import glob',
                    'import zipfile',
                    f"wheel = glob.glob('{outdir}/{member.dist_prefix}*.whl')[0]",
                    "with zipfile.ZipFile(wheel) as zfile:",
                    "    metadata_name = next(name for name in zfile.namelist() if name.endswith('.dist-info/METADATA'))",
                    "    metadata = email.message_from_bytes(zfile.read(metadata_name))",
                    "requires = metadata.get_all('Requires-Dist') or []",
                    "if requires:",
                    "    raise SystemExit(f'expected dependency-free wheel, found Requires-Dist: {requires}')",
                    'PY',
                ]
            )
        if member.typed:
            targets = [member.rel_mod_dpath]
            for extra in member.typecheck_extra_paths:
                targets.append(f'{member.path}/{extra}')
            target_text = ' '.join(targets)
            test_commands.append(f'ty check {target_text}')
        test_commands.extend(
            [
                f'if [[ -d {member.test_dpath} ]]; then',
                (
                    f'    python -m pytest -c ./{member.path}/pyproject.toml '
                    f'{member.test_dpath}'
                ),
                'fi',
            ]
        )
        steps.append(
            {
                'name': f'Test {member.pkg_name} in isolation',
                'shell': 'bash',
                'run': '\n'.join(test_commands),
            }
        )

    artifact_name = (
        member.release_artifact_name if release else member.artifact_name
    )
    steps.append(
        Actions.upload_artifact(
            {
                'name': f'Upload {member.pkg_name} distributions',
                'with': {
                    'name': artifact_name,
                    'if-no-files-found': 'error',
                    'path': f'{outdir}/*',
                },
            }
        )
    )
    return Yaml.Dict(
        {
            'name': f'Build {member.pkg_name}',
            'runs-on': 'ubuntu-latest',
            'steps': steps,
        }
    )


def build_workspace_binpy_member_job(
    self,
    member: WorkspaceMember,
    *,
    release: bool = False,
) -> JSON_MutableMapping:
    """Build a binary workspace distribution with cibuildwheel.

    Workspace binary packages intentionally reuse xcookie's normal
    cibuildwheel action instead of inventing project-specific wheel plumbing.
    The member's own pyproject.toml owns build/test selectors while the root
    repository owns the shared CI/release topology.
    """
    supported_platform_info = common_ci.get_supported_platform_info(self)
    os_list = list(supported_platform_info['os_list'])
    cpython_versions = list(member.python_versions)
    if not cpython_versions:
        cpython_versions = list(supported_platform_info['cpython_versions'])
    main_python_version = cpython_versions[-1]
    min_python_version = cpython_versions[0]
    cibw_skip = _normalize_cibuildwheel_skip_string(
        member.cibuildwheel_skip
    )
    if release:
        release_targets = _github_release_binpy_targets(self)
        for target in release_targets:
            target['cibw_skip'] = cibw_skip
        matrix = Yaml.Dict({'include': release_targets})
        matrix.yaml_set_start_comment(
            ub.codeblock(_RELEASE_WHEELS_MATRIX_COMMENT),
            indent=8,
        )
        os_list = [target['os'] for target in release_targets]
    else:
        matrix = Yaml.Dict(
            {
                'os': os_list,
                'arch': ['auto64'],
                'cibw_skip': [cibw_skip],
            }
        )
    job = Yaml.Dict(
        {
            'name': (
                f'Build {member.pkg_name} on '
                '${{ matrix.os }}, arch=${{ matrix.arch }}'
            ),
            'runs-on': '${{ matrix.os }}',
            'strategy': {
                'fail-fast': False,
                'matrix': matrix,
            },
            'steps': None,
        }
    )

    outdir = f'workspace_wheelhouse/{member.key}'
    cibw_action = Actions.cibuildwheel(sensible=True)
    cibw_action['with'].update(
        {
            'package-dir': f'./{member.path}',
            'config-file': f'./{member.path}/pyproject.toml',
            'output-dir': outdir,
        }
    )
    if release:
        # Release defaults are native 64-bit only. In particular, cibuildwheel
        # ``auto`` on Windows also includes x86; publishing x86 is not part of
        # xcookie's required modern wheel set.
        cibw_action['env']['CIBW_ARCHS_WINDOWS'] = 'auto64'
        cibw_action['env']['CIBW_ARCHS_MACOS'] = 'auto64'

    steps: list[JSON_Mapping] = [
        Actions.checkout(),
        Actions.setup_python(
            {
                'name': f'Set up Python {main_python_version}',
                'with': _setup_python_inputs(main_python_version),
            }
        ),
        {
            'name': 'Install workspace build helpers',
            'shell': 'bash',
            'run': 'python -m pip install -U build twine pytest',
        },
    ]
    if 'win' in self.config['os']:
        steps.append(Actions.msvc_dev_cmd(bits=64, osvar='matrix.os'))
    if _matrix_needs_qemu(matrix):
        steps.append(Actions.setup_qemu(sensible=True))
    steps.append(cibw_action)

    if release:
        steps.append(
            {
                'name': f'Build {member.pkg_name} sdist (Linux)',
                'if': "runner.os == 'Linux'",
                'shell': 'bash',
                'run': (
                    f'python -m build --sdist --outdir {outdir} '
                    f'./{member.path}'
                ),
            }
        )

    validate_commands = [
        f'python -m twine check {outdir}/*',
    ]
    if not release:
        version_spec = (
            f'=={member.version}' if member.version is not None else ''
        )
        validate_commands.extend(
            [
                'python -m pip install -e .',
                (
                    'python -m pip install --force-reinstall --no-deps '
                    f'--no-index --find-links {outdir} '
                    f'"{member.pkg_name}{version_spec}"'
                ),
                (
                    'python -c "import importlib; '
                    f'm = importlib.import_module(\'{member.mod_name}\'); '
                    'print(m.__file__)"'
                ),
            ]
        )
        if member.test_dpath:
            validate_commands.extend(
                [
                    f'if [[ -d {member.test_dpath} ]]; then',
                    (
                        f'    python -m pytest -c ./{member.path}/pyproject.toml '
                        f'{member.test_dpath}'
                    ),
                    'fi',
                ]
            )
    steps.append(
        {
            'name': f'Validate {member.pkg_name} artifacts',
            'shell': 'bash',
            'run': '\n'.join(validate_commands),
        }
    )
    if not release and min_python_version != main_python_version:
        # Stable-ABI accelerators in particular should prove that the same
        # built artifact imports at both ends of the supported CPython range.
        steps.extend(
            [
                Actions.setup_python(
                    {
                        'name': f'Set up Python {min_python_version}',
                        'with': _setup_python_inputs(min_python_version),
                    }
                ),
                {
                    'name': (
                        f'Validate {member.pkg_name} on Python '
                        f'{min_python_version}'
                    ),
                    'shell': 'bash',
                    'run': '\n'.join(
                        [
                            'python -m pip install -e .',
                            (
                                'python -m pip install --force-reinstall '
                                '--no-deps --no-index '
                                f'--find-links {outdir} '
                                f'"{member.pkg_name}{version_spec}"'
                            ),
                            (
                                'python -c "import importlib; '
                                f'm = importlib.import_module(\'{member.mod_name}\'); '
                                'print(m.__file__)"'
                            ),
                        ]
                    ),
                },
            ]
        )
    steps.append(
        {
            'name': 'Show built files',
            'shell': 'bash',
            'run': f'ls -la {outdir}',
        }
    )
    artifact_base = (
        member.release_artifact_name if release else member.artifact_name
    )
    steps.append(
        Actions.upload_artifact(
            {
                'name': f'Upload {member.pkg_name} distributions',
                'with': {
                    'name': (
                        artifact_base
                        + '-${{ matrix.os }}-${{ matrix.arch }}'
                    ),
                    'if-no-files-found': 'error',
                    'path': f'{outdir}/*',
                },
            }
        )
    )
    job['steps'] = steps
    return job


def build_ci_source_check_job(
    self, check: CISourceCheck
) -> JSON_MutableMapping:
    """Render one project-owned source-level validation job."""
    supported_platform_info = common_ci.get_supported_platform_info(self)
    python_version = check.python_version
    if python_version == 'main':
        python_version = supported_platform_info['main_python_version']

    steps: list[JSON_Mapping] = [Actions.checkout()]
    if python_version is not None:
        steps.append(
            Actions.setup_python(
                {
                    'name': f'Set up Python {python_version}',
                    'with': _setup_python_inputs(python_version),
                }
            )
        )
    # Keep setup and validation commands in one shell process. This makes the
    # hook useful for native toolchain setup (for example ``export PATH=...``
    # after rustup) without provider-specific environment persistence syntax.
    run_commands = [*check.setup_commands, *check.commands]
    steps.append(
        {
            'name': check.name,
            'shell': check.shell,
            'env': dict(check.env),
            'run': '\n'.join(run_commands),
        }
    )
    if check.artifact_paths:
        steps.append(Actions.upload_artifact({
            'name': f'Upload {check.name} evidence',
            'with': {
                'name': check.job_key,
                'path': '\n'.join(check.artifact_paths),
                'if-no-files-found': 'error',
            },
        }))
    job: dict[str, Any] = {
        'name': check.name,
        'runs-on': check.runner,
        'steps': steps,
    }
    if check.allow_failure:
        job['continue-on-error'] = True
    return Yaml.Dict(job)


def _collect_test_jobs(self, plan: CIPlan | None = None) -> tuple[str, Mapping]:
    if plan is None:
        plan = common_ci.make_ci_plan(self)
    jobs = Yaml.Dict({})
    if self.config.linter:
        jobs['lint_job'] = lint_job(self, plan=plan)
        jobs['lint_job'].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Run quick linting and typing checks.
            To disable all linting add "linter=false" to the xcookie config.
            Select type checkers with "typecheck_tools"; use [] or the
            "notypes" tag to disable them.
            ##
            """
            ),
            indent=4,
        )

    if 'purepy' in self.tags:
        name = 'PurePyCI'
        workflow_plan = ci_model.make_purepy_workflow_plan(
            self, plan=plan, provider='github'
        )
        purepy_jobs = Yaml.Dict({})
        if workflow_plan.sdist_job_key is not None:
            purepy_jobs[workflow_plan.sdist_job_key] = build_and_test_sdist_job(
                self, plan=plan
            )
            purepy_jobs[workflow_plan.sdist_job_key].yaml_set_start_comment(
                ub.codeblock(
                    """
                ##
                Build the pure python package from source and test it in the
                same environment.
                ##
                """
                ),
                indent=4,
            )

        purepy_jobs[workflow_plan.wheel_build_job_key] = Yaml.Dict(
            build_purewheel_job(self)
        )
        purepy_jobs[workflow_plan.artifact_test_job_key] = Yaml.Dict(
            test_wheels_job(
                self,
                needs=[workflow_plan.wheel_build_job_key],
                plan=plan,
            )
        )

        purepy_jobs[workflow_plan.wheel_build_job_key].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Build the pure-python wheels independently on a per-platform basis.
            These will be tested later in the test_purepy_wheels step.
            ##
            """
            ),
            indent=4,
        )
        purepy_jobs[workflow_plan.artifact_test_job_key].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Download and test the pure-python wheels that were built in the
            build_purepy_wheels step in this independent environment.
            ##
            """
            ),
            indent=4,
        )

        jobs.update(purepy_jobs)
    elif 'binpy' in self.tags:
        name = 'BinPyCI'
        workflow_plan = ci_model.make_binpy_workflow_plan(
            self, plan=plan, provider='github'
        )
        binpy_jobs = Yaml.Dict({})
        if workflow_plan.sdist_job_key is not None:
            binpy_jobs[workflow_plan.sdist_job_key] = build_and_test_sdist_job(
                self, plan=plan
            )
            binpy_jobs[workflow_plan.sdist_job_key].yaml_set_start_comment(
                ub.codeblock(
                    """
                ##
                Build the binary package from source and test it in the same
                environment.
                ##
                """
                ),
                indent=4,
            )

        binpy_jobs[workflow_plan.wheel_build_job_key] = Yaml.Dict(
            build_binpy_wheels_job(self)
        )
        binpy_jobs[workflow_plan.artifact_test_job_key] = Yaml.Dict(
            test_wheels_job(
                self,
                needs=[workflow_plan.wheel_build_job_key],
                plan=plan,
            )
        )

        binpy_jobs[workflow_plan.wheel_build_job_key].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Build the binary wheels. Note: even though cibuildwheel will test
            them internally here, we will test them independently later in the
            test_binpy_wheels step.
            ##
            """
            ),
            indent=4,
        )
        binpy_jobs[workflow_plan.artifact_test_job_key].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Download the previously built binary wheels from the
            build_binpy_wheels step, and test them in an independent
            environment.
            ##
            """
            ),
            indent=4,
        )
        jobs.update(binpy_jobs)
    else:
        raise Exception('Need to specify binpy or purepy in tags')

    for member in plan.workspace_members:
        jobs[f'workspace_{member.key}'] = build_workspace_member_job(
            self, member, release=False
        )

    for artifact in plan.ci_artifacts:
        if artifact.test:
            jobs[artifact.job_key] = build_ci_artifact_job(
                self, artifact, release=False
            )

    return name, jobs


def _collect_source_check_jobs(
    self, plan: CIPlan | None = None
) -> tuple[str, Mapping]:
    """Collect only project-owned source validation jobs."""
    if plan is None:
        plan = common_ci.make_ci_plan(self)
    jobs = Yaml.Dict({})
    for check in plan.ci_source_checks:
        jobs[check.job_key] = build_ci_source_check_job(self, check)
    return 'SourceChecks', jobs


def _collect_release_jobs(self, plan: CIPlan | None = None):
    if plan is None:
        plan = common_ci.make_ci_plan(self)
    jobs = Yaml.Dict({})
    release_build_needs = []

    if 'purepy' in self.tags:
        name = 'PurePyRelease'
        if 'nosrcdist' not in self.tags:
            jobs['build_sdist'] = build_sdist_job(self)
            jobs['build_sdist'].yaml_set_start_comment(
                ub.codeblock(
                    """
                ##
                Build the sdist artifact used by the release workflow.
                This workflow intentionally builds artifacts but does not run the
                full test matrix.
                ##
                """
                ),
                indent=4,
            )
            release_build_needs.append('build_sdist')

        jobs['build_purepy_wheels'] = Yaml.Dict(build_purewheel_job(self))
        jobs['build_purepy_wheels'].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Build the pure-python wheels used by the release workflow.
            ##
            """
            ),
            indent=4,
        )
        release_build_needs.append('build_purepy_wheels')

    elif 'binpy' in self.tags:
        name = 'BinPyRelease'
        if 'nosrcdist' not in self.tags:
            jobs['build_sdist'] = build_sdist_job(self)
            jobs['build_sdist'].yaml_set_start_comment(
                ub.codeblock(
                    """
                ##
                Build the sdist artifact used by the release workflow.
                This workflow intentionally builds artifacts but does not run the
                full test matrix.
                ##
                """
                ),
                indent=4,
            )
            release_build_needs.append('build_sdist')

        jobs['build_binpy_wheels'] = Yaml.Dict(
            build_binpy_wheels_release_job(self)
        )
        jobs['build_binpy_wheels'].yaml_set_start_comment(
            ub.codeblock(
                """
            ##
            Build binary wheels used by the release workflow.
            ##
            """
            ),
            indent=4,
        )
        release_build_needs.append('build_binpy_wheels')
    else:
        raise Exception('Need to specify binpy or purepy in tags')

    for member in plan.workspace_members:
        job_key = f'workspace_{member.key}'
        jobs[job_key] = build_workspace_member_job(
            self, member, release=True
        )
        release_build_needs.append(job_key)

    for artifact in plan.ci_artifacts:
        if artifact.release:
            jobs[artifact.job_key] = build_ci_artifact_job(
                self, artifact, release=True
            )
            release_build_needs.append(artifact.job_key)

    return name, jobs, release_build_needs


def build_github_actions(self):
    # Backwards-compatible wrapper for older call sites.
    return GitHubActionsRenderer(self).render_default()


def build_github_actions_tests(self):
    return GitHubActionsRenderer(self).render_tests()


def build_github_actions_checks(self):
    return GitHubActionsRenderer(self).render_checks()


def build_github_actions_release(self):
    return GitHubActionsRenderer(self).render_release()


def lint_job(self, plan: CIPlan | None = None):
    supported_platform_info = common_ci.get_supported_platform_info(self)
    main_python_version = supported_platform_info['main_python_version']
    job: dict[str, Any] = {
        'runs-on': 'ubuntu-latest',
        'steps': [
            Actions.checkout(),
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version} for linting',
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            {
                'name': 'Install dependencies',
                'run': ub.codeblock(
                    f"""
                    {self.UPDATE_PIP}
                    {self.PIP_INSTALL} flake8
                    """
                ),
            },
            {
                'name': 'Lint with flake8',
                'run': ub.codeblock(
                    f"""
                    # stop the build if there are Python syntax errors or undefined names
                    flake8 ./{self.rel_mod_dpath} --count --select=E9,F63,F7,F82 --show-source --statistics
                    """
                ),
            },
        ],
    }

    typecheck_cmds = common_ci.make_typecheck_parts(self, plan=plan)
    if typecheck_cmds:
        # GitHub Actions expects a single string for `run` with newlines
        run_text = '\n'.join(typecheck_cmds)
        job['steps'].append({'name': 'Typecheck', 'run': run_text})
    return Yaml.Dict(job)


def build_and_test_sdist_job(self, plan: CIPlan | None = None):
    if plan is None:
        plan = common_ci.make_ci_plan(self)
    supported_platform_info = common_ci.get_supported_platform_info(self)
    main_python_version = supported_platform_info['main_python_version']
    wheelhouse_dpath = 'wheelhouse'

    build_parts = common_ci.make_build_sdist_parts(self, wheelhouse_dpath)

    # Respect an explicitly configured test_command in the sdist test steps;
    # 'auto' keeps the historical hardcoded invocation. The steps define
    # MOD_DPATH and MOD_NAME so a configured command can reference them the
    # same way the wheel-test job does.
    test_command = self.config['test_command']
    if test_command == 'auto':
        sdist_test_commands = [
            f'python -m pytest --verbose --cov={self.mod_name} $MOD_DPATH ../tests',
        ]
    else:
        if isinstance(test_command, str):
            test_command = [test_command]
        sdist_test_commands = list(test_command)

    if self.config['use_pyproject_requirements']:
        # Always include the test extras selected by the shared CI plan so
        # pytest is available in the sdist test steps below.  The plan filters
        # against the project's actual optional-dependencies, avoiding invalid
        # install targets such as ``pip install -e ".[]"``.
        install_target = common_ci.format_pyproject_install_target(
            plan.sdist_test_extras, editable=True
        )
        workspace_editable_sources = common_ci.make_workspace_source_args(
            self, plan=plan, editable=True
        )
        pip_reqs_install_parts: list[str] = [
            f'{self.UPDATE_PIP}',
            common_ci.join_shell_parts(
                self.PIP_INSTALL_PREFER_BINARY,
                workspace_editable_sources,
                install_target,
            ),
        ]
    else:
        pip_reqs_install_parts = [
            f'{self.UPDATE_PIP}',
            f'{self.PIP_INSTALL_PREFER_BINARY} -r requirements/tests.txt',
            f'{self.PIP_INSTALL_PREFER_BINARY} -r requirements/runtime.txt',
        ]
        if 'cv2' in self.tags:
            pip_reqs_install_parts.append(
                f'{self.PIP_INSTALL_PREFER_BINARY} -r requirements/headless.txt'
            )
        if 'gdal' in self.tags:
            pip_reqs_install_parts.append(
                f'{self.PIP_INSTALL_PREFER_BINARY} -r requirements/gdal.txt'
            )

    workspace_sources = common_ci.make_workspace_source_args(self, plan=plan)

    test_env = common_ci.get_test_env(self)

    job = {
        'name': 'Build sdist',
        'runs-on': 'ubuntu-latest',
        'steps': [
            Actions.checkout(),
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version}',
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            {
                'name': 'Upgrade pip',
                'run': [_ for _ in pip_reqs_install_parts if _ is not None],
            },
            {
                'name': 'Build sdist',
                # "run": "python setup.py sdist\n"
                'shell': 'bash',
                'run': build_parts['commands'],
            },
            {
                'name': 'Install sdist',
                'run': [
                    f'ls -al {wheelhouse_dpath}',
                    common_ci.join_shell_parts(
                        self.PIP_INSTALL_PREFER_BINARY,
                        workspace_sources,
                        f'{wheelhouse_dpath}/{self.pkg_fname_prefix}*.tar.gz',
                        '-v',
                    ),
                ],
            },
            {
                'name': 'Test minimal loose sdist',
                'env': test_env.copy(),
                # {
                #     # So far not needed, but once we bump to 3.14 this needs to be
                #     # set whenever `pytest` is run with `coverage`
                #     # (see the `test_binpy_wheels` jobs)
                #     # 'COVERAGE_CORE': 'ctrace'
                # },
                'run': [
                    'pwd',
                    'ls -al',
                    # "# Run the tests",
                    # "# Get path to installed package",
                    '# Run in a sandboxed directory',
                    'WORKSPACE_DNAME="testsrcdir_minimal_${CI_PYTHON_VERSION}_${GITHUB_RUN_ID}_${RUNNER_OS}"',
                    'mkdir -p $WORKSPACE_DNAME',
                    'cd $WORKSPACE_DNAME',
                    '# Run the tests',
                    '# Get path to installed package',
                    f'MOD_DPATH=$(python -c "import {self.mod_name}, os; print(os.path.dirname({self.mod_name}.__file__))")',
                    'echo "MOD_DPATH = $MOD_DPATH"',
                    f'MOD_NAME={self.mod_name}',
                    # 'python -m pytest -p pytester -p no:doctest --xdoctest --cov={self.mod_name} $MOD_DPATH ../tests',
                    *sdist_test_commands,
                    'cd ..',
                ],
            },
            {
                'name': 'Test full loose sdist',
                'env': test_env.copy(),
                'run': [
                    'pwd',
                    'ls -al',
                    f'{self.PIP_INSTALL_PREFER_BINARY} -r requirements/headless.txt'
                    if 'cv2' in self.tags
                    else 'true',
                    '# Run in a sandboxed directory',
                    'WORKSPACE_DNAME="testsrcdir_full_${CI_PYTHON_VERSION}_${GITHUB_RUN_ID}_${RUNNER_OS}"',
                    'mkdir -p $WORKSPACE_DNAME',
                    'cd $WORKSPACE_DNAME',
                    '# Run the tests',
                    '# Get path to installed package',
                    f'MOD_DPATH=$(python -c "import {self.mod_name}, os; print(os.path.dirname({self.mod_name}.__file__))")',
                    'echo "MOD_DPATH = $MOD_DPATH"',
                    f'MOD_NAME={self.mod_name}',
                    *sdist_test_commands,
                    # 'python -m pytest -p pytester -p no:doctest --xdoctest --cov={self.mod_name} $MOD_DPATH ../tests',
                    # Move coverage file to a new name
                    # 'mv .coverage "../.coverage.$WORKSPACE_DNAME"',
                    'cd ..',
                ],
            },
            Actions.upload_artifact(
                {
                    'name': 'Upload sdist artifact',
                    'with': {
                        'name': 'sdist_wheels',
                        'path': build_parts['artifact'],
                    },
                }
            ),
        ],
    }
    return Yaml.Dict(job)


_REUSABLE_WHEELS_MATRIX_COMMENT = """
One built wheel per platform is reusable across the configured CPython test
versions. This covers both version-independent wheels (e.g. py3-none) and
stable-ABI wheels (e.g. cp310-abi3). The concrete build selector is project
packaging policy in [tool.cibuildwheel].build.
"""


_RELEASE_WHEELS_MATRIX_COMMENT = """
Release wheel coverage is deliberately broader than the ordinary test-wheel
matrix. Every configured desktop OS must emit the modern native architectures
we publish: Linux x86_64 and ARM64, macOS Apple Silicon and Intel, and Windows
x86_64. Linux cibuildwheel selectors may emit both manylinux and musllinux
artifacts from each native runner. Keep every entry required: TestPyPI/PyPI
deploy jobs depend on this entire build job so a missing architecture fails
closed instead of publishing a partial wheel set.
"""


def _github_release_binpy_targets(self) -> list[dict[str, str]]:
    """Return the required native GitHub runners for binary releases.

    The ordinary test workflow intentionally samples fewer architectures to
    keep compatibility testing affordable. Release/TestPyPI builds are the
    artifact-completeness gate, so they cover every modern native architecture
    xcookie currently promises by default.

    Windows ARM64 is intentionally not part of the required default yet. It
    can be added as an explicit project policy once downstream dependency
    support is mature enough to make it a reliable release gate.
    """
    targets: list[dict[str, str]] = []
    configured_os = self.config['os']

    if 'linux' in configured_os:
        targets.extend(
            [
                {'os': 'ubuntu-latest', 'arch': 'auto'},
                {'os': 'ubuntu-24.04-arm', 'arch': 'auto'},
            ]
        )
    if 'osx' in configured_os:
        targets.extend(
            [
                # Pin architecture-bearing labels here. ``macos-latest`` is
                # useful for broad CI, but release artifact coverage should
                # not depend on a floating label changing architecture.
                {'os': 'macos-15', 'arch': 'auto'},
                {'os': 'macos-15-intel', 'arch': 'auto'},
            ]
        )
    if 'win' in configured_os:
        targets.append({'os': 'windows-latest', 'arch': 'auto'})

    return targets


def _vcpkg_build_support(self, os_list):
    """
    Build the shared vcpkg pieces used by binary wheel build jobs.

    Repos tagged with ``vcpkg`` (or ``opencv_link``, which implies vcpkg)
    compile native dependencies with vcpkg inside cibuildwheel on Windows.

    Returns:
        Tuple[list, list, dict]: ``(pre_steps, post_steps, cibw_env)`` where
        the steps bracket the cibuildwheel invocation and ``cibw_env`` is
        merged into its ``env`` mapping. Every piece is empty when the repo
        does not use vcpkg.
    """
    use_vcpkg = 'vcpkg' in self.tags or 'opencv_link' in self.tags
    opencv_link = 'opencv_link' in self.tags
    if 'cv2' in self.tags and 'opencv_link' not in self.tags:
        assert not opencv_link, (
            'cv2 is runtime-only and must not imply opencv_link'
        )
    if not use_vcpkg:
        return [], [], {}

    pre_steps = []
    post_steps = []
    pre_steps.append(
        {
            'name': 'Set vcpkg cache paths (Windows)',
            'if': "runner.os == 'Windows'",
            'shell': 'pwsh',
            'run': ub.codeblock(
                """
                "VCPKG_ARCHIVES_DIR=$env:LOCALAPPDATA\\vcpkg\\archives" >> $env:GITHUB_ENV
                "VCPKG_DOWNLOADS_DIR=C:\\vcpkg\\downloads" >> $env:GITHUB_ENV
                New-Item -ItemType Directory -Force -Path "$env:LOCALAPPDATA\\vcpkg\\archives" | Out-Null
                New-Item -ItemType Directory -Force -Path "C:\\vcpkg\\downloads" | Out-Null
                """
            ),
        }
    )
    pre_steps.append(
        {
            'name': 'Restore vcpkg caches (Windows)',
            'if': "runner.os == 'Windows'",
            'id': 'vcpkg-cache',
            'uses': 'actions/cache/restore@v4',
            'with': {
                'path': ub.codeblock(
                    """
                    ${{ env.VCPKG_ARCHIVES_DIR }}
                    ${{ env.VCPKG_DOWNLOADS_DIR }}
                    """
                ),
                'key': "vcpkg-${{ runner.os }}-${{ hashFiles('pyproject.toml', 'CMakeLists.txt', 'setup.py', 'vcpkg.json', 'vcpkg-configuration.json') }}",
                'restore-keys': ub.codeblock(
                    """
                    vcpkg-${{ runner.os }}-
                    """
                ),
            },
        }
    )
    pre_steps.append(
        {
            'name': 'Ensure vcpkg (Windows)',
            'if': "runner.os == 'Windows'",
            'shell': 'pwsh',
            'run': ub.codeblock(
                """
                if (-not (Test-Path "C:\\vcpkg")) {
                  git clone https://github.com/microsoft/vcpkg C:\\vcpkg
                }
                Set-Location C:\\vcpkg
                .\\bootstrap-vcpkg.bat -disableMetrics
                "C:\\vcpkg" | Out-File -FilePath $env:GITHUB_PATH -Append
                """
            ),
        }
    )
    if opencv_link:
        pre_steps.append(
            {
                'name': 'Install OpenCV via vcpkg (Windows)',
                'if': "runner.os == 'Windows'",
                'shell': 'pwsh',
                'run': ub.codeblock(
                    """
                    vcpkg install opencv4:x64-windows
                    """
                ),
            }
        )
    post_steps.append(
        {
            'name': 'Save vcpkg caches (Windows, even on failure)',
            'if': "runner.os == 'Windows' && always()",
            'uses': 'actions/cache/save@v4',
            'with': {
                'path': ub.codeblock(
                    """
                    ${{ env.VCPKG_ARCHIVES_DIR }}
                    ${{ env.VCPKG_DOWNLOADS_DIR }}
                    """
                ),
                'key': '${{ steps.vcpkg-cache.outputs.cache-primary-key }}',
            },
        }
    )

    cibw_env = {}
    if any('windows' in osname for osname in os_list):
        cibw_env['CIBW_ARCHS_WINDOWS'] = 'AMD64'
    env_pairs = [
        'PYTHONUTF8=1',
        'VCPKG_ROOT=C:/vcpkg',
        'VCPKG_TARGET_TRIPLET=x64-windows',
        'VCPKG_DOWNLOADS=C:/vcpkg/downloads',
        'PATH=C:/vcpkg;C:/vcpkg/installed/x64-windows/bin;{PATH}',
    ]
    if opencv_link:
        env_pairs += [
            'OpenCV_DIR=C:/vcpkg/installed/x64-windows/share/opencv4',
            'OpenCV_ROOT=C:/vcpkg/installed/x64-windows',
            'CMAKE_PREFIX_PATH=C:/vcpkg/installed/x64-windows',
            'CMAKE_ARGS=-DCMAKE_TOOLCHAIN_FILE=C:/vcpkg/scripts/buildsystems/vcpkg.cmake;-DOpenCV_DIR=C:/vcpkg/installed/x64-windows/share/opencv4',
        ]
    else:
        # Point CMake at the vcpkg toolchain so find_package resolves
        # vcpkg-installed native deps (e.g. lz4) without repo-specific
        # workflow customization.
        env_pairs += [
            'CMAKE_ARGS=-DCMAKE_TOOLCHAIN_FILE=C:/vcpkg/scripts/buildsystems/vcpkg.cmake',
        ]
    cibw_env['CIBW_ENVIRONMENT_WINDOWS'] = '\n'.join(env_pairs)
    cibw_env['VCPKG_ROOT'] = r'C:\vcpkg'
    cibw_env['VCPKG_TARGET_TRIPLET'] = 'x64-windows'
    return pre_steps, post_steps, cibw_env


def build_binpy_wheels_job(self):
    """
    Builds the action for binary python packages that creates the wheels.

    Returns:
        Dict: yaml structure

    cat ~/code/xcookie/xcookie/rc/test_binaries.yml.in | yq  .jobs.build_and_test_wheels

    Notes:
        Supported Action platforms:
            https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json
    """
    supported_platform_info = common_ci.get_supported_platform_info(self)
    os_list = supported_platform_info['os_list']
    main_python_version = supported_platform_info['main_python_version']

    pyproj_config = self.config._load_pyproject_config()
    cibw_skip = (
        pyproj_config.get('tool', {}).get('cibuildwheel', {}).get('skip', '')
    )
    if isinstance(cibw_skip, list):
        cibw_skip = ' '.join(cibw_skip)
    cibw_skip = _normalize_cibuildwheel_skip_string(cibw_skip)
    explicit_skips = ' ' + cibw_skip
    print(f'explicit_skips={explicit_skips}')

    # Fixme: how to get this working again?
    WITH_WIN_32BIT = False

    if 'win' in self.config['os']:
        if WITH_WIN_32BIT:
            included_runs = [
                {
                    'os': 'windows-latest',
                    'arch': 'auto',
                    'cibw_skip': ('*-win_amd64' + explicit_skips).strip(),
                },
            ]
        else:
            included_runs = []
    else:
        included_runs = []

    reusable_wheels = common_ci.uses_reusable_binary_wheels(self)

    matrix = Yaml.Dict({})
    if reusable_wheels:
        matrix.yaml_set_start_comment(
            ub.codeblock(_REUSABLE_WHEELS_MATRIX_COMMENT),
            indent=8,
        )
    else:
        matrix.yaml_set_start_comment(
            ub.codeblock(
                """
            Normally, xcookie generates explicit lists of platforms to build / test
            on, but in this case cibuildwheel does that for us, so we need to just
            set the environment variables for cibuildwheel. These are parsed out of
            the standard [tool.cibuildwheel] section in pyproject.toml and set
            explicitly here.
            """
            ),
            indent=8,
        )

    # Seems like we dont need explicit macos-13
    # and it could produce issues:
    # https://github.com/pypa/gh-action-pypi-publish/issues/215
    # if 'osx' in self.config['os']:
    #     # os_list.append('macos-14')
    #     os_list.append('macos-13')

    matrix['os'] = os_list

    if not reusable_wheels:
        # Reusable wheels pin their single build (and any skips) in
        # [tool.cibuildwheel], so the skip matrix dimension only exists for
        # per-python-version builds.
        if 'win' in self.config['os']:
            # Did we need to add the *-win32 here? Maybe have the user use pyproject toml cibw to set if needed?
            # matrix['cibw_skip'] = [('*-win32' + explicit_skips).strip()]
            matrix['cibw_skip'] = [explicit_skips.strip()]
        else:
            matrix['cibw_skip'] = [explicit_skips.strip()]
    matrix['arch'] = ['auto']
    if included_runs:
        matrix['include'] = included_runs

    conditional_actions = []
    if 'win' in self.config['os'] and not reusable_wheels:
        # Reusable builds skip msvc-dev-cmd: the single pinned interpreter
        # build lets the build backend locate MSVC on its own.
        conditional_actions += [
            Actions.msvc_dev_cmd(
                bits=64,
                osvar='matrix.os',
                test_condition="${{ contains(matrix.cibw_skip, '*-win32') }}",
            ),
        ]

        if WITH_WIN_32BIT:
            conditional_actions += [
                Actions.msvc_dev_cmd(
                    bits=32,
                    osvar='matrix.os',
                    test_condition="${{ contains(matrix.cibw_skip, '*-win_amd64') }}",
                ),
            ]

    job = Yaml.Dict(
        {
            'name': '${{ matrix.os }}, arch=${{ matrix.arch }}',
            'runs-on': '${{ matrix.os }}',
            'strategy': {
                'fail-fast': False,
                'matrix': matrix,
            },
            'steps': None,
        }
    )

    job_steps = []
    # job_steps += [Actions.setup_xcode(sensible=True)]

    # Emulate aarch64 ppc64le s390x under linux
    job_steps += [Actions.checkout()]
    job_steps += conditional_actions

    vcpkg_pre_steps, vcpkg_post_steps, vcpkg_cibw_env = _vcpkg_build_support(
        self, os_list
    )
    use_vcpkg = bool(vcpkg_pre_steps)

    cibw_action = Actions.cibuildwheel(sensible=True)
    cibw_action['env'].update(vcpkg_cibw_env)
    if supported_platform_info['prerelease_python_versions']:
        cibw_action['env']['CIBW_ENABLE'] = 'cpython-prerelease'
    if reusable_wheels:
        # The single pinned build (and any skips) lives in
        # [tool.cibuildwheel] in pyproject.toml, and no msvc-dev-cmd step
        # runs, so the matrix / msvc related env vars are unnecessary.
        for _key in ('CIBW_SKIP', 'CIBW_TEST_SKIP', 'VSCMD_ARG_TGT_ARCH'):
            cibw_action['env'].pop(_key, None)

    if _matrix_needs_qemu(matrix):
        job_steps += [Actions.setup_qemu(sensible=True)]
    job_steps += [
        *vcpkg_pre_steps,
    ]
    if use_vcpkg and 'ci_debug_windows_env' in self.tags:
        job_steps.append(
            {
                'name': 'Show cibuildwheel Windows env (Windows)',
                'if': "runner.os == 'Windows'",
                'shell': 'bash',
                'env': {
                    'CIBW_ENVIRONMENT_WINDOWS': cibw_action['env'].get(
                        'CIBW_ENVIRONMENT_WINDOWS', ''
                    )
                },
                'run': ub.codeblock(
                    """
                    echo "CIBW_ENVIRONMENT_WINDOWS:"
                    printf '%s\\n' "$CIBW_ENVIRONMENT_WINDOWS"
                    """
                ),
            }
        )
    job_steps.append(cibw_action)
    if vcpkg_post_steps:
        job_steps += vcpkg_post_steps
    job_steps += [
        {
            'name': 'Show built files',
            'shell': 'bash',
            'run': 'ls -la wheelhouse',
        },
    ]
    post_commands = common_ci.wheel_build_post_commands(self)
    if post_commands:
        job_steps += [
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version} for wheel validation',
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            {
                'name': 'Validate built wheel artifacts',
                'shell': 'bash',
                'run': '\n'.join(post_commands),
            },
        ]
    if not reusable_wheels:
        # Reusable builds run only a quick smoke test inside cibuildwheel;
        # coverage is collected by the wheel test jobs instead, so there is
        # nothing to combine or upload here.
        job_steps += [
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version} to combine coverage',
                    'if': "runner.os == 'Linux'",
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            Actions.combine_coverage(),
            # https://github.com/github/docs/issues/6861
            Actions.codecov_action(
                Yaml.coerce(
                    """
                name: Codecov Upload
                env:
                  HAVE_CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN != '' }}
                # Only upload coverage if we have the token
                if: ${{ env.HAVE_PERSONAL_TOKEN == 'true' }}
                with:
                  file: ./coverage.xml
                  token: ${{ secrets.CODECOV_TOKEN }}
                """
                )
            ),
            Actions.codecov_action(
                {
                    'name': 'Codecov Upload',
                    'with': {
                        'file': './coverage.xml',
                        'token': '${{ secrets.CODECOV_TOKEN }}',
                    },
                }
            ),
        ]
    job_steps += [
        Actions.upload_artifact(
            {
                'name': 'Upload wheels artifact',
                'with': {
                    'name': 'wheels-${{ matrix.os }}-${{ matrix.arch }}',
                    'path': f'./wheelhouse/{self.mod_name}*.whl',
                },
            }
        ),
    ]
    job['steps'] = job_steps
    return job


def build_purewheel_job(self) -> dict[str, JSON]:
    wheelhouse_dpath = 'wheelhouse'
    supported_platform_info = common_ci.get_supported_platform_info(self)
    # os_list = supported_platform_info['os_list']
    main_python_version = supported_platform_info['main_python_version']
    # pypy_versions = supported_platform_info['pypy_versions']
    job: dict[str, JSON] = {
        # Name the build job distinctly from the artifact-test jobs: this job
        # never runs tests, and sharing their "{python} on {os} ..." template
        # made a green build read as a green test run.
        'name': 'Build wheel ${{ matrix.python-version }} on ${{ matrix.os }}, arch=${{ matrix.arch }}',
        'runs-on': '${{ matrix.os }}',
        'strategy': {
            'fail-fast': False,
            'matrix': {
                # Build on one of the platforms with the newest python version
                # (it does not really matter)
                'os': ['ubuntu-latest'],  # os_list[0:1],
                'python-version': [main_python_version],
                'arch': ['auto'],
            },
        },
        'steps': None,
    }
    build_parts = common_ci.make_build_wheel_parts(self, wheelhouse_dpath)
    job_steps = [
        Actions.checkout(),
    ]
    if _matrix_needs_qemu(job['strategy']['matrix']):  # type: ignore
        job_steps.append(Actions.setup_qemu(sensible=True))
    job_steps += [
        Actions.setup_python(
            {
                'with': _setup_python_inputs(
                    main_python_version,
                    rendered_version='${{ matrix.python-version }}',
                )
            }
        ),
        {
            'name': 'Build pure wheel',
            'shell': 'bash',
            'run': build_parts['commands'],
        },
        {
            'name': 'Show built files',
            'shell': 'bash',
            'run': f'ls -la {wheelhouse_dpath}',
        },
        Actions.upload_artifact(
            {
                'name': 'Upload wheels artifact',
                'with': {
                    # 'name': 'wheels',
                    'name': 'wheels-${{ matrix.os }}-${{ matrix.arch }}',
                    'path': build_parts['artifact'],
                },
            }
        ),
    ]
    job['steps'] = job_steps
    return job


def build_sdist_job(self):
    supported_platform_info = common_ci.get_supported_platform_info(self)
    main_python_version = supported_platform_info['main_python_version']
    wheelhouse_dpath = 'wheelhouse'
    build_parts = common_ci.make_build_sdist_parts(self, wheelhouse_dpath)

    job = {
        'name': 'Build sdist',
        'runs-on': 'ubuntu-latest',
        'steps': [
            Actions.checkout(),
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version}',
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            {
                'name': 'Build sdist',
                'shell': 'bash',
                'run': build_parts['commands'],
            },
            {
                'name': 'Show built files',
                'shell': 'bash',
                'run': f'ls -la {wheelhouse_dpath}',
            },
            Actions.upload_artifact(
                {
                    'name': 'Upload sdist artifact',
                    'with': {
                        'name': 'sdist_wheels',
                        'path': build_parts['artifact'],
                    },
                }
            ),
        ],
    }
    return Yaml.Dict(job)


def build_binpy_wheels_release_job(self):
    supported_platform_info = common_ci.get_supported_platform_info(self)
    main_python_version = supported_platform_info['main_python_version']

    pyproj_config = self.config._load_pyproject_config()
    cibw_skip = (
        pyproj_config.get('tool', {}).get('cibuildwheel', {}).get('skip', '')
    )
    if isinstance(cibw_skip, list):
        cibw_skip = ' '.join(cibw_skip)
    cibw_skip = _normalize_cibuildwheel_skip_string(cibw_skip)
    explicit_skips = ' ' + cibw_skip

    reusable_wheels = common_ci.uses_reusable_binary_wheels(self)

    matrix = Yaml.Dict({})
    if reusable_wheels:
        build_policy_comment = _REUSABLE_WHEELS_MATRIX_COMMENT
    else:
        build_policy_comment = """
        Normally, xcookie generates explicit lists of platforms to build / test
        on, but in this case cibuildwheel does that for us, so we need to just
        set the environment variables for cibuildwheel. These are parsed out of
        the standard [tool.cibuildwheel] section in pyproject.toml and set
        explicitly here.
        """
    release_targets = _github_release_binpy_targets(self)
    if not reusable_wheels:
        for target in release_targets:
            target['cibw_skip'] = explicit_skips.strip()
    matrix['include'] = release_targets
    matrix.yaml_set_start_comment(
        ub.codeblock(_RELEASE_WHEELS_MATRIX_COMMENT)
        + '\n\n'
        + ub.codeblock(build_policy_comment),
        indent=8,
    )
    release_os_list = [target['os'] for target in release_targets]

    conditional_actions = []
    if 'win' in self.config['os'] and not reusable_wheels:
        conditional_actions += [
            Actions.msvc_dev_cmd(bits=64, osvar='matrix.os'),
        ]

    vcpkg_pre_steps, vcpkg_post_steps, vcpkg_cibw_env = _vcpkg_build_support(
        self, release_os_list
    )

    cibw_action = Actions.cibuildwheel(sensible=True)
    cibw_action['env'].update(vcpkg_cibw_env)
    cibw_action['env']['CIBW_ARCHS_WINDOWS'] = 'auto64'
    cibw_action['env']['CIBW_ARCHS_MACOS'] = 'auto64'
    if supported_platform_info['prerelease_python_versions']:
        cibw_action['env']['CIBW_ENABLE'] = 'cpython-prerelease'
    if reusable_wheels:
        # The single pinned build (and any skips) lives in
        # [tool.cibuildwheel] in pyproject.toml, and no msvc-dev-cmd step
        # runs, so the matrix / msvc related env vars are unnecessary.
        for _key in ('CIBW_SKIP', 'CIBW_TEST_SKIP', 'VSCMD_ARG_TGT_ARCH'):
            cibw_action['env'].pop(_key, None)

    job = Yaml.Dict(
        {
            'name': '${{ matrix.os }}, arch=${{ matrix.arch }}',
            'runs-on': '${{ matrix.os }}',
            'strategy': {
                'fail-fast': False,
                'matrix': matrix,
            },
            'steps': None,
        }
    )

    job_steps = []
    job_steps += [Actions.checkout()]
    job_steps += conditional_actions
    if _matrix_needs_qemu(matrix):
        job_steps += [Actions.setup_qemu(sensible=True)]
    job_steps += vcpkg_pre_steps
    job_steps.append(cibw_action)
    job_steps += vcpkg_post_steps
    job_steps += [
        {
            'name': 'Show built files',
            'shell': 'bash',
            'run': 'ls -la wheelhouse',
        },
    ]
    post_commands = common_ci.wheel_build_post_commands(self)
    if post_commands:
        job_steps += [
            Actions.setup_python(
                {
                    'name': f'Set up Python {main_python_version} for wheel validation',
                    'with': _setup_python_inputs(main_python_version),
                }
            ),
            {
                'name': 'Validate built wheel artifacts',
                'shell': 'bash',
                'run': '\n'.join(post_commands),
            },
        ]
    job_steps += [
        Actions.upload_artifact(
            {
                'name': 'Upload wheels artifact',
                'with': {
                    'name': 'wheels-${{ matrix.os }}-${{ matrix.arch }}',
                    'path': f'./wheelhouse/{self.mod_name}*.whl',
                },
            }
        ),
    ]
    job['steps'] = job_steps
    return job


def _wheel_artifact_build_runner(platform, build_runners):
    """Find the wheel-producing runner for a GitHub artifact test case.

    Cibuildwheel's Windows ARM64 wheels come from the standard Windows build
    runner, even though their tests execute on the native ARM64 runner.
    The same distinction applies to older-Python test runner substitutions.
    """
    test_runner = platform.github_os
    if test_runner in build_runners:
        return test_runner

    # Only use a different build runner when exactly one builder targets the
    # same OS family. Ambiguous or unsupported mappings should fail during
    # generation, not later with an unexplained missing artifact.
    build_candidates = [
        runner
        for runner in build_runners
        if ci_model._logical_os_from_github_runner(runner)
        == platform.logical_os
    ]
    if len(build_candidates) == 1:
        return build_candidates[0]
    raise ValueError(
        f'Cannot identify wheel artifact builder for {test_runner!r}: '
        f'candidates={build_candidates!r}, builders={build_runners!r}'
    )


def test_wheels_job(self, needs=None, plan: CIPlan | None = None):
    if plan is None:
        plan = common_ci.make_ci_plan(self)
    wheelhouse_dpath = 'wheelhouse'
    cases = ci_model.make_artifact_test_cases(
        self, plan=plan, provider='github'
    )
    include = [case.github_matrix_item() for case in cases]
    if 'binpy' in self.tags:
        # Native test runners need not be the runners which built the wheels.
        # In particular, cibuildwheel cross-compiles Windows ARM64 on
        # windows-latest, but tests those wheels on windows-11-arm.  Give each
        # test case the build runner's artifact identity separately from its
        # test runner identity.
        build_runners = common_ci.get_supported_platform_info(self)['os_list']
        for case, matrix_item in zip(cases, include):
            matrix_item['wheel-artifact-os'] = _wheel_artifact_build_runner(
                case.platform, build_runners
            )
    has_allow_failure = any(case.allow_failure for case in cases)

    # Note: this job used to be guarded by
    # ``if: ! startsWith(github.event.ref, 'refs/heads/release')`` but the
    # tests workflow no longer triggers on release refs at all (release.yml
    # owns them), so the guard is unnecessary.
    job = Yaml.Dict(
        {
            'name': '${{ matrix.python-version }} on ${{ matrix.os }}, arch=${{ matrix.arch }} with ${{ matrix.install-extras }}',
            'runs-on': '${{ matrix.os }}',
            'needs': [] if needs is None else sorted(needs),
            'strategy': {
                'fail-fast': False,
                'matrix': Yaml.Dict(
                    {
                        'include': include,
                    }
                ),
            },
            'steps': None,
        }
    )

    job['strategy']['matrix'].yaml_set_start_comment(
        ub.codeblock(
            """
        Xcookie generates an explicit list of environments that will be used
        for testing instead of using the more concise matrix notation.
        """
        ),
        indent=8,
    )

    install_env = {'INSTALL_EXTRAS': '${{ matrix.install-extras }}'}
    if common_ci.ci_plan.uses_lockfile_ci(self):
        install_env['USE_UV_LOCK'] = '${{ matrix.use-lockfile }}'
        install_env['LOCK_REQUIREMENTS'] = '${{ matrix.lock-requirements }}'

    special_install_lines = []
    if any(case.gdal_requirement_txt is not None for case in cases):
        install_env['GDAL_REQUIREMENT_TXT'] = (
            '${{ matrix.gdal-requirement-txt }}'
        )
        special_install_lines.append(
            f'{self.PIP_INSTALL} -r "$GDAL_REQUIREMENT_TXT"'
        )

    if 'ibeis' == self.mod_name:
        custom_before_test_lines = [
            'mkdir -p "ci_ibeis_workdir"',
            'echo "About to reset workdirs"',
            'python -m ibeis --set-workdir="$(readlink -f ci_ibeis_workdir)" --nogui',
            'python -m ibeis --resetdbs',
        ]
    else:
        custom_before_test_lines = []

    setup_python_config: dict[str, JSON] = {
        'with': {
            'python-version': '${{ matrix.python-version }}',
            'allow-prereleases': '${{ matrix.allow-prereleases }}',
            'check-latest': '${{ matrix.check-latest }}',
        }
    }
    if has_allow_failure:
        setup_python_config.update(
            {
                'id': 'setup_python',
                'continue-on-error': '${{ matrix.experimental || false }}',
            }
        )

    action_steps = []
    action_steps += [
        Actions.checkout(),
    ]
    if 'win' in self.config['os']:
        action_steps += [
            Actions.msvc_dev_cmd(bits=64, osvar='matrix.os'),
            # Actions.msvc_dev_cmd(bits=32, osvar='matrix.os'),  # need a test condition if we are going to have both.
        ]

    if 'ipfs' in self.config['tags']:
        action_steps += [
            Actions.setup_ipfs(),
        ]
    if ci_model.any_test_case_needs_qemu(cases):
        action_steps += [Actions.setup_qemu(sensible=True)]
    if 'binpy' in self.tags:
        download_wheel_config = {
            'name': 'Download wheel for this platform',
            'with': {
                'name': 'wheels-${{ matrix.wheel-artifact-os }}-${{ matrix.arch }}',
                'path': 'wheelhouse',
            },
        }
    else:
        # Pure-Python wheels are built once and reused on every platform.
        download_wheel_config = {
            'name': 'Download wheels',
            'with': {
                'pattern': 'wheels-*',
                'merge-multiple': True,
                'path': 'wheelhouse',
            },
        }
    action_steps += [
        Actions.setup_python(setup_python_config),
        Actions.download_artifact(download_wheel_config),
    ]

    workspace_dname = (
        'testdir_${CI_PYTHON_VERSION}_${GITHUB_RUN_ID}_${RUNNER_OS}'
    )

    # HACK
    WITH_COVERAGE = 'ibeis' != self.mod_name
    if WITH_COVERAGE:
        custom_after_test_commands = [
            'ls -al',
            '# Move coverage file to a new name',
            'mv .coverage "../.coverage.$WORKSPACE_DNAME"',
            'echo "changing directory back to th repo root"',
            'cd ..',
            'ls -al',
        ]
    else:
        custom_after_test_commands = []
    install_and_test_wheel_parts = common_ci.make_install_and_test_wheel_parts(
        self,
        wheelhouse_dpath,
        special_install_lines,
        workspace_dname,
        custom_before_test_lines=custom_before_test_lines,
        custom_after_test_commands=custom_after_test_commands,
        plan=plan,
    )
    install_wheel_commands = install_and_test_wheel_parts[
        'install_wheel_commands'
    ]
    if 'win' in self.config['os']:
        install_wheel_commands = (
            common_ci.make_windows_msvc_bash_path_commands()
            + install_wheel_commands
        )

    if len(self.config['ci_pypy_versions']) > 0 and 'osx' in self.config['os']:
        # When using pypy on OSX we need to set a MACOSX_DEPLOYMENT_TARGET so any
        # wheels (e.g. cffi) that it needs to build from source when we pip install
        # our wheel are built correctly.
        action_steps.append(
            Actions.action(
                {
                    'name': 'Set macOS deployment target (arm64)',
                    'if': "runner.os == 'macOS'",
                    'run': 'echo "MACOSX_DEPLOYMENT_TARGET=11.0" >> $GITHUB_ENV',
                }
            )
        )

    if has_allow_failure:
        install_wheel_action = {
            'name': 'Install wheel ${{ matrix.install-extras }}',
            'id': 'install_wheel',
            'if': "steps.setup_python.outcome == 'success'",
            'continue-on-error': '${{ matrix.experimental || false }}',
            'shell': 'bash',
            'env': install_env,
            'run': install_wheel_commands,
        }
    else:
        install_wheel_action = {
            'name': 'Install wheel ${{ matrix.install-extras }}',
            'shell': 'bash',
            'env': install_env,
            'run': install_wheel_commands,
        }
    action_steps.append(Actions.action(install_wheel_action))

    smoke_enabled = 'win_smoke' in self.tags or 'windows_smoke' in self.tags
    if smoke_enabled:
        smoke_run = ub.codeblock(
            f"""
            python - <<'PY'
            import os, sys
            import pathlib

            ws = os.environ.get("GITHUB_WORKSPACE")
            if ws:
                ws_path = pathlib.Path(ws).resolve()
                new_sys_path = []
                for entry in sys.path:
                    if not entry:
                        new_sys_path.append(entry)
                        continue
                    try:
                        p = pathlib.Path(entry).resolve()
                        if p.is_relative_to(ws_path):
                            continue
                    except Exception:
                        pass
                    new_sys_path.append(entry)
                sys.path[:] = new_sys_path

            import {self.mod_name} as mod
            print("{self.mod_name}:", mod.__file__)

            PY
            """
        )
        if has_allow_failure:
            smoke_test_action = {
                'name': 'Smoke test wheel on Windows',
                'id': 'smoke_test_wheel',
                'if': (
                    "runner.os == 'Windows' && "
                    "steps.install_wheel.outcome == 'success'"
                ),
                'continue-on-error': '${{ matrix.experimental || false }}',
                'shell': 'bash',
                'run': smoke_run,
            }
        else:
            smoke_test_action = {
                'name': 'Smoke test wheel on Windows',
                'if': "runner.os == 'Windows'",
                'shell': 'bash',
                'run': smoke_run,
            }
        action_steps.append(Actions.action(smoke_test_action))

    test_env = {
        'CI_PYTHON_VERSION': 'py${{ matrix.python-version }}',
        **common_ci.get_test_env(self),
    }

    if has_allow_failure:
        test_wheel_action = {
            'name': 'Test wheel ${{ matrix.install-extras }}',
            'id': 'test_wheel',
            'if': "steps.install_wheel.outcome == 'success'",
            'continue-on-error': '${{ matrix.experimental || false }}',
            'shell': 'bash',
            'env': test_env,
            'run': install_and_test_wheel_parts['test_wheel_commands'],
        }
    else:
        test_wheel_action = {
            'name': 'Test wheel ${{ matrix.install-extras }}',
            'shell': 'bash',
            'env': test_env,
            'run': install_and_test_wheel_parts['test_wheel_commands'],
        }
    action_steps.append(Actions.action(test_wheel_action))
    if WITH_COVERAGE:
        combine_coverage_step = dict(Actions.combine_coverage())
        codecov_config = {
            'name': 'Codecov Upload',
            'with': {
                'file': './coverage.xml',
                'token': '${{ secrets.CODECOV_TOKEN }}',
            },
        }
        if has_allow_failure:
            combine_coverage_step['if'] = (
                "runner.os == 'Linux' && "
                "steps.test_wheel.outcome == 'success'"
            )
            codecov_config['if'] = (
                "steps.test_wheel.outcome == 'success'"
            )
        codecov_step = Actions.codecov_action(codecov_config)
        action_steps += [combine_coverage_step, codecov_step]

    if has_allow_failure:
        experimental_failure_checks = [
            "steps.setup_python.outcome == 'failure'",
            "steps.install_wheel.outcome == 'failure'",
            "steps.test_wheel.outcome == 'failure'",
        ]
        if smoke_enabled:
            experimental_failure_checks.append(
                "steps.smoke_test_wheel.outcome == 'failure'"
            )
        experimental_failure_expr = 'matrix.experimental && ('
        experimental_failure_expr += ' || '.join(
            experimental_failure_checks
        )
        experimental_failure_expr += ')'

        action_steps.append(
            Actions.action(
                {
                    'name': 'Report experimental failure',
                    'if': experimental_failure_expr,
                    'shell': 'bash',
                    'run': ub.codeblock(
                        """
                        message="Experimental matrix entry failed; see logs above."
                        echo "::warning title=Experimental CI failure::$message"
                        echo "### Experimental CI failure" >> "$GITHUB_STEP_SUMMARY"
                        echo "$message" >> "$GITHUB_STEP_SUMMARY"
                        """
                    ),
                }
            )
        )
    job['steps'] = action_steps
    return job


def optional_wheel_merge_script(keys: Sequence[str]) -> str:
    """Validate project-owned native wheels before they enter publication.

    Keep the deployment-side script stdlib-only. The build job owns target
    qualification (including ABI audit and installed-wheel tests); this gate
    prevents wrong distributions, raw Linux tags, collisions, or missing
    output from being routed into the root package's publication pipeline.
    """
    body = r'''
from email.parser import BytesParser
from itertools import product
from pathlib import Path
import re
import shutil
import zipfile


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def wheel_identity(path):
    require(path.suffix == '.whl', f'Not a wheel: {path}')
    base, py, abi, plat = path.stem.rsplit('-', 3)
    parts = base.split('-')
    require(len(parts) in (2, 3), f'Invalid wheel filename: {path}')
    with zipfile.ZipFile(path) as zf:
        metadata, = [n for n in zf.namelist() if n.endswith('.dist-info/METADATA')]
        wheel, = [n for n in zf.namelist() if n.endswith('.dist-info/WHEEL')]
        require(metadata.rsplit('/', 1)[0] == wheel.rsplit('/', 1)[0],
                f'Mismatched dist-info: {path}')
        meta = BytesParser().parsebytes(zf.read(metadata))
        info = BytesParser().parsebytes(zf.read(wheel))
    tags = {'-'.join(t) for t in product(py.split('.'), abi.split('.'), plat.split('.'))}
    require(set(info.get_all('Tag', ())) == tags, f'Filename/WHEEL tag mismatch: {path}')
    name, version = meta.get('Name'), meta.get('Version')
    require(bool(name and version), f'Missing wheel name/version: {path}')
    normalize = lambda s: re.sub(r'[-_.]+', '-', s).lower()
    require(normalize(name) == normalize(parts[0]), f'Filename/METADATA name mismatch: {path}')
    # Both filename and metadata identities must match the universal wheel.
    return (tuple(parts[:2]), normalize(name), version), plat, info.get('Root-Is-Purelib')


wheelhouse = Path('wheelhouse')
pure, = wheelhouse.glob('*-py3-none-any.whl')
expected, platform_tag, purelib = wheel_identity(pure)
require(purelib == 'true', 'Expected a pure universal root wheel')
planned = {}
for key in KEYS:
    paths = sorted(p for p in (Path('optional_wheels') / key).rglob('*') if p.is_file())
    require(bool(paths), f'No wheels from required artifact {key}')
    for path in paths:
        identity, platform_tag, purelib = wheel_identity(path)
        require(identity == expected, f'Wrong package/version: {path}')
        require(purelib == 'false', f'Expected a platform wheel: {path}')
        require(all(p != 'any' and not p.startswith('linux_') for p in platform_tag.split('.')),
                f'Non-portable platform tag: {path}')
        require(path.name not in planned and not (wheelhouse / path.name).exists(),
                f'Duplicate wheel filename: {path.name}')
        planned[path.name] = path
# No publication-directory mutation until every artifact validates.
for name, path in planned.items():
    shutil.copyfile(path, wheelhouse / name)
    print('Qualified wheel:', name)
'''
    return "python - <<'PY'\nKEYS = " + repr(list(keys)) + '\n' + body.strip() + '\nPY'


def build_deploy(
    self,
    mode='live',
    needs=None,
    release_artifacts: Sequence[CIArtifact] = (),
    workspace_members: Sequence[WorkspaceMember] = (),
) -> dict[str, JSON]:
    """
    CommandLine:
        xdoctest -m /home/joncrall/code/xcookie/xcookie/builders/github_actions.py build_deploy
        xdoctest -m xcookie.builders.github_actions build_deploy

    Example:
        >>> from xcookie.builders.github_actions import *  # NOQA
        >>> from xcookie.main import XCookieConfig
        >>> from xcookie.main import TemplateApplier
        >>> config = XCookieConfig(tags=['purepy'], remote_group='Org', repo_name='Repo')
        >>> self = TemplateApplier(config)
        >>> self._presetup()
        >>> text = Yaml.dumps(build_deploy(self))
        >>> print(text)
    """

    optional_wheels = tuple(a for a in release_artifacts if a.publish_wheels)
    release_artifacts = tuple(a for a in release_artifacts if not a.publish_wheels)
    enable_gpg = self.config['enable_gpg']

    use_trusted_publishing = trusted_publishing_enabled(
        self.config, 'github'
    )
    publishing_workspace_members = tuple(
        member for member in workspace_members if member.publish
    )
    if (
        publishing_workspace_members
        and self.config['deploy_pypi']
        and not use_trusted_publishing
    ):
        raise ValueError(
            'workspace PyPI publishing requires trusted publishing; '
            'set ci_pypi_trusted_publishing=true'
        )
    ci_gpg_transport = self.config.get(
        'ci_gpg_secret_transport', 'encrypted_repo'
    )
    use_direct_gpg = ci_gpg_transport == 'direct_ci'
    live_pass_varname = self.config['ci_pypi_live_password_varname']
    test_pass_varname = self.config['ci_pypi_test_password_varname']
    assert mode in {'live', 'test'}
    if mode == 'live':
        env = {}
        if not use_trusted_publishing:
            env.update(
                {
                    'TWINE_REPOSITORY_URL': 'https://upload.pypi.org/legacy/',
                    'TWINE_USERNAME': '__token__',
                    'TWINE_PASSWORD': '${{ secrets.'
                    + live_pass_varname
                    + ' }}',
                }
            )
        if enable_gpg:
            if use_direct_gpg:
                env['GPG_SECRET_SIGNING_SUBKEY_B64'] = (
                    '${{ secrets.GPG_SECRET_SIGNING_SUBKEY_B64 }}'
                )
                env['GPG_PUBLIC_KEY_B64'] = '${{ secrets.GPG_PUBLIC_KEY_B64 }}'
                env['GPG_OWNER_TRUST_B64'] = (
                    '${{ secrets.GPG_OWNER_TRUST_B64 }}'
                )
            else:
                env['CI_SECRET'] = '${{ secrets.CI_SECRET }}'

        condition = (
            "github.event_name == 'push' && "
            "github.ref == 'refs/heads/release'"
        )

    elif mode == 'test':
        env = {}
        if not use_trusted_publishing:
            env.update(
                {
                    'TWINE_REPOSITORY_URL': 'https://test.pypi.org/legacy/',
                    'TWINE_USERNAME': '__token__',
                    'TWINE_PASSWORD': '${{ secrets.'
                    + test_pass_varname
                    + ' }}',
                }
            )
        if enable_gpg:
            if use_direct_gpg:
                env['GPG_SECRET_SIGNING_SUBKEY_B64'] = (
                    '${{ secrets.GPG_SECRET_SIGNING_SUBKEY_B64 }}'
                )
                env['GPG_PUBLIC_KEY_B64'] = '${{ secrets.GPG_PUBLIC_KEY_B64 }}'
                env['GPG_OWNER_TRUST_B64'] = (
                    '${{ secrets.GPG_OWNER_TRUST_B64 }}'
                )
            else:
                env['CI_SECRET'] = '${{ secrets.CI_SECRET }}'

        defaultbranch = self.config.get('defaultbranch', 'main')
        condition = (
            "(github.event_name == 'push' && "
            f"github.ref == 'refs/heads/{defaultbranch}') || "
            "(github.event_name == 'workflow_dispatch' && "
            "github.event.inputs.publish_target == 'testpypi')"
        )
    else:
        raise KeyError(mode)

    if 'group' in self.remote_info and 'repo_name' in self.remote_info:
        group = self.remote_info['group']
        repo_name = self.remote_info['repo_name']
        repo_suffix = f'{group}/{repo_name}'  # NOQA
        # https://github.com/orgs/community/discussions/25217
        # is_not_fork_condition = (
        #     "github.event.pull_request.head.repo.full_name == '"
        #     + repo_suffix
        #     + "'"
        # )
        # Note: disabling because this does not seem to work?
        is_not_fork_condition = None
    else:
        is_not_fork_condition = None

    if is_not_fork_condition is not None:
        condition = condition + ' && ' + is_not_fork_condition

    if needs is None:
        needs = []

    # TODO: this is probably configured earlier, update it to point to the
    # single source of truth.
    wheelhouse_dpath = 'wheelhouse'
    publish_dist_dpath = 'publish_wheelhouse'
    release_artifacts_dpath = 'release_artifacts'

    artifact_globs = [
        f'{wheelhouse_dpath}/*.whl',
    ]

    if 'nosrcdist' not in self.tags:
        artifact_globs += [
            f'{wheelhouse_dpath}/*.zip',
            f'{wheelhouse_dpath}/*.tar.gz',
        ]

    if enable_gpg:
        if use_direct_gpg:
            run = [
                'GPG_EXECUTABLE=gpg',
                '$GPG_EXECUTABLE --version',
                'openssl version',
                '$GPG_EXECUTABLE --list-keys',
                'echo "Importing GPG keys from CI secrets"',
                # Import public key first so the primary fingerprint is
                # visible before the secret subkey import.
                'printf \'%s\' "$GPG_PUBLIC_KEY_B64" | base64 -d | $GPG_EXECUTABLE --import',
                'printf \'%s\' "$GPG_OWNER_TRUST_B64" | base64 -d | $GPG_EXECUTABLE --import-ownertrust',
                'printf \'%s\' "$GPG_SECRET_SIGNING_SUBKEY_B64" | base64 -d | $GPG_EXECUTABLE --import',
                'echo "Finish importing GPG keys"',
                '$GPG_EXECUTABLE --list-keys || true',
                '$GPG_EXECUTABLE --list-keys',
                # Read the pinned primary fingerprint from the repo anchor
                # file and verify the imported key matches it.
                'GPG_KEYID=$(cat dev/public_gpg_key)',
                '''echo "GPG_KEYID = '$GPG_KEYID'"''',
                """IMPORTED_FPR=$($GPG_EXECUTABLE --list-keys --with-colons "$GPG_KEYID" | awk -F: '/^fpr/ { print $10; exit }')""",
                'if [[ "$IMPORTED_FPR" != "$GPG_KEYID" ]]; then echo "ERROR: imported GPG fingerprint $IMPORTED_FPR does not match pinned $GPG_KEYID"; exit 1; fi',
                'echo "GPG fingerprint verified: $IMPORTED_FPR"',
                _version_assign_command(self),
                f'{self.UPDATE_PIP}',
                f'{self.SYSTEM_PIP_INSTALL} packaging twine -U',
                f'{self.SYSTEM_PIP_INSTALL} urllib3 requests[security]',
                'GPG_SIGN_CMD="$GPG_EXECUTABLE --batch --yes --detach-sign --armor --local-user $GPG_KEYID"',
            ]
        else:
            run = [
                # 'ls -al',
                'GPG_EXECUTABLE=gpg',
                '$GPG_EXECUTABLE --version',
                'openssl version',
                '$GPG_EXECUTABLE --list-keys',
                'echo "Decrypting Keys"',
                'openssl enc -aes-256-cbc -pbkdf2 -md SHA512 -pass env:CI_SECRET -d -a -in dev/ci_public_gpg_key.pgp.enc | $GPG_EXECUTABLE --import',
                'openssl enc -aes-256-cbc -pbkdf2 -md SHA512 -pass env:CI_SECRET -d -a -in dev/gpg_owner_trust.enc | $GPG_EXECUTABLE --import-ownertrust',
                'openssl enc -aes-256-cbc -pbkdf2 -md SHA512 -pass env:CI_SECRET -d -a -in dev/ci_secret_gpg_subkeys.pgp.enc | $GPG_EXECUTABLE --import',
                'echo "Finish Decrypt Keys"',
                '$GPG_EXECUTABLE --list-keys || true',
                '$GPG_EXECUTABLE --list-keys  || echo "first invocation of gpg creates directories and returns 1"',
                '$GPG_EXECUTABLE --list-keys',
                _version_assign_command(self),
                f'{self.UPDATE_PIP}',
                f'{self.SYSTEM_PIP_INSTALL} packaging twine -U',
                f'{self.SYSTEM_PIP_INSTALL} urllib3 requests[security]',
                'GPG_KEYID=$(cat dev/public_gpg_key)',
                '''echo "GPG_KEYID = '$GPG_KEYID'"''',
                'GPG_SIGN_CMD="$GPG_EXECUTABLE --batch --yes --detach-sign --armor --local-user $GPG_KEYID"',
            ]
        _dist_patterns = []
        _dist_patterns.append(wheelhouse_dpath + '/*.whl')
        if 'nosrcdist' not in self.tags:
            _dist_patterns.append(wheelhouse_dpath + '/*.tar.gz')
        dist_pattern = ' '.join(_dist_patterns)
        run += (
            ub.codeblock(
                """
            WHEEL_PATHS=("""
                + dist_pattern
                + """)
            WHEEL_PATHS_STR=$(printf '"%s" ' "${WHEEL_PATHS[@]}")
            echo "$WHEEL_PATHS_STR"
            for WHEEL_PATH in "${WHEEL_PATHS[@]}"
            do
                echo "------"
                echo "WHEEL_PATH = $WHEEL_PATH"
                $GPG_SIGN_CMD --output $WHEEL_PATH.asc $WHEEL_PATH
                $GPG_EXECUTABLE --verify $WHEEL_PATH.asc $WHEEL_PATH  || echo "hack, the first run of gpg very fails"
                $GPG_EXECUTABLE --verify $WHEEL_PATH.asc $WHEEL_PATH
            done
            ls -la wheelhouse
            """
            )
            .strip()
            .split('\n')
        )

        if release_artifacts:
            run.extend(
                [
                    'EXTRA_DIST_PATHS=()',
                    'EXTRA_SIGNATURE_PATHS=()',
                    f'if [[ -d {release_artifacts_dpath} ]]; then',
                    "    while IFS= read -r -d '' EXTRA_PATH",
                    '    do',
                    '        EXTRA_DIST_PATHS+=("$EXTRA_PATH")',
                    f'    done < <(find {release_artifacts_dpath} -type f -print0)',
                    'fi',
                    'for EXTRA_PATH in "${EXTRA_DIST_PATHS[@]}"',
                    'do',
                    '    echo "------"',
                    '    echo "EXTRA_PATH = $EXTRA_PATH"',
                    '    $GPG_SIGN_CMD --output "$EXTRA_PATH.asc" "$EXTRA_PATH"',
                    '    $GPG_EXECUTABLE --verify "$EXTRA_PATH.asc" "$EXTRA_PATH"',
                    '    EXTRA_SIGNATURE_PATHS+=("$EXTRA_PATH.asc")',
                    'done',
                ]
            )

        artifact_globs.append(f'{wheelhouse_dpath}/*.asc')

        enable_otc = True
        if enable_otc:
            run += [
                f'{self.SYSTEM_PIP_INSTALL} opentimestamps-client',
                f'ots stamp {dist_pattern} {wheelhouse_dpath}/*.asc',
            ]
            if release_artifacts:
                run.extend(
                    [
                        'if (( ${#EXTRA_DIST_PATHS[@]} )); then',
                        '    ots stamp "${EXTRA_DIST_PATHS[@]}" "${EXTRA_SIGNATURE_PATHS[@]}"',
                        'fi',
                    ]
                )
            run.append('ls -la wheelhouse')
            artifact_globs.append(f'{wheelhouse_dpath}/*.ots')


        if self.config['deploy_pypi'] and not use_trusted_publishing:
            run += [
                f'twine upload --username __token__ --password "$TWINE_PASSWORD" --repository-url "$TWINE_REPOSITORY_URL" {dist_pattern} --skip-existing --verbose || {{ echo "failed to twine upload" ; exit 1; }}',
            ]
        # pypi doesn't care about GPG keys anymore, but we can keep them as artifacts.
        # run += [
        #     ('DO_GPG=True GPG_KEYID=$GPG_KEYID TWINE_REPOSITORY_URL=${TWINE_REPOSITORY_URL} '
        #      'TWINE_PASSWORD=$TWINE_PASSWORD TWINE_USERNAME=$TWINE_USERNAME '
        #      'GPG_EXECUTABLE=$GPG_EXECUTABLE DO_UPLOAD=True DO_TAG=False '
        #      './publish.sh'),
        # ]
    else:
        if self.config['deploy_pypi'] and not use_trusted_publishing:
            run = [
                f'{self.SYSTEM_PIP_INSTALL} urllib3 requests[security] twine -U',
                'shopt -s nullglob',
                'twine upload --username __token__ --password "$TWINE_PASSWORD" --repository-url "$TWINE_REPOSITORY_URL" wheelhouse/*.whl wheelhouse/*.zip wheelhouse/*.tar.gz --skip-existing --verbose || { echo "failed to twine upload" ; exit 1; }',
            ]
        else:
            run = []

    if 'nosrcdist' not in self.tags:
        sdist_wheel_steps = [
            Actions.download_artifact(
                {
                    'name': 'Download sdist',
                    'with': {'name': 'sdist_wheels', 'path': wheelhouse_dpath},
                }
            )
        ]
    else:
        sdist_wheel_steps = []

    deploy_steps = [
        Actions.checkout(name='Checkout source'),
        Actions.download_artifact(
            {
                'name': 'Download wheels',
                'with': {
                    # 'name': 'wheels',
                    'pattern': 'wheels-*',
                    'merge-multiple': True,
                    'path': wheelhouse_dpath,
                },
            }
        ),
    ]
    deploy_steps += sdist_wheel_steps
    for artifact in optional_wheels:
        deploy_steps.append(Actions.download_artifact({
            'name': f'Download {artifact.name}',
            'with': {'name': artifact.release_artifact_name,
                     'path': f'optional_wheels/{artifact.key}'},
        }))
    if optional_wheels:
        deploy_steps.append({
            'name': 'Validate and merge optional Python wheels',
            'shell': 'bash',
            'run': optional_wheel_merge_script([a.key for a in optional_wheels]),
        })
    for artifact in release_artifacts:
        deploy_steps.append(
            Actions.download_artifact(
                {
                    'name': f'Download {artifact.name}',
                    'with': {
                        'name': artifact.release_artifact_name,
                        'path': f'{release_artifacts_dpath}/{artifact.key}',
                    },
                }
            )
        )
    workspace_release_dpath = 'workspace_release'
    for member in workspace_members:
        download_with: dict[str, JSON] = {
            'path': f'{workspace_release_dpath}/{member.key}',
        }
        if member.package_kind == 'binpy':
            download_with.update(
                {
                    'pattern': member.artifact_pattern(release=True),
                    'merge-multiple': True,
                }
            )
        else:
            download_with['name'] = member.release_artifact_name
        deploy_steps.append(
            Actions.download_artifact(
                {
                    'name': f'Download {member.pkg_name}',
                    'with': download_with,
                }
            )
        )
    show_commands = [f'ls -la {wheelhouse_dpath}']
    if release_artifacts:
        show_commands.append(
            f'find {release_artifacts_dpath} -maxdepth 3 -type f -print'
        )
    if workspace_members:
        show_commands.append(
            f'find {workspace_release_dpath} -maxdepth 3 -type f -print'
        )
    deploy_steps += [
        {
            'name': 'Show files to upload',
            'shell': 'bash',
            'run': '\n'.join(show_commands),
        }
    ]

    if run:
        if (
            enable_gpg
            and self.config['deploy_pypi']
            and not use_trusted_publishing
        ):
            step_name = 'Sign and Publish'
        elif enable_gpg:
            step_name = 'Sign distributions'
        else:
            step_name = 'Publish'
        deploy_steps += [
            {
                'name': step_name,
                'env': env,
                'run': run,
            }
        ]

    if self.config['deploy_pypi'] and use_trusted_publishing:
        publish_with: dict[str, JSON] = {
            'packages-dir': publish_dist_dpath,
            'skip-existing': True,
        }
        if mode == 'test':
            publish_with['repository-url'] = 'https://test.pypi.org/legacy/'

        for member in workspace_members:
            if not member.publish:
                continue
            member_publish_with: dict[str, JSON] = {
                'packages-dir': f'{workspace_release_dpath}/{member.key}',
                'skip-existing': True,
            }
            if mode == 'test':
                member_publish_with['repository-url'] = (
                    'https://test.pypi.org/legacy/'
                )
            deploy_steps.append(
                {
                    'name': (
                        f'Publish {member.pkg_name} to PyPI'
                        if mode == 'live'
                        else f'Publish {member.pkg_name} to TestPyPI'
                    ),
                    'uses': 'pypa/gh-action-pypi-publish@release/v1',
                    'with': member_publish_with,
                }
            )

        deploy_steps += [
            {
                'name': 'Prepare publish directory',
                'shell': 'bash',
                'run': ub.codeblock(
                    f"""
                    mkdir -p {publish_dist_dpath}
                    shopt -s nullglob
                    for FPATH in {wheelhouse_dpath}/*.whl {wheelhouse_dpath}/*.tar.gz {wheelhouse_dpath}/*.zip
                    do
                        cp "$FPATH" {publish_dist_dpath}/
                    done
                    ls -la {publish_dist_dpath}
                    """
                ),
            },
            {
                'name': 'Publish live artifacts to PyPI'
                if mode == 'live'
                else 'Publish test artifacts to TestPyPI',
                'uses': 'pypa/gh-action-pypi-publish@release/v1',
                'with': publish_with,
            },
        ]

    deploy_steps += [
        Actions.upload_artifact(
            {
                'name': 'Upload deploy artifacts',
                'with': {
                    'name': 'deploy_artifacts',
                    'path': chr(10).join(artifact_globs),
                },
            }
        )
    ]
    if release_artifacts:
        deploy_steps.append(
            Actions.upload_artifact(
                {
                    'name': 'Upload extra release artifacts',
                    'with': {
                        'name': 'deploy_extra_artifacts',
                        'if-no-files-found': 'error',
                        'path': f'{release_artifacts_dpath}/**/*',
                    },
                }
            )
        )
    if workspace_members:
        deploy_steps.append(
            Actions.upload_artifact(
                {
                    'name': 'Upload workspace distributions',
                    'with': {
                        'name': 'deploy_workspace_artifacts',
                        'if-no-files-found': 'error',
                        'path': f'{workspace_release_dpath}/**/*',
                    },
                }
            )
        )

    job: dict[str, JSON] = {
        'name': f'Deploy {mode.capitalize()}',
        'runs-on': 'ubuntu-latest',
        'if': condition,
        'needs': sorted(needs),
        'steps': deploy_steps,
    }
    if self.config['deploy_pypi'] and use_trusted_publishing:
        job['permissions'] = {
            'contents': 'read',
            'id-token': 'write',
        }
        job['environment'] = 'pypi' if mode == 'live' else 'testpypi'
    elif use_direct_gpg:
        # direct_ci mode scopes GPG secrets (and Twine in non-trusted mode)
        # to GitHub deployment environments. Setting 'environment' on the job
        # is what makes environment-scoped secrets available to the runner.
        job['environment'] = 'pypi' if mode == 'live' else 'testpypi'
    return job


# def build_github_tag_release(self, needs=None):
#     """
#     References:
#         https://github.com/softprops/action-gh-release/issues/20#issuecomment-572245945
#     """
#     condition = "github.event_name == 'push' && (startsWith(github.event.ref, 'refs/heads/release'))"
#     job = {
#         'name': "Tag Release Commit",
#         'if': condition,
#         'runs-on': 'ubuntu-latest',
#         'permissions': {'contents': 'write'},
#         'needs': sorted(needs),
#         'steps': [
#             Actions.checkout(name='Checkout source'),
#             Actions.download_artifact({'name': 'Download artifacts', 'with': {'name': 'deploy_artifacts', 'path': 'wheelhouse'}}),
#             {'name': 'Show files to release', 'shell': 'bash', 'run': 'ls -la wheelhouse'},
#             write_release_notes_action,
#             release_action,
#         ]
#     }
#     return job


def build_github_release(
    self,
    needs=None,
    release_artifacts: Sequence[CIArtifact] = (),
    workspace_members: Sequence[WorkspaceMember] = (),
):
    """
    References:
        https://github.com/marketplace/actions/create-a-release-in-a-github-action
        https://github.com/softprops/action-gh-release
        https://github.com/softprops/action-gh-release/issues/20#issuecomment-572245945
    """
    release_artifacts = tuple(a for a in release_artifacts if not a.publish_wheels)
    condition = (
        "github.event_name == 'push' && "
        "github.ref == 'refs/heads/release'"
    )
    env = {
        'GITHUB_TOKEN': '${{ secrets.GITHUB_TOKEN }}',
    }

    write_release_notes_action = {
        'run': 'echo "Automatic Release Notes. TODO: improve" > ${{ github.workspace }}-CHANGELOG.txt'
    }

    wheelhouse_dpath = 'wheelhouse'
    artifact_globs = [
        f'{wheelhouse_dpath}/*.whl',
        f'{wheelhouse_dpath}/*.asc',
        f'{wheelhouse_dpath}/*.ots',
        f'{wheelhouse_dpath}/*.zip',
        f'{wheelhouse_dpath}/*.tar.gz',
    ]
    if release_artifacts:
        artifact_globs.append('release_artifacts/**/*')
    if workspace_members:
        artifact_globs.append('workspace_release/**/*')

    release_meta_action = {
        'name': 'Resolve Release Tag',
        'id': 'release_meta',
        'shell': 'bash',
        'run': ub.codeblock(
            f"""
            export {_version_assign_command(self)}
            echo "VERSION=$VERSION"
            test -n "$VERSION" || {{ echo "failed to parse version" ; exit 1; }}
            TAG="v$VERSION"
            echo "tag=$TAG" >> "$GITHUB_OUTPUT"
            """
        ),
    }

    tag_action = {
        'name': 'Tag Release Commit',
        'shell': 'bash',
        'run': ub.codeblock(
            """
            TAG="${{ steps.release_meta.outputs.tag }}"
            REMOTE_SHA=$(git ls-remote --refs origin "refs/tags/$TAG" | awk '{print $1}')
            if [[ -n "$REMOTE_SHA" ]]; then
                test "$REMOTE_SHA" = "$GITHUB_SHA" || {
                    echo "$TAG already points to $REMOTE_SHA, not $GITHUB_SHA"
                    exit 1
                }
                echo "$TAG already points to this release commit"
            else
                git tag "$TAG" "$GITHUB_SHA"
                git push origin "refs/tags/$TAG"
            fi
            """
        ),
    }

    # 'release_name', valid inputs are ['body', 'body_path', 'name',
    # 'tag_name', 'draft', 'prerelease', 'files', 'fail_on_unmatched_files',
    # 'repository', 'token', 'target_commitish', 'discussion_category_name',
    # 'generate_release_notes', 'append_body']

    release_action = {
        'uses': 'softprops/action-gh-release@v1',
        'name': 'Create Release',
        'id': 'create_release',
        'env': env,
        'with': {
            'body_path': '${{ github.workspace }}-CHANGELOG.txt',
            'tag_name': '${{ steps.release_meta.outputs.tag }}',
            'name': 'Release ${{ steps.release_meta.outputs.tag }}',
            'target_commitish': '${{ github.sha }}',
            'body': 'Automatic Release',
            'generate_release_notes': True,
            'draft': False,
            'prerelease': False,
            'files': chr(10).join(artifact_globs),
        },
    }

    job = {
        'name': 'Create Github Release',
        'if': condition,
        'runs-on': 'ubuntu-latest',
        'permissions': {'contents': 'write'},
        'needs': [] if needs is None else sorted(needs),
        'steps': [
            Actions.checkout(name='Checkout source'),
            Actions.download_artifact(
                {
                    'name': 'Download artifacts',
                    'with': {'name': 'deploy_artifacts', 'path': 'wheelhouse'},
                }
            ),
            *(
                [
                    Actions.download_artifact(
                        {
                            'name': 'Download extra release artifacts',
                            'with': {
                                'name': 'deploy_extra_artifacts',
                                'path': 'release_artifacts',
                            },
                        }
                    )
                ]
                if release_artifacts
                else []
            ),
            *(
                [
                    Actions.download_artifact(
                        {
                            'name': 'Download workspace distributions',
                            'with': {
                                'name': 'deploy_workspace_artifacts',
                                'path': 'workspace_release',
                            },
                        }
                    )
                ]
                if workspace_members
                else []
            ),
            {
                'name': 'Show files to release',
                'shell': 'bash',
                'run': '\n'.join(
                    [
                        'ls -la wheelhouse',
                        *(
                            ['find release_artifacts -maxdepth 3 -type f -print']
                            if release_artifacts
                            else []
                        ),
                        *(
                            ['find workspace_release -maxdepth 3 -type f -print']
                            if workspace_members
                            else []
                        ),
                    ]
                ),
            },
            write_release_notes_action,
            release_meta_action,
            tag_action,
            release_action,
        ],
    }
    return job
