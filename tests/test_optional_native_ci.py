"""A pure fallback distribution may have optional native qualification jobs."""
from types import SimpleNamespace

from xcookie.builders import ci_plan, github_actions, gitlab_ci
from xcookie.util_yaml import Yaml


def test_source_check_evidence(monkeypatch):
    config = {
        'defaultbranch': 'main',
        'ci_source_checks': {
            'native-abi3': {'python_version': '3.10', 'commands': ['python dev/qualify.py'],
                            'artifact_paths': ['wheelhouse/*.whl', 'report.json']},
            'plain': {'commands': ['python -V']},
        },
    }
    checks = ci_plan.load_ci_source_checks(config)
    assert checks[0].artifact_paths == ('wheelhouse/*.whl', 'report.json')
    assert not checks[1].artifact_paths
    applier = SimpleNamespace(config=config, tags=['purepy', 'github'])
    plan = SimpleNamespace(ci_source_checks=checks)
    monkeypatch.setattr(github_actions.common_ci, 'get_supported_platform_info',
                        lambda self: {'main_python_version': '3.14'})
    text = github_actions.GitHubActionsRenderer(applier, plan).render_checks()
    data = Yaml.loads(text)
    assert 'workflow_dispatch' in data['on']
    steps = data['jobs']['check_native_abi3']['steps']
    assert steps[-1]['uses'].startswith('actions/upload-artifact@')
    assert steps[-1]['with']['name'] == 'check_native_abi3'
    assert steps[-1]['with']['path'].splitlines() == list(checks[0].artifact_paths)
    assert steps[-1]['with']['if-no-files-found'] == 'error'
    assert all('upload-artifact' not in s.get('uses', '') for s in data['jobs']['check_plain']['steps'])
    gitlab = Yaml.loads(gitlab_ci.make_gitlab_source_checks(applier, plan))
    assert gitlab['check/native-abi3']['artifacts']['paths'] == list(checks[0].artifact_paths)
    assert gitlab['check/native-abi3']['except']['refs'] == ['release']
    assert 'artifacts' not in gitlab['check/plain']
    assert ci_plan.load_ci_artifacts(config) == ()


def test_in_tree_backend_roundtrip(tmp_path):
    import toml
    from xcookie._toml import loads
    from xcookie.main import TemplateApplier, XCookieConfig

    command = ('python dev/ci/qualify_native.py --implementation c '
               '--output-dir wheelhouse/qualification/c-linux '
               '--versions 3.10 3.11 3.12 3.13 3.14')
    build_system = {'build-backend': '_project_backend', 'backend-path': ['native'],
                    'requires': ['setuptools>=77,<83']}
    (tmp_path / 'pyproject.toml').write_text(toml.dumps({
        'build-system': build_system,
        'tool': {'xcookie': {'tags': ['github', 'purepy'], 'mod_name': 'demo',
                            'repo_name': 'demo', 'use_setup_py': False,
                            'ci_source_checks': {'native': {'commands': [command],
                                                           'artifact_paths': ['wheelhouse/*.whl']}}}},
    }))
    cfg = XCookieConfig.load_from_cli_and_pyproject(argv=0, repodir=tmp_path,
            interactive=False, init_new_remotes=False, use_vcs=False)
    applier = TemplateApplier(cfg)
    applier._presetup()
    text = applier.build_pyproject()
    result = loads(text)
    assert result['build-system'] == build_system
    assert result['tool']['xcookie']['ci_source_checks']['native']['artifact_paths'] == ['wheelhouse/*.whl']
    assert 'setuptools' in result['tool']

    assert result['tool']['xcookie']['ci_source_checks']['native']['commands'] == [command]
    # Exercise the production loader against the formatted file, not just
    # the first generation from an easy-to-parse input.
    (tmp_path / 'pyproject.toml').write_text(text)
    cfg2 = XCookieConfig.load_from_cli_and_pyproject(
        argv=0, repodir=tmp_path, interactive=False,
        init_new_remotes=False, use_vcs=False)
    checks = ci_plan.load_ci_source_checks(cfg2)
    assert checks[0].commands == (command,)
    applier2 = TemplateApplier(cfg2)
    applier2._presetup()
    second = loads(applier2.build_pyproject())
    assert second['tool']['xcookie']['ci_source_checks'] == result['tool']['xcookie']['ci_source_checks']
    assert second['build-system'] == build_system
