"""Resolve the correct GitHub secret target before executing any upload."""

import os
import subprocess
from unittest.mock import MagicMock

import pytest

import xcookie.secrets as secrets_mod
from xcookie.secrets import SecretRotator
from xcookie.util_command import find_bash_executable


class _Config(dict):
    def confirm(self, message):
        return True


def _config(tmp_path, *, tags=('github', 'erotemic'), **kwargs):
    return _Config(
        repodir=tmp_path,
        repo_name='ubelt',
        tags=list(tags),
        enable_gpg=True,
        ci_gpg_secret_transport='direct_ci',
        ci_pypi_trusted_publishing=True,
        **kwargs,
    )


def _add_remotes(tmp_path, remotes):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    for name, url in remotes.items():
        subprocess.run(
            ['git', '-C', str(tmp_path), 'remote', 'add', name, url],
            check=True,
        )


def test_secret_rotation_selects_tagged_repo_with_multiple_remotes(
    monkeypatch, tmp_path
):
    """Owner tags identify the target despite additional Git remotes."""
    _add_remotes(
        tmp_path,
        {
            'origin': 'git@github.com:Erotemic/ubelt.git',
            'fork': 'https://github.com/someone/ubelt.git',
            'other': 'https://github.com/someone/different.git',
        },
    )
    queue = MagicMock()
    queue.sync.return_value = queue
    queue.submit.return_value = queue
    monkeypatch.setattr(secrets_mod, 'make_command_queue', lambda **kw: queue)

    rotator = SecretRotator(_config(tmp_path))
    assert rotator._configured_github_repo_full_name() == 'Erotemic/ubelt'
    rotator.rotate_secrets()

    commands = [call.args[0] for call in queue.submit.call_args_list]
    script = '\n'.join(commands)
    assert (
        'if [[ -z "${GH_REPO:-}" ]]; then '
        'export GH_REPO=Erotemic/ubelt; fi'
    ) in script
    assert 'upload_github_gpg_secrets' in script
    assert 'upload_github_secrets' not in script
    assert queue.run.called


def test_secret_rotation_configured_github_url_takes_precedence(tmp_path):
    cfg = _config(
        tmp_path,
        github_url='https://github.com/OtherOwner/actual_repo.git',
    )
    assert (
        SecretRotator(cfg)._configured_github_repo_full_name()
        == 'OtherOwner/actual_repo'
    )


def test_secret_rotation_remote_group_takes_precedence(tmp_path):
    cfg = _config(
        tmp_path,
        remote_host='https://github.com',
        remote_group='DifferentOwner',
    )
    assert (
        SecretRotator(cfg)._configured_github_repo_full_name()
        == 'DifferentOwner/ubelt'
    )


def test_secret_rotation_can_match_project_remote_without_owner_tag(tmp_path):
    _add_remotes(
        tmp_path,
        {
            'origin': 'https://github.com/Erotemic/other-project.git',
            'mirror': 'git@github.com:Erotemic/ubelt.git',
            'gitlab': 'https://gitlab.example.org/group/ubelt.git',
        },
    )
    rotator = SecretRotator(_config(tmp_path, tags=('github',)))
    assert rotator._configured_github_repo_full_name() == 'Erotemic/ubelt'
    assert (
        rotator._github_org_environ()
        == 'setup_package_environs_github_erotemic'
    )


def test_secret_rotation_refuses_ambiguous_same_name_remotes(tmp_path):
    _add_remotes(
        tmp_path,
        {
            'origin': 'git@github.com:owner-one/ubelt.git',
            'mirror': 'https://github.com/owner-two/ubelt',
        },
    )
    rotator = SecretRotator(_config(tmp_path, tags=('github',)))
    with pytest.raises(ValueError, match='Ambiguous GitHub targets'):
        rotator._configured_github_repo_full_name()


def test_explicit_gh_repo_overrides_ambiguous_remotes(monkeypatch, tmp_path):
    _add_remotes(
        tmp_path,
        {
            'origin': 'git@github.com:owner-one/ubelt.git',
            'mirror': 'https://github.com/owner-two/ubelt',
        },
    )
    monkeypatch.setenv('GH_REPO', 'github.com/Erotemic/ubelt')
    rotator = SecretRotator(_config(tmp_path, tags=('github',)))
    assert rotator._configured_github_repo_full_name() == 'Erotemic/ubelt'
    assert (
        rotator._github_org_environ()
        == 'setup_package_environs_github_erotemic'
    )


def test_secret_rotation_preserves_explicit_gh_repo(monkeypatch, tmp_path):
    """The generated shell must not clobber a user-provided GH_REPO."""
    queue = MagicMock()
    queue.sync.return_value = queue
    queue.submit.return_value = queue
    monkeypatch.setattr(secrets_mod, 'make_command_queue', lambda **kw: queue)
    SecretRotator(_config(tmp_path)).rotate_secrets()
    script = '\n'.join(
        call.args[0] for call in queue.submit.call_args_list
    )
    assert 'if [[ -z "${GH_REPO:-}" ]]; then' in script
    assert '"${GH_REPO#github.com/}"' in script

    commands = [
        line for line in script.splitlines()
        if 'GH_REPO' in line or line.startswith('github_repo_full_name()')
    ]
    shell_script = '\n'.join(commands) + '\ngithub_repo_full_name'
    bash_executable = find_bash_executable()
    if bash_executable is None:
        pytest.skip('Bash is required (Git Bash on Windows)')
    for initial, expected in [
        ('', 'Erotemic/ubelt'),
        ('someone/another-repo', 'someone/another-repo'),
        ('github.com/someone/other', 'someone/other'),
    ]:
        result = subprocess.run(
            [bash_executable, '-c', shell_script],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, 'GH_REPO': initial},
        )
        assert result.stdout == expected


@pytest.mark.parametrize('backend', ['github', 'gitlab', 'all'])
def test_selected_backend_controls_upload_plan(monkeypatch, tmp_path, backend):
    config = _config(tmp_path, tags=('github', 'erotemic', 'gitlab', 'kitware'))
    config['ci_pypi_trusted_publishing'] = False
    original_tags = config['tags'].copy()
    queue = MagicMock()
    queue.sync.return_value = queue
    queue.submit.return_value = queue
    monkeypatch.setattr(secrets_mod, 'make_command_queue', lambda **kw: queue)
    SecretRotator(config, backend=backend).rotate_secrets()
    script = '\n'.join(call.args[0] for call in queue.submit.call_args_list)
    github = backend in {'github', 'all'}
    gitlab = backend in {'gitlab', 'all'}
    assert ('setup_package_environs_github_erotemic' in script) == github
    assert ('upload_github_gpg_secrets' in script) == github
    assert ('upload_github_secrets direct_gpg' in script) == github
    assert ('setup_package_environs_gitlab_kitware' in script) == gitlab
    assert ('upload_gitlab_gpg_secrets' in script) == gitlab
    assert ('upload_gitlab_repo_secrets direct_gpg' in script) == gitlab
    assert ('GH_REPO' in script) == github
    assert config['tags'] == original_tags
    assert queue.run.called


def test_gitlab_only_does_not_resolve_ambiguous_github_remotes(
    monkeypatch, tmp_path
):
    monkeypatch.delenv('GH_REPO', raising=False)
    _add_remotes(tmp_path, {
        'origin': 'https://github.com/owner-one/ubelt',
        'mirror': 'https://github.com/owner-two/ubelt',
    })
    config = _config(tmp_path, tags=('github', 'gitlab'))
    rotator = SecretRotator(config, backend='gitlab')
    assert [b['name'] for b in rotator._secret_rotation_backends()] == ['gitlab']
    with pytest.raises(ValueError, match='Ambiguous GitHub targets'):
        SecretRotator(config)._secret_rotation_backends()


@pytest.mark.parametrize('backend', ['gitlab', 'invalid'])
def test_unavailable_backend_fails_before_creating_queue(
    monkeypatch, tmp_path, backend
):
    queue_factory = MagicMock()
    monkeypatch.setattr(secrets_mod, 'make_command_queue', queue_factory)
    with pytest.raises(ValueError, match='backend'):
        SecretRotator(_config(tmp_path), backend=backend).rotate_secrets()
    queue_factory.assert_not_called()
