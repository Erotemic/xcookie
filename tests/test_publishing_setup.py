"""Exercise the publishing setup action without contacting remote services."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
import yaml

from xcookie.publishing_setup import PublishingSetup


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv('GH_REPO', raising=False)
    workflow = tmp_path / '.github/workflows/release.yml'
    workflow.parent.mkdir(parents=True)
    workflow.write_text(yaml.safe_dump({'jobs': {
        'test_deploy': {
            'environment': 'testpypi',
            'permissions': {'id-token': 'write'},
            'steps': [{
                'uses': 'pypa/gh-action-pypi-publish@release/v1',
                'with': {'repository-url': 'https://test.pypi.org/legacy/'},
            }],
        },
        'live_deploy': {
            'environment': 'pypi',
            'permissions': {'id-token': 'write'},
            'steps': [{'uses': 'pypa/gh-action-pypi-publish@release/v1'}],
        },
    }}))
    return {
        'repodir': tmp_path,
        'pkg_name': 'my-package',
        'repo_name': 'different-repo',
        'url': 'https://github.com/AnyOrg/different-repo',
        'tags': ['github', 'purepy'],
        'ci_pypi_trusted_publishing': True,
        'deploy_pypi': True,
        'enable_gpg': False,
    }


def test_ensure_only_missing_environments(project, monkeypatch, capsys):
    environments = {'testpypi'}
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        assert cmd[:4] == ['gh', 'api', '--hostname', 'github.com']
        if '--paginate' in cmd:
            assert 'repos/AnyOrg/different-repo/environments?per_page=100' in cmd
            return subprocess.CompletedProcess(cmd, 0, '\n'.join(environments), '')
        assert cmd[4:] == [
            '--method', 'PUT', 'repos/AnyOrg/different-repo/environments/pypi',
            '--input', '-',
        ]
        assert kwargs['input'] == '{}'
        environments.add('pypi')
        return subprocess.CompletedProcess(cmd, 0, '{}', '')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    action = PublishingSetup(project)
    action.setup()
    assert action.created == ['pypi']
    assert action.existing == ['testpypi']
    action.setup()
    assert action.created == []
    assert action.existing == ['testpypi', 'pypi']
    assert len(calls) == 3
    assert 'Project name: my-package' in capsys.readouterr().out


def test_api_failure_does_not_create_environments(project, monkeypatch):
    run = Mock(return_value=subprocess.CompletedProcess([], 1, '', 'HTTP 403'))
    monkeypatch.setattr(subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='HTTP 403'):
        PublishingSetup(project).setup()
    run.assert_called_once()
    assert '--paginate' in run.call_args.args[0]


def test_dry_run_prints_workspace_publishers(project, monkeypatch, capsys):
    project['workspace_members'] = ['packages/extra']
    member = project['repodir'] / 'packages/extra'
    member.mkdir(parents=True)
    (member / 'pyproject.toml').write_text(
        '[project]\nname = "extra-package"\nversion = "1.0.0"\n'
    )
    run = Mock(side_effect=AssertionError('unexpected subprocess'))
    monkeypatch.setattr(subprocess, 'run', run)
    action = PublishingSetup(project, repo='OtherOrg/actual-repo')
    action.setup(dry_run=True)
    assert action.projects == ('my-package', 'extra-package')
    assert action.repo == 'OtherOrg/actual-repo'
    out = capsys.readouterr().out
    assert out.count('Project name: extra-package') == 2
    assert 'https://test.pypi.org/manage/account/publishing/' in out
    assert 'https://pypi.org/manage/account/publishing/' in out
    run.assert_not_called()


def test_disabled_or_stale_workflow_is_rejected(project, monkeypatch):
    run = Mock(side_effect=AssertionError('unexpected subprocess'))
    monkeypatch.setattr(subprocess, 'run', run)
    project['ci_pypi_trusted_publishing'] = False
    with pytest.raises(ValueError, match='disabled'):
        PublishingSetup(project).setup()
    project['ci_pypi_trusted_publishing'] = True
    workflow = project['repodir'] / '.github/workflows/release.yml'
    workflow.write_text(workflow.read_text().replace('id-token: write', 'id-token: read'))
    with pytest.raises(ValueError, match='id-token: write'):
        PublishingSetup(project).setup()
    run.assert_not_called()


def test_modal_cli_dispatch(project, monkeypatch):
    from xcookie.cli import XCookieCLI
    from xcookie.main import XCookieConfig

    load = Mock(return_value=project)
    monkeypatch.setattr(XCookieConfig, 'load_from_cli_and_pyproject', load)
    result = XCookieCLI.main(
        argv=['setup-publishing', str(project['repodir']), '--dry-run'],
        autocomplete=False,
    )
    assert isinstance(result, PublishingSetup)
    assert result.repo == 'AnyOrg/different-repo'
    load.assert_called_once_with(argv=False, repodir=str(project['repodir']))
