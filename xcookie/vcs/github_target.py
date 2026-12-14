"""Resolve GitHub repository targets independently of credentials."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xcookie.vcs.url import GitURL


def github_repo_from_url(url: str) -> str | None:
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


def _matching_github_remotes(repodir: Path, repo_name: str) -> list[str]:
    """Find GitHub remotes for this project, ignoring unrelated remotes."""
    try:
        proc = subprocess.run(
            ['git', 'remote', '-v'],
            cwd=repodir,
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
        full_name = github_repo_from_url(parts[1])
        if full_name is None:
            continue
        if full_name.partition('/')[2].lower() == repo_name.lower():
            candidates.setdefault(full_name.lower(), full_name)
    return sorted(candidates.values())


def resolve_github_repo(config: Mapping[str, Any], repodir: Path) -> str | None:
    """Resolve a GitHub repository target without choosing an unrelated Git remote.

    An explicit GitHub URL wins. Otherwise, use an explicitly configured
    GitHub group, a known owner tag, or a uniquely matching GitHub remote.
    An explicitly supplied ``GH_REPO`` always takes precedence.
    """
    env_repo = os.environ.get('GH_REPO')
    if env_repo:
        return env_repo.removeprefix('github.com/')

    for url in [
        config.get('github_url', None),
        config.get('url', None),
    ]:
        if isinstance(url, str) and url:
            full_name = github_repo_from_url(url)
            if full_name is not None:
                return full_name

    repo_name = config.get('repo_name', None)
    if not isinstance(repo_name, str) or not repo_name:
        return None

    host = config.get('remote_host', None)
    group = config.get('remote_group', None)
    if isinstance(host, str) and isinstance(group, str) and group:
        host = host.removeprefix('https://').removeprefix('http://')
        if host.rstrip('/').lower() == 'github.com':
            return f'{group}/{repo_name}'

    # These tags already select owner-specific GitHub credentials.
    # Match the owner used by xcookie's regular remote-info defaults.
    tags = set(config['tags'])
    if 'erotemic' in tags:
        return f'Erotemic/{repo_name}'
    if 'pyutils' in tags:
        return f'pyutils/{repo_name}'

    matches = _matching_github_remotes(repodir, repo_name)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(
            f'Ambiguous GitHub targets for {repo_name!r}: {matches!r}. '
            'Set GH_REPO=owner/repo or configure github_url.'
        )
    return None
