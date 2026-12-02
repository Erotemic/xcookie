from __future__ import annotations

"""
Common subroutines for consistency between gitlab-ci / github actions / etc...
"""

import shlex

import ubelt as ub

from xcookie.builders import ci_plan
from xcookie.requirements_layout import DEFAULT_REQUIREMENTS_RELPATH


def uses_reusable_binary_wheels(self):
    """Return True when one wheel per platform serves all tested CPythons.

    ``ci_versionless_wheels`` is the historical spelling. Stable-ABI wheels
    such as ``cp310-abi3`` are reusable without being versionless, so new
    projects should use ``ci_reusable_wheels``.
    """
    return bool(
        self.config.get('ci_reusable_wheels', False)
        or self.config.get('ci_versionless_wheels', False)
    )


def wheel_build_post_commands(self):
    """Normalize project-owned post-build wheel validation commands."""
    commands = self.config.get('ci_wheel_build_post_commands', []) or []
    if isinstance(commands, str):
        return [commands]
    return [str(command) for command in commands]


def build_wheels_script(self, _info=None):
    """Render the local cibuildwheel helper from project CI policy.

    Reusable/stable-ABI projects deliberately leave ``CIBW_BUILD`` to the
    selector declared in ``[tool.cibuildwheel]``.  Non-reusable projects keep
    the historical convenience behavior of building only for the interpreter
    running this helper.  In both cases the wheelhouse is recreated so a
    release check cannot accidentally inspect a stale artifact, and the same
    project-owned post-build validation used by CI runs locally as well.
    """
    reusable = uses_reusable_binary_wheels(self)
    post_commands = wheel_build_post_commands(self)

    lines = [
        '#!/usr/bin/env bash',
        'set -euo pipefail',
        '',
        '__doc__="',
        'Runs cibuildwheel to create linux binary wheels.',
        '',
        'Requirements:',
        '    pip install cibuildwheel',
        '',
        'SeeAlso:',
        '    pyproject.toml',
        '"',
        '',
        'if ! command -v docker >/dev/null 2>&1 ; then',
        '    echo "Missing requirement: docker. Please install docker before running build_wheels.sh"',
        '    exit 1',
        'fi',
        'if ! command -v cibuildwheel >/dev/null 2>&1 ; then',
        '    echo "The cibuildwheel module is not installed. Please pip install cibuildwheel before running build_wheels.sh"',
        '    exit 1',
        'fi',
        '',
    ]
    if reusable:
        lines.extend(
            [
                '# Reusable/stable-ABI wheel selection is packaging policy.',
                '# Honor [tool.cibuildwheel].build unless the caller explicitly',
                '# supplied CIBW_BUILD in the environment.',
                'if [[ -n "${CIBW_BUILD:-}" ]]; then',
                '    echo "CIBW_BUILD override = $CIBW_BUILD"',
                'else',
                '    echo "CIBW_BUILD = <from pyproject.toml>"',
                'fi',
            ]
        )
    else:
        lines.extend(
            [
                'LOCAL_CP_VERSION=$(python3 -c "import sys; print(\'cp\' + \'\'.join(map(str, sys.version_info[0:2])))")',
                'echo "LOCAL_CP_VERSION = $LOCAL_CP_VERSION"',
                '',
                '# Build for only the current version of Python.',
                'export CIBW_BUILD="${CIBW_BUILD:-${LOCAL_CP_VERSION}-*}"',
                'echo "CIBW_BUILD = $CIBW_BUILD"',
            ]
        )
    lines.extend(
        [
            '',
            '# Recreate the output directory so stale wheels cannot satisfy',
            '# post-build validation or be mistaken for this build.',
            'rm -rf wheelhouse',
            'mkdir -p wheelhouse',
            '',
            'cibuildwheel --config-file pyproject.toml --platform linux --archs x86_64',
        ]
    )
    if post_commands:
        lines.extend(['', '# Project-owned artifact validation.'])
        lines.extend(post_commands)
    lines.append('')
    return '\n'.join(lines)


def get_test_env(self):
    """Normalize user-owned test-stage environment variables."""
    import kwutil

    value = kwutil.Yaml.coerce(self.config.get('test_env'), backend='pyyaml')
    if not value:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f'test_env must coerce to a mapping, got {type(value)!r}')
    return {str(key): str(val) for key, val in value.items()}


def get_pyproject_optional_dependency_keys(self):
    """
    Return optional-dependency keys declared in ``pyproject.toml``.

    Compatibility wrapper around :mod:`xcookie.builders.ci_plan`.
    """
    return ci_plan.get_pyproject_optional_dependency_keys(self)


def filter_pyproject_extras(self, desired_extras):
    """
    Return ``desired_extras`` filtered down to extras declared by pyproject.

    Compatibility wrapper around :mod:`xcookie.builders.ci_plan`.
    """
    return list(ci_plan.filter_pyproject_extras(self, desired_extras))


def format_pyproject_install_target(extras, target='.', editable=False):
    """
    Build a pip install target, omitting brackets when extras are empty.

    Compatibility wrapper around :mod:`xcookie.builders.ci_plan`.
    """
    return ci_plan.format_pyproject_install_target(
        extras, target=target, editable=editable
    )


def make_ci_plan(self):
    """Return the shared provider-neutral CI plan for this applier."""
    return ci_plan.make_ci_plan(self)


def join_shell_parts(*parts: str) -> str:
    """Join already-quoted shell command fragments without empty gaps."""
    return ' '.join(part for part in parts if part)


def make_workspace_install_parts(
    self, plan: ci_plan.CIPlan | None = None
) -> list[str]:
    """Install local workspace distributions before the root project.

    This helper is retained for callers that specifically want separate
    editable workspace installs. Generated root-package CI instead passes the
    member source requirements and root requirement to one resolver invocation.
    """
    if plan is None:
        plan = make_ci_plan(self)
    commands = []
    for member in plan.workspace_members:
        if not member.required_by_root:
            continue
        target = format_pyproject_install_target(
            [], target=f'./{member.path}', editable=True
        )
        commands.append(f'pip install --prefer-binary {target}')
    return commands


def make_workspace_source_args(
    self,
    plan: ci_plan.CIPlan | None = None,
    *,
    editable: bool = False,
) -> str:
    """Return local source requirements for workspace members.

    Root-package CI must resolve workspace dependencies from the checkout.
    Development versions often do not exist on PyPI, and CI-only synchronized
    versions may never be published.  Supplying every workspace member in the
    same resolver invocation as the root project makes the local source tree
    authoritative while still exercising the root package's normal dependency
    metadata.
    """
    if plan is None:
        plan = make_ci_plan(self)
    parts: list[str] = []
    for member in plan.workspace_members:
        if not member.required_by_root:
            continue
        target = shlex.quote(f'./{member.path}')
        if editable:
            parts.extend(['-e', target])
        else:
            parts.append(target)
    return ' '.join(parts)


def make_typecheck_parts(self, plan: ci_plan.CIPlan | None = None):
    """
    Return a list of shell commands to run type checkers.

    The returned commands are shared by GitHub Actions and GitLab CI.
    An empty checker selection needs neither tools nor project dependencies.
    """
    if plan is None:
        plan = make_ci_plan(self)
    if not plan.typecheck_tools:
        return []

    if self.config['use_pyproject_requirements']:
        target = format_pyproject_install_target(
            plan.typecheck_extras, editable=True
        )
        workspace_sources = make_workspace_source_args(
            self, plan=plan, editable=True
        )
        dependency_install_commands = [
            join_shell_parts(
                'pip install --prefer-binary',
                workspace_sources,
                target,
            ),
        ]
    else:
        requirements_relpath = str(DEFAULT_REQUIREMENTS_RELPATH)
        requirement_files = [f'{requirements_relpath}/runtime.txt']
        requirement_files.extend(
            f'{requirements_relpath}/{extra}.txt'
            for extra in plan.typecheck_extras
        )
        requirement_files = list(dict.fromkeys(requirement_files))
        requirement_args = ' '.join(
            f'-r {shlex.quote(path)}' for path in requirement_files
        )
        dependency_install_commands = [f'pip install {requirement_args}']

    targets = [f'./{self.rel_mod_dpath}']
    extra_targets = self.config.get('typecheck_extra_paths', []) or []
    if isinstance(extra_targets, str):
        extra_targets = [extra_targets]
    for target in extra_targets:
        target = str(target)
        if not target.startswith(('/', './', '../')):
            target = './' + target
        targets.append(target)
    commands = [
        f'python -m pip install {tool}' for tool in plan.typecheck_tools
    ]
    commands.extend(dependency_install_commands)
    commands.extend(
        make_checker_commands(
            plan.typecheck_tools, targets, plan.typecheck_python_versions
        )
    )
    return commands


def make_checker_commands(
    tools: tuple[str, ...],
    targets: list[str],
    versions: tuple[str, ...] = (),
) -> list[str]:
    """Render validated checker selections and shell-quoted source targets."""
    target_text = ' '.join(shlex.quote(target) for target in targets)
    commands = []
    for version in versions or (None,):
        version_arg = f' --python-version {version}' if version else ''
        for tool in tools:
            prefix = ci_plan.TYPECHECK_COMMANDS[tool]
            commands.append(f'{prefix}{version_arg} {target_text}')
    return commands


def make_build_sdist_parts(self, wheelhouse_dpath='wheelhouse'):
    commands = [
        # 'python -m pip install pip -U',
        f'{self.UPDATE_PIP}',
        f'{self.PIP_INSTALL} "setuptools>=77" wheel build twine',
        f'python -m build --sdist --outdir {wheelhouse_dpath}',
        f'python -m twine check ./{wheelhouse_dpath}/{self.pkg_fname_prefix}*.tar.gz',
    ]

    build_parts = {
        'commands': commands,
        'artifact': f'./{wheelhouse_dpath}/{self.pkg_fname_prefix}*.tar.gz',
    }
    return build_parts


def make_build_wheel_parts(self, wheelhouse_dpath='wheelhouse'):
    commands = [
        # 'python -m pip install pip -U',
        f'{self.UPDATE_PIP}',
        f'{self.PIP_INSTALL} "setuptools>=77" wheel build twine',
        f'python -m build --wheel --outdir {wheelhouse_dpath}',
        f'python -m twine check ./{wheelhouse_dpath}/{self.pkg_fname_prefix}*.whl',
    ]

    build_wheel_parts = {
        'commands': commands,
        'artifact': f'./{wheelhouse_dpath}/{self.pkg_fname_prefix}*.whl',
    }
    return build_wheel_parts


def make_install_and_test_wheel_parts(
    self,
    wheelhouse_dpath,
    special_install_lines,
    workspace_dname,
    custom_before_test_lines=[],
    custom_after_test_commands=[],
    plan: ci_plan.CIPlan | None = None,
):
    """
    Builds the YAML common between github actions and gitlab CI to install and
    tests python packages.

    References:
        https://stackoverflow.com/questions/42019184/python-how-can-i-get-the-version-number-from-a-whl-file
    """
    from xcookie.util_yaml import Yaml

    # get_modname_python = "import tomli; print(tomli.load(open('pyproject.toml', 'rb'))['tool']['xcookie']['mod_name'])"
    # get_modname_bash = f'python -c "{get_modname_python}"'
    # get_wheel_fpath_python = f"import pathlib; print(str(sorted(pathlib.Path('{wheelhouse_dpath}').glob('{self.mod_name}*.whl'))[-1]).replace(r'\\', '/'))"

    # get_wheel_fpath_python = Yaml.CodeBlock(f"import pathlib; print(str(sorted(pathlib.Path('{wheelhouse_dpath}').glob('{self.mod_name}*.whl'))[-1]).replace(chr(92), chr(47)))")
    # get_wheel_fpath_bash = f'python -c "{get_wheel_fpath_python}"'
    # get_mod_version_python = "from pkginfo import Wheel; print(Wheel('$WHEEL_FPATH').version)"
    # get_mod_version_bash = f'python -c "{get_mod_version_python}"'

    get_wheel_fpath_bash = ub.codeblock(
        f"""
        python -c "if 1:
            import pathlib
            from packaging import tags
            from packaging.utils import parse_wheel_filename
            dist_dpath = pathlib.Path('{wheelhouse_dpath}')
            wheels = sorted(dist_dpath.glob('{self.pkg_fname_prefix}*.whl'))
            if wheels:
                sys_tags = set(tags.sys_tags())
                matching = []
                for w in wheels:
                    try:
                        _, _, _, wheel_tags = parse_wheel_filename(w.name)
                    except Exception:
                        continue
                    if any(t in sys_tags for t in wheel_tags):
                        matching.append(w)
                fpath = sorted(matching or wheels)[-1]
            else:
                sdists = sorted(dist_dpath.glob('{self.pkg_fname_prefix}*.tar.gz'))
                if not sdists:
                    raise SystemExit('No wheel artifacts found in wheelhouse')
                fpath = sdists[-1]
            print(str(fpath).replace(chr(92), chr(47)))
        "
        """
    )

    # if tuple(map(int, self.config.min_python.split('.'))) >= (3, 8):
    #     # Not sure why this fails on 3.6 / 3.7?
    #     # Use less ugly version when we can
    #     get_mod_version_bash = ub.codeblock(
    #         """
    #         python -c "if 1:
    #             from pkginfo import Wheel, SDist
    #             import pathlib
    #             fpath = '$WHEEL_FPATH'
    #             cls = Wheel if fpath.endswith('.whl') else SDist
    #             item = cls(fpath)
    #             print(item.version)
    #         "
    #         """
    #     )
    # else:
    #     get_mod_version_bash = ub.codeblock(
    #         """
    #         python -c "if 1:
    #             from pkginfo import Wheel, SDist
    #             import pathlib
    #             fpath = '$WHEEL_FPATH'
    #             cls = Wheel if fpath.endswith('.whl') else SDist
    #             item = cls(fpath)
    #             if item.version is None:
    #                 import re
    #                 # This is very fragile
    #                 fname = pathlib.Path(fpath).name
    #                 match = re.match(r'^([^-]+)-([^-]+)(.whl|.tar.gz)$', fname)
    #                 bs = chr(92)
    #                 pat = '([0-9]+' + bs + '.[0-9]+' + bs + '.[0-9]+)'
    #                 import re
    #                 # Not sure why version is None in 3.6 and 3.7
    #                 match = re.search(pat, fname)
    #                 assert match is not None
    #                 version = match.groups()[0]
    #                 print(version)
    #             else:
    #                 print(item.version)
    #         "
    #         """
    #     )

    # get_modpath_python = "import ubelt; print(ubelt.modname_to_modpath(f'{self.mod_name}'))"
    get_modpath_python = f'import {self.mod_name}, os; print(os.path.dirname({self.mod_name}.__file__))'
    get_modpath_bash = f'python -c "{get_modpath_python}"'

    test_command = self.config['test_command']

    if test_command == 'auto':
        test_command = [
            Yaml.CodeBlock(
                'python -m pytest --verbose --xdoctest --cov-config ../pyproject.toml --cov-report term --durations=100 --cov="$MOD_NAME" "$MOD_DPATH" ../tests'
            ),
            'echo "pytest command finished, moving the coverage file to the repo root"',
        ]
    else:
        if isinstance(test_command, str):
            test_command = [Yaml.CodeBlock(test_command)]

    # export UV_EXTRA_INDEX_URL="https://download.pytorch.org/whl/nightly/cpu https://download.pytorch.org/whl/nightly/cu126"

    if plan is None:
        plan = make_ci_plan(self)
    workspace_sources = make_workspace_source_args(self, plan=plan)

    use_lockfile_ci = ci_plan.uses_lockfile_ci(self)
    if use_lockfile_ci:
        install_helpers = [
            'echo "Installing helpers: setuptools"',
            'python -m uv pip install --resolution=highest "setuptools>=77" setuptools_scm wheel build -U',  # is this necessary?
            'echo "Installing helpers: tomli and pkginfo"',
            'python -m uv pip install --resolution=highest tomli pkginfo packaging',
        ]
    else:
        install_helpers = [
            'echo "Installing helpers: setuptools"',
            f'{self.PIP_INSTALL} "setuptools>=77" setuptools_scm wheel build -U',  # is this necessary?
            'echo "Installing helpers: tomli and pkginfo"',
            f'{self.PIP_INSTALL} tomli pkginfo packaging',
        ]

    # Note: export does not expose the environment variable to subsequent jobs.
    install_wheel_commands = (
        [
            'echo "Finding the path to the wheel"',
            f'ls {wheelhouse_dpath} || echo "{wheelhouse_dpath} does not exist"',
            'echo "Installing helpers: update pip"',
            f'{self.UPDATE_PIP}',
            *install_helpers,
            f'export WHEEL_FPATH=$({get_wheel_fpath_bash})',
            # f'export MOD_VERSION=$({get_mod_version_bash})',
        ]
        + special_install_lines
        + [
            'echo "WHEEL_FPATH=$WHEEL_FPATH"',
            'echo "INSTALL_EXTRAS=$INSTALL_EXTRAS"',
            'echo "USE_UV_LOCK=$USE_UV_LOCK"',
            'echo "LOCK_REQUIREMENTS=$LOCK_REQUIREMENTS"',
            # 'echo "MOD_VERSION=$MOD_VERSION"',
            # This helps but doesn't solve the problem.
            # https://github.com/Erotemic/xdoctest/pull/158#discussion_r1697092781
            # 'echo "Downloading dependencies from pypi"',
            # f'pip download "{self.mod_name}[$INSTALL_EXTRAS]==$MOD_VERSION" --dest wheeldownload',
            # f'echo "Overwriting pypi {self.mod_name} wheel"',
            # 'cp wheelhouse/* wheeldownload/',
            # f'pip install --prefer-binary "{self.mod_name}[$INSTALL_EXTRAS]==$MOD_VERSION" -f wheeldownload --no-index',
            # TODO: flag to allow prerelease?
            # f'{self.PIP_INSTALL_PREFER_BINARY} --prerelease=allow "{self.pkg_name}[$INSTALL_EXTRAS]==$MOD_VERSION" -f {wheelhouse_dpath}',
            'if [[ -n "${INSTALL_EXTRAS:-}" ]]; then',
            '    INSTALL_TARGET="${WHEEL_FPATH}[${INSTALL_EXTRAS}]"',
            'else',
            '    INSTALL_TARGET="${WHEEL_FPATH}"',
            'fi',
            'echo "INSTALL_TARGET=$INSTALL_TARGET"',
        ]
    )

    if use_lockfile_ci:
        # uv.lock is the authoritative dependency lock. The per-extra
        # requirements files are temporary exports, not separately maintained
        # input files. This also works for a freshly normalized repository
        # where requirements/locks/*.txt has not been generated or committed.
        emit_flag = (
            '--no-emit-workspace' if plan.workspace_members else '--no-emit-project'
        )
        install_wheel_commands += [
            'LOCK_ARGS=()',
            'if [[ "${USE_UV_LOCK:-false}" == "true" ]]; then',
            '    if [[ -z "${LOCK_REQUIREMENTS:-}" ]]; then',
            '        echo "USE_UV_LOCK=true but LOCK_REQUIREMENTS is empty"',
            '        exit 1',
            '    fi',
            '    if [[ ! -f uv.lock ]]; then',
            '        echo "Missing uv.lock; run dev/refresh_locks.sh and commit uv.lock"',
            '        exit 1',
            '    fi',
            '    UV_EXPORT_EXTRAS=()',
            '    if [[ -n "${INSTALL_EXTRAS:-}" ]]; then',
            '        IFS="," read -r -a UV_EXTRAS <<< "$INSTALL_EXTRAS"',
            '        for extra in "${UV_EXTRAS[@]}"; do',
            '            UV_EXPORT_EXTRAS+=(--extra "$extra")',
            '        done',
            '    fi',
            '    mkdir -p "$(dirname "$LOCK_REQUIREMENTS")"',
            '    echo "Exporting constraints from uv.lock for ${INSTALL_EXTRAS:-runtime}"',
            # --locked checks freshness; --frozen would silently accept a
            # stale lock left over from before the packaging migration.
            join_shell_parts(
                '    python -m uv export --locked',
                emit_flag,
                '--format requirements.txt --no-hashes',
                '"${UV_EXPORT_EXTRAS[@]}"',
                '-o "$LOCK_REQUIREMENTS"',
            ),
            '    LOCK_ARGS=(--constraint "$LOCK_REQUIREMENTS")',
            'fi',
            # uv prefers binary wheels by default; the pip --prefer-binary
            # flag does not exist in ``uv pip install`` and was rejected at
            # runtime, so omit it here.
            join_shell_parts(
                'python -m uv pip install --prerelease=allow',
                '"${LOCK_ARGS[@]}"',
                workspace_sources,
                '"${INSTALL_TARGET}"',
            ),
        ]
    else:
        install_wheel_commands += [
            join_shell_parts(
                self.PIP_INSTALL_PREFER_BINARY,
                workspace_sources,
                '"${INSTALL_TARGET}"',
            ),
        ]

    install_wheel_commands += [
        'echo "Install finished."',
    ]

    test_wheel_commands = (
        [
            'echo "Creating test sandbox directory"',
            f'export WORKSPACE_DNAME="{workspace_dname}"',
            'echo "WORKSPACE_DNAME=$WORKSPACE_DNAME"',
            'mkdir -p $WORKSPACE_DNAME',
            'echo "cd-ing into the workspace"',
            'cd $WORKSPACE_DNAME',
            'pwd',
            'ls -altr',
            # 'pip freeze',
            '# Get the path to the installed package and run the tests',
            f'export MOD_DPATH=$({get_modpath_bash})',
            f'export MOD_NAME={self.mod_name}',
            Yaml.CodeBlock(
                """
            echo "
            ---
            MOD_DPATH = $MOD_DPATH
            ---
            running the pytest command inside the workspace
            ---
            "
            """
            ),
        ]
        + custom_before_test_lines
        + test_command
        + custom_after_test_commands
    )

    install_and_test_wheel_parts = {
        'install_wheel_commands': install_wheel_commands,
        'test_wheel_commands': test_wheel_commands,
    }
    return install_and_test_wheel_parts


def make_windows_msvc_bash_path_commands() -> list[str]:
    """Prioritize the selected MSVC linker inside Git Bash on Windows.

    Git Bash prepends its own ``usr/bin`` directory, which contains an
    unrelated ``link.exe``.  Rust-backed Python packages then invoke that
    program instead of Microsoft's linker when they must build from source.

    ``ilammy/msvc-dev-cmd`` already puts the selected compiler directory on
    ``PATH``.  ``cl.exe`` has no Git-Bash name collision, so locate it after
    Bash starts and prepend its directory.  This follows the toolchain chosen
    by the action without coupling generated workflows to its private
    architecture environment variables.
    """
    return [
        'if [[ "${RUNNER_OS:-}" == "Windows" ]]; then',
        '    MSVC_CL_EXE="$(command -v cl.exe || true)"',
        '    if [[ -n "$MSVC_CL_EXE" ]]; then',
        '        MSVC_LINK_DIR="$(dirname "$MSVC_CL_EXE")"',
        '        export PATH="$MSVC_LINK_DIR:$PATH"',
        '        hash -r',
        '        echo "Prioritized MSVC linker directory: $MSVC_LINK_DIR"',
        '        echo "Resolved link.exe: $(command -v link.exe || true)"',
        '    else',
        '        echo "MSVC cl.exe was not found; leaving PATH unchanged"',
        '    fi',
        'fi',
    ]


def get_supported_platform_info(self):
    """
    CommandLine:
        xdoctest -m /home/joncrall/code/xcookie/xcookie/builders/common_ci.py get_supported_platform_info
        xdoctest -m xcookie.builders.common_ci get_supported_platform_info

    Example:
        >>> from xcookie.builders.github_actions import *  # NOQA
        >>> from xcookie.builders.common_ci import *  # NOQA
        >>> from xcookie.main import XCookieConfig
        >>> from xcookie.main import TemplateApplier
        >>> config = XCookieConfig(tags=['purepy'], remote_group='Org', repo_name='Repo')
        >>> self = TemplateApplier(config)
        >>> supported_platform_info = get_supported_platform_info(self)
        >>> import ubelt as ub
        >>> print(f'supported_platform_info = {ub.urepr(supported_platform_info, nl=2)}')
    """
    os_list = []

    # TODO: maybe allow pinning, or list out what the options are
    # https://docs.github.com/en/actions/using-github-hosted-runners/about-github-hosted-runners/about-github-hosted-runners#standard-github-hosted-runners-for-public-repositories
    # I think this only matters for github?
    if 'linux' in self.config['os']:
        os_list.append('ubuntu-latest')
    if 'osx' in self.config['os']:
        os_list.append('macOS-latest')
    if 'win' in self.config['os']:
        os_list.append('windows-latest')
        # os_list.append('windows-11-arm')

    if 'binpy-ubuntu-arm' in self.config['tags']:
        # From TTsangSC:
        # Overhead of building ARM wheels on Intel Linux nodes is unreasonably high
        # (20s build time per wheel vs 3m); it's better to just spin another runner
        # up to build them natively
        os_list.append('ubuntu-24.04-arm')

    cpython_versions = self.config['ci_cpython_versions']
    pypy_versions = [f'pypy-{v}' for v in self.config['ci_pypy_versions']]
    # 3.4 is broken on github actions it seems
    cpython_versions_non34 = [v for v in cpython_versions if v != '3.4']
    supported_py_versions = self.config['supported_python_versions']
    if len(supported_py_versions) == 0:
        raise Exception('no supported python versions?')

    from xcookie import constants

    INFO_LUT = {
        row['version']: row for row in constants.KNOWN_PYTHON_VERSION_INFO
    }

    def _parse_pyver_tuple(pyver):
        parts = [p for p in str(pyver).split('.') if p.isdigit()]
        return tuple(int(p) for p in parts[:2])

    if 'binpy' in self.config['tags']:
        min_py = _parse_pyver_tuple(self.config['min_python'])
        if min_py < (3, 9):
            raise ValueError(
                'xcookie does not support generating binpy workflows for Python < 3.9. '
                'Bump min_python to >= 3.9 or disable binpy.'
            )
        for ver in supported_py_versions:
            if _parse_pyver_tuple(ver) < (3, 9):
                raise ValueError(
                    f'binpy requested with python-version={ver}, but xcookie requires >=3.9 for binpy'
                )
        for ver in cpython_versions:
            if _parse_pyver_tuple(ver) < (3, 9):
                raise ValueError(
                    f'binpy requested with python-version={ver}, but xcookie requires >=3.9 for binpy'
                )

    # Choose which Python version will be the "main" one we use for version
    # agnostic jobs.
    main_python_version = self.config['main_python']
    if main_python_version == 'max':
        main_python_version = None
        for pyver in supported_py_versions[::-1]:
            info = INFO_LUT[pyver]
            if info.get('is_prerelease'):
                continue
            main_python_version = pyver
            break
        if main_python_version is None:
            main_python_version = supported_py_versions[-1]
    elif main_python_version == 'min':
        main_python_version = supported_py_versions[0]
    else:
        main_python_version = str(main_python_version)

    # main_python_version = '3.13'

    # TODO: find a nicer way to codify the idea that the supported python
    # version needs to map to something github actions knows about, which could
    # be a prerelease version.
    cpython_versions_non34_ = []
    cpython_versions_non34_non_prerelease_ = []
    prerelease_python_versions = []
    for pyver in cpython_versions_non34:
        info = INFO_LUT[pyver]
        if info.get('is_prerelease'):
            prerelease_python_versions.append(pyver)
        if 'github_action_version' in info:
            pyver = info['github_action_version']
        cpython_versions_non34_.append(pyver)
        if not info.get('is_prerelease'):
            cpython_versions_non34_non_prerelease_.append(pyver)
    cpython_versions_non34 = cpython_versions_non34_

    extras_versions_templates = {
        'full-loose': self.config['ci_versions_full_loose'],
        'full-strict': self.config['ci_versions_full_strict'],
        'minimal-loose': self.config['ci_versions_minimal_loose'],
        'minimal-strict': self.config['ci_versions_minimal_strict'],
    }
    extras_versions = {}
    for k, v in extras_versions_templates.items():
        if v == '' or v is None:
            v = []
        elif v == 'min':
            v = [cpython_versions_non34_[0]]
        elif v == 'max':
            max_candidates = cpython_versions_non34_non_prerelease_
            if not max_candidates:
                max_candidates = cpython_versions_non34_
            v = [max_candidates[-1]]
            # v = [cpython_versions_non34_[-1]]
        elif v == 'main':
            v = [main_python_version]
        elif v == '*':
            # The normal dependency-variant matrix is a CPython matrix. PyPy
            # compatibility is scheduled separately by ci_model using the
            # minimal-loose dependency surface. This prevents optional binary
            # stacks from turning a core PyPy compatibility check into a
            # source-build test of unrelated third-party packages.
            v = cpython_versions_non34
        else:
            raise KeyError(v)
        extras_versions[k] = v

    # NOTE, the os-list that we build on may be different than the one we ant
    # to test on.

    supported_platform_info = {
        'os_list': os_list,
        'cpython_versions': cpython_versions_non34,
        'pypy_versions': pypy_versions,
        'prerelease_python_versions': prerelease_python_versions,
        # 'min_python_version': supported_py_versions[0],
        # 'max_python_version': supported_py_versions[-1],
        'main_python_version': main_python_version,
        'install_extra_versions': extras_versions,
    }

    print(
        f'supported_platform_info = {ub.urepr(supported_platform_info, nl=1)}'
    )
    return supported_platform_info


def _py_shell_command(code: str) -> str:
    """Return a shell-safe ``python -c`` command."""
    return 'python -c ' + shlex.quote(code)


def make_project_version_getter(self) -> str:
    """Return a shell command that prints the project version.

    Historically generated deploy jobs imported ``setup.VERSION``.  That is
    invalid for pyproject-only repositories.  When ``setup.py`` is disabled,
    statically parse ``__version__`` from the package ``__init__`` module
    instead of importing the project package or its runtime dependencies.
    """
    if self.config['use_setup_py']:
        return 'python -c "import setup; print(setup.VERSION)"'

    rel_init = (self.rel_mod_dpath / '__init__.py').as_posix()
    py_code = (
        'import ast, pathlib; '
        f'tree = ast.parse(pathlib.Path({rel_init!r}).read_text()); '
        'print(next(ast.literal_eval(n.value) for n in tree.body '
        'if isinstance(n, ast.Assign) '
        'and any(getattr(t, "id", None) == "__version__" '
        'for t in n.targets)))'
    )
    return _py_shell_command(py_code)


def make_project_version_assignment(
    self, variable: str = 'VERSION', export: bool = False
) -> str:
    """Return a shell assignment for the current project version."""
    prefix = 'export ' if export else ''
    return f'{prefix}{variable}=$({make_project_version_getter(self)})'
