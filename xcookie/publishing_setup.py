"""Set up GitHub environments for xcookie's PyPI Trusted Publishing."""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from packaging.utils import canonicalize_name

from xcookie.publishing import trusted_publishing_enabled
from xcookie.vcs.github_target import resolve_github_repo

WORKFLOW_PATH = '.github/workflows/release.yml'
# These are the two targets rendered by xcookie's GitHub release workflow.
PUBLISH_TARGETS = (
    ('test_deploy', 'testpypi', 'https://test.pypi.org'),
    ('live_deploy', 'pypi', 'https://pypi.org'),
)


class PublishingSetup:
    """Ensure environments exist without changing their protection settings."""

    def __init__(self, config: Any, *, repo: str | None = None) -> None:
        self.config = config
        self.repodir = Path(config['repodir']).expanduser().resolve()
        self.repo_override = repo
        self.repo: str | None = None
        self.projects: tuple[str, ...] = ()
        self.created: list[str] = []
        self.existing: list[str] = []

    def _validate_workflow(self) -> None:
        """Check actual generated YAML, not just the configuration intent."""
        import yaml

        workflow_path = self.repodir / WORKFLOW_PATH
        if not workflow_path.is_file():
            raise ValueError(
                f'Missing {workflow_path}; generate the release workflow first.'
            )
        workflow = yaml.safe_load(workflow_path.read_text(encoding='utf-8'))
        if not isinstance(workflow, Mapping):
            raise ValueError(f'Invalid workflow mapping: {workflow_path}')
        jobs = workflow.get('jobs', {})
        for job_name, environment, index in PUBLISH_TARGETS:
            job = jobs.get(job_name, {})
            env = job.get('environment')
            if isinstance(env, Mapping):
                env = env.get('name')
            publish_steps = [
                step
                for step in job.get('steps', [])
                if str(step.get('uses', '')).startswith(
                    'pypa/gh-action-pypi-publish@'
                )
            ]
            if (
                env != environment
                or (job.get('permissions') or {}).get('id-token') != 'write'
                or not publish_steps
            ):
                raise ValueError(
                    f'{WORKFLOW_PATH}: {job_name} must use Trusted Publishing '
                    f'with environment {environment!r} and id-token: write. '
                    'Regenerate the release workflow first.'
                )
            for step in publish_steps:
                options = step.get('with') or {}
                url = str(
                    options.get(
                        'repository-url', 'https://upload.pypi.org/legacy/'
                    )
                ).rstrip('/')
                allowed = {index + '/legacy'}
                if environment == 'pypi':
                    allowed.add('https://upload.pypi.org/legacy')
                if 'password' in options or url not in allowed:
                    raise ValueError(
                        f'{WORKFLOW_PATH}: {job_name} has a nonstandard '
                        'publishing destination or explicit password.'
                    )

    def _resolve(self) -> None:
        from xcookie.builders.ci_plan import load_workspace_members

        tags = set(self.config['tags'])
        if not {'github', 'erotemic', 'pyutils'} & tags:
            raise ValueError('setup-publishing requires GitHub CI.')
        if not (
            self.config.get('deploy', True)
            and self.config.get('deploy_pypi', True)
            and trusted_publishing_enabled(self.config, 'github')
        ):
            raise ValueError(
                'GitHub PyPI Trusted Publishing is disabled. Enable deploy, '
                'deploy_pypi, and ci_pypi_trusted_publishing, then regenerate.'
            )
        self._validate_workflow()
        repo = self.repo_override or resolve_github_repo(
            self.config, self.repodir
        )
        if repo:
            repo = repo.removeprefix('github.com/')
        if not repo or not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', repo):
            raise ValueError(
                'Cannot resolve a github.com owner/repo. '
                'Pass --repo=owner/repo or configure the repository URL.'
            )
        self.repo = repo
        names = [self.config['pkg_name']]
        names.extend(
            member.pkg_name
            for member in load_workspace_members(self.config)
            if member.publish
        )
        self.projects = tuple(
            dict.fromkeys(canonicalize_name(n) for n in names)
        )

    def _gh_api(self, *args: str, body: str | None = None) -> str:
        command = ['gh', 'api', '--hostname', 'github.com', *args]
        try:
            proc = subprocess.run(
                command,
                cwd=self.repodir,
                input=body,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as ex:
            raise RuntimeError(
                'Install GitHub CLI (gh) and run gh auth login first.'
            ) from ex
        if proc.returncode:
            raise RuntimeError(
                f'{shlex.join(command)} failed (exit {proc.returncode}): '
                f'{proc.stderr.strip() or proc.stdout.strip()}\n'
                'Check gh auth status and repository environment permissions.'
            )
        return proc.stdout

    def _print_registrations(self) -> None:
        assert self.repo is not None
        owner, repo_name = self.repo.split('/')
        print('\nRegister or verify these Trusted Publishers in your browser:')
        for _, environment, index in PUBLISH_TARGETS:
            print(f'\n{environment}:')
            print(f'  New projects: {index}/manage/account/publishing/')
            for project in self.projects:
                print(f'  Project name: {project}')
                print(
                    f'  Existing project: {index}/manage/project/'
                    f'{quote(project, safe="")}/settings/publishing/'
                )
                print(f'  Owner: {owner}')
                print(f'  Repository: {repo_name}')
                print(f'  Workflow filename: {Path(WORKFLOW_PATH).name}')
                print(f'  Environment: {environment}')
        print('\nPublisher registration is manual; no PyPI settings were changed.')

    def setup(self, *, dry_run: bool = False) -> None:
        """List environments, create missing ones, and print registration info."""
        self._resolve()
        self.created.clear()
        self.existing.clear()
        print(f'GitHub repository: {self.repo}')
        endpoint = f'repos/{self.repo}/environments'
        if dry_run:
            print('Dry run: would list environments and create missing ones:')
            for _, environment, _ in PUBLISH_TARGETS:
                print(f'  {environment}')
        else:
            # List all pages first. Authentication, permission, and network
            # errors must not be interpreted as missing environments.
            existing = {
                name.strip().casefold()
                for name in self._gh_api(
                    '--paginate',
                    f'{endpoint}?per_page=100',
                    '--jq',
                    '.environments[].name',
                ).splitlines()
            }
            for _, environment, _ in PUBLISH_TARGETS:
                if environment.casefold() in existing:
                    self.existing.append(environment)
                    print(f'  {environment}: exists (unchanged)')
                else:
                    self._gh_api(
                        '--method',
                        'PUT',
                        f'{endpoint}/{environment}',
                        '--input',
                        '-',
                        body='{}',
                    )
                    self.created.append(environment)
                    print(f'  {environment}: created')
        print(
            f'\nReview environment protections: '
            f'https://github.com/{self.repo}/settings/environments'
        )
        print(
            '  Restrict production deployments to your release refs '
            'and consider required reviewers.'
        )
        self._print_registrations()
