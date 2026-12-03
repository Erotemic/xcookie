"""Repository secret-rotation action used by the modal CLI."""

from __future__ import annotations

import os
import shlex
import subprocess
from typing import Any

import ubelt as ub

from xcookie.publishing import trusted_publishing_enabled
from xcookie.util_command import make_command_queue
from xcookie.vcs.url import GitURL


class SecretRotator:
    """Rotate configured CI secrets for an existing xcookie repository."""

    def __init__(self, config: Any, *, backend: str = 'all') -> None:
        if backend not in {'all', 'github', 'gitlab'}:
            raise ValueError(f'Unknown secret rotation backend: {backend!r}')
        self.config = config
        self.repodir = ub.Path(config['repodir'])
        self.backend = backend

    @staticmethod
    def _github_repo_from_url(url: str) -> str | None:
        """Extract a GitHub ``owner/repo`` from a Git remote URL."""
        try:
            info = GitURL(url).info
        except (IndexError, KeyError, ValueError):
            return None
        if info.get('host', '').lower() != 'github.com':
            return None
        owner = info.get('group', '')
        repo_name = info.get('repo_name', '').removesuffix('.git')
        if owner and repo_name:
            return f'{owner}/{repo_name}'
        return None

    def _matching_github_remotes(self, repo_name: str) -> list[str]:
        """Find GitHub remotes for this project, ignoring unrelated remotes."""
        try:
            proc = subprocess.run(
                ['git', 'remote', '-v'],
                cwd=self.repodir,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return []
        if proc.returncode != 0:
            return []

        candidates: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) < 2:
                continue
            full_name = self._github_repo_from_url(parts[1])
            if full_name is None:
                continue
            if full_name.partition('/')[2].lower() == repo_name.lower():
                candidates.setdefault(full_name.lower(), full_name)
        return sorted(candidates.values())

    def _configured_github_repo_full_name(self) -> str | None:
        """Resolve a secret target without choosing an unrelated Git remote.

        An explicit GitHub URL wins. Otherwise, use an explicitly configured
        GitHub group, a known owner tag, or a uniquely matching GitHub remote.
        An explicitly supplied ``GH_REPO`` always takes precedence.
        """
        env_repo = os.environ.get('GH_REPO')
        if env_repo:
            return env_repo.removeprefix('github.com/')

        for url in [
            self.config.get('github_url', None),
            self.config.get('url', None),
        ]:
            if isinstance(url, str) and url:
                full_name = self._github_repo_from_url(url)
                if full_name is not None:
                    return full_name

        repo_name = self.config.get('repo_name', None)
        if not isinstance(repo_name, str) or not repo_name:
            return None

        host = self.config.get('remote_host', None)
        group = self.config.get('remote_group', None)
        if isinstance(host, str) and isinstance(group, str) and group:
            host = host.removeprefix('https://').removeprefix('http://')
            if host.rstrip('/').lower() == 'github.com':
                return f'{group}/{repo_name}'

        # These tags already select owner-specific GitHub credentials.
        # Match the owner used by xcookie's regular remote-info defaults.
        tags = set(self.config['tags'])
        if 'erotemic' in tags:
            return f'Erotemic/{repo_name}'
        if 'pyutils' in tags:
            return f'pyutils/{repo_name}'

        matches = self._matching_github_remotes(repo_name)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(
                f'Ambiguous GitHub targets for {repo_name!r}: {matches!r}. '
                'Set GH_REPO=owner/repo or configure github_url.'
            )
        return None

    def _github_org_environ(self) -> str:
        """Resolve the org-specific GitHub environment export function."""
        tags = self.config['tags']
        if 'erotemic' in tags:
            return 'setup_package_environs_github_erotemic'
        if 'pyutils' in tags:
            return 'setup_package_environs_github_pyutils'

        owner_to_environ = {
            'erotemic': 'setup_package_environs_github_erotemic',
            'pyutils': 'setup_package_environs_github_pyutils',
        }
        repo_full_name = self._configured_github_repo_full_name()
        owner = (
            repo_full_name.partition('/')[0].lower()
            if repo_full_name is not None
            else None
        )
        environ = owner_to_environ.get(owner) if owner is not None else None
        if environ is None:
            raise Exception(
                'Cannot determine which GitHub org secret-config to use for '
                'the github backend. Add an org tag (e.g. "erotemic" or '
                f'"pyutils") to tags, or extend _github_org_environ for '
                f'owner={owner!r}.'
            )
        return environ

    def _secret_rotation_backends(self) -> list[dict[str, Any]]:
        """Determine the CI backends whose secrets should be rotated."""
        tags = set(self.config['tags'])
        configured = []
        if {'github', 'erotemic', 'pyutils'} & tags:
            configured.append('github')
        if {'gitlab', 'kitware'} & tags:
            configured.append('gitlab')
        if not configured:
            raise ValueError(
                'No known CI backend in tags; expected one of '
                '{github, erotemic, pyutils, gitlab, kitware}. '
                f'Got tags={sorted(tags)!r}'
            )
        if self.backend == 'all':
            selected = configured
        elif self.backend in configured:
            selected = [self.backend]
        else:
            raise ValueError(
                f'Secret rotation backend {self.backend!r} is not configured; '
                f'available backends: {configured!r}'
            )

        # Select before resolving credentials and remotes: problems with
        # an unselected provider must not prevent rotation on the other.
        backends = []
        if 'github' in selected:
            backends.append(
                {
                    'name': 'github',
                    'environ_export': self._github_org_environ(),
                    'upload_secret_cmd': 'upload_github_secrets',
                    'gpg_upload_cmd': 'upload_github_gpg_secrets',
                    'is_github': True,
                    'repo_full_name': self._configured_github_repo_full_name(),
                }
            )

        if 'gitlab' in selected:
            backends.append(
                {
                    'name': 'gitlab',
                    'environ_export': 'setup_package_environs_gitlab_kitware',
                    'upload_secret_cmd': 'upload_gitlab_repo_secrets',
                    'gpg_upload_cmd': 'upload_gitlab_gpg_secrets',
                    'is_github': False,
                }
            )

        return backends

    def rotate_secrets(self) -> None:
        """Print the rotation plan, confirm it, then execute it."""
        setup_secrets_fpath = self.repodir / 'dev/setup_secrets.sh'
        enable_gpg = self.config['enable_gpg']
        ci_gpg_transport = self.config.get(
            'ci_gpg_secret_transport', 'encrypted_repo'
        )
        use_direct_gpg = ci_gpg_transport == 'direct_ci'
        backends = self._secret_rotation_backends()

        script = make_command_queue(
            cwd=self.repodir, backend='serial', log=False
        )
        script.submit(f'source {setup_secrets_fpath}', log=False)

        for backend in backends:
            environ_export = backend['environ_export']
            upload_secret_cmd = backend['upload_secret_cmd']
            gpg_upload_cmd = backend['gpg_upload_cmd']
            provider = backend['name']
            is_github = backend['is_github']
            use_trusted_publishing = trusted_publishing_enabled(
                self.config, provider
            )

            script.sync().submit(
                f'echo "===== Rotating secrets for {backend["name"]}'
                ' backend ====="',
                log=False,
            )
            if is_github and backend.get('repo_full_name'):
                repo_full_name = shlex.quote(backend['repo_full_name'])
                # The caller's GH_REPO takes precedence over config and
                # remote inference, including in older generated scripts.
                script.sync().submit(
                    'if [[ -z "${GH_REPO:-}" ]]; then '
                    f'export GH_REPO={repo_full_name}; fi',
                    log=False,
                )
                script.sync().submit(
                    'github_repo_full_name(){ '
                    "printf '%s' \"${GH_REPO#github.com/}\"; }",
                    log=False,
                )
            script.sync().submit(f'{environ_export}', log=False)

            if enable_gpg:
                if use_direct_gpg:
                    script.sync().submit(gpg_upload_cmd, log=False)
                else:
                    script.sync().submit(
                        'export_encrypted_code_signing_keys', log=False
                    )

            skip_non_gpg = (
                use_trusted_publishing
                and is_github
                and (not enable_gpg or use_direct_gpg)
            )

            if skip_non_gpg:
                script.sync().submit(
                    'echo "Trusted publishing + direct GPG (or no GPG):'
                    ' no additional CI secrets to upload."',
                    log=False,
                )
            elif use_trusted_publishing:
                if is_github:
                    mode = 'trusted_publishing'
                else:
                    mode = (
                        'trusted_publishing_direct_gpg'
                        if use_direct_gpg or not enable_gpg
                        else 'trusted_publishing_encrypted_gpg'
                    )
                script.sync().submit(
                    f'{upload_secret_cmd} {mode}', log=False
                )
            elif use_direct_gpg:
                script.sync().submit(
                    f'{upload_secret_cmd} direct_gpg', log=False
                )
            else:
                script.sync().submit(f'{upload_secret_cmd}', log=False)

        script.rprint()
        if self.backend != 'all' and enable_gpg and not use_direct_gpg:
            print(
                'Note: encrypted_repo GPG rotation rewrites shared local '
                'encrypted key artifacts. Other CI backends using those '
                'artifacts may need a matching CI_SECRET.'
            )
        if self.config.confirm('Ready to rotate secrets?'):
            script.run()
