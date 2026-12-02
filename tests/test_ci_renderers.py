import pytest

from xcookie.builders import ci_model, common_ci
from xcookie.builders.action_versions import ACTION_VERSIONS
from xcookie.main import TemplateApplier, XCookieConfig


def _make_applier(
    tmp_path,
    *,
    tags,
    use_pyproject_requirements=False,
    min_python=None,
    max_python=None,
    use_setup_py=False,
    ci_allow_failure=None,
    ci_prerelease_python_policy=None,
    typecheck_extra_paths=None,
):
    kwargs = dict(
        repodir=tmp_path,
        repo_name='demo_pkg',
        mod_name='demo_pkg',
        tags=tags,
        interactive=False,
        test_variants=['minimal-strict', 'full-loose'],
    )
    if min_python is not None:
        kwargs['min_python'] = min_python
    if max_python is not None:
        kwargs['max_python'] = max_python
    cfg = XCookieConfig(**kwargs)
    cfg['enable_gpg'] = False
    cfg['deploy'] = False
    cfg['linter'] = False
    cfg['ci_cpython_versions'] = cfg['ci_cpython_versions'][-2:]
    cfg['use_pyproject_requirements'] = use_pyproject_requirements
    cfg['use_setup_py'] = use_setup_py
    if ci_allow_failure is not None:
        cfg['ci_allow_failure'] = ci_allow_failure
    if ci_prerelease_python_policy is not None:
        cfg['ci_prerelease_python_policy'] = ci_prerelease_python_policy
    if typecheck_extra_paths is not None:
        cfg['typecheck_extra_paths'] = typecheck_extra_paths
    self = TemplateApplier(cfg)
    self._presetup()
    return self


def test_github_purepy_uses_shared_workflow_plan_and_test_cases(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'purepy'])
    text = self.build_github_actions_tests()
    assert 'build_purepy_wheels:' in text
    assert 'test_purepy_wheels:' in text
    assert 'build_and_test_sdist:' in text
    assert '"setuptools>=77"' in text
    assert 'matrix:' in text
    assert 'install-extras:' in text
    assert (
        'minimal-strict' not in text
    )  # GitHub matrix stores extras, not variant keys
    # The tests workflow no longer runs on deploy-bearing refs at all;
    # release.yml owns them, so no job needs a release-ref guard.
    assert 'refs/heads/release' not in text
    assert 'concurrency:' in text
    assert 'cancel-in-progress: true' in text
    assert '3.15' in text
    # Matrix fields are always present because the setup-python step reads
    # them via matrix expressions. Stable versions must set them to false.
    assert "allow-prereleases: 'false'" in text
    assert "check-latest: 'false'" in text
    assert "allow-prereleases: 'true'" not in text
    assert "check-latest: 'true'" not in text
    assert 'Prioritized MSVC linker directory:' in text
    assert 'command -v cl.exe' in text
    assert 'VSCMD_ARG_HOST_ARCH' not in text
    assert 'VSCMD_ARG_TGT_ARCH' not in text
    assert text.index('Prioritized MSVC linker directory:') < text.index(
        'Installing helpers: update pip'
    )


def test_github_binpy_uses_shared_workflow_plan_and_test_cases(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'binpy'], min_python='3.10')
    text = self.build_github_actions_tests()
    assert 'build_binpy_wheels:' in text
    assert 'test_binpy_wheels:' in text
    assert 'build_and_test_sdist:' in text
    assert 'pypa/cibuildwheel' in text
    assert 'matrix:' in text
    assert 'install-extras:' in text
    # The tests workflow no longer runs on deploy-bearing refs at all;
    # release.yml owns them, so no job needs a release-ref guard.
    assert 'refs/heads/release' not in text
    assert 'concurrency:' in text
    assert 'cancel-in-progress: true' in text
    assert 'CIBW_ENABLE: cpython-prerelease' not in text
    cibw_version = ACTION_VERSIONS['pypa/cibuildwheel']
    assert f'pypa/cibuildwheel@{cibw_version}' in text


def test_github_only_python_315_uses_stable_setup(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        min_python='3.15',
        max_python='3.15',
    )
    tests_text = self.build_github_actions_tests()
    assert 'Set up Python max' not in tests_text
    assert '3.15' in tests_text
    assert "allow-prereleases: 'false'" in tests_text
    assert "check-latest: 'false'" in tests_text
    assert "allow-prereleases: 'true'" not in tests_text
    assert "check-latest: 'true'" not in tests_text

    release_text = self.build_github_actions_release()
    assert 'allow-prereleases:' not in release_text
    assert 'check-latest:' not in release_text


def test_gitlab_315_uses_stable_docker_image(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['gitlab', 'purepy'],
        min_python='3.15',
        max_python='3.15',
    )
    text = self.build_gitlab_ci()
    assert 'python:3.15' in text
    assert 'python:3.15-rc' not in text


def test_gitlab_purepy_render_uses_artifact_test_cases(tmp_path):
    self = _make_applier(tmp_path, tags=['gitlab', 'purepy'], min_python='3.10')
    text = self.build_gitlab_ci()
    assert 'build/sdist:' in text
    assert 'build/wheel:' in text
    assert 'build/cp' not in text
    assert 'test/full-loose/cp' in text
    assert 'test/minimal-strict/cp' in text
    assert 'export INSTALL_EXTRAS="tests,optional"' in text
    assert 'export INSTALL_EXTRAS="tests"' in text
    assert 'export USE_UV_LOCK="true"' in text
    assert 'export LOCK_REQUIREMENTS="requirements/locks/tests.txt"' in text
    assert 'tests-strict' not in text
    assert 'runtime-strict' not in text
    assert '"setuptools>=77"' in text


def test_gitlab_purepy_tests_share_one_wheel_build(tmp_path):
    from xcookie.util_yaml import Yaml

    self = _make_applier(tmp_path, tags=['gitlab', 'purepy'], min_python='3.10')
    text = self.build_gitlab_ci()
    body = Yaml.loads(text)

    wheel_build_jobs = [
        key
        for key in body
        if key.startswith('build/') and key != 'build/sdist'
    ]
    assert wheel_build_jobs == ['build/wheel']

    wheel_test_jobs = {
        key: job
        for key, job in body.items()
        if key.startswith('test/') and not key.startswith('test/sdist/')
    }
    artifact_test_cases = ci_model.make_artifact_test_cases(
        self, provider='gitlab'
    )
    assert len(wheel_test_jobs) == len(artifact_test_cases)
    assert all(
        job['needs'] == ['build/wheel'] for job in wheel_test_jobs.values()
    )


def test_gitlab_binpy_render_uses_artifact_test_cases(tmp_path):
    self = _make_applier(tmp_path, tags=['gitlab', 'binpy'], min_python='3.9')
    text = self.build_gitlab_ci()
    assert 'build/cp' in text
    assert 'test/full-loose/cp' in text
    assert 'test/minimal-strict/cp' in text
    assert 'export INSTALL_EXTRAS="tests,optional"' in text
    assert 'export INSTALL_EXTRAS="tests"' in text
    assert 'export USE_UV_LOCK="true"' in text
    assert 'export LOCK_REQUIREMENTS="requirements/locks/tests.txt"' in text
    assert 'tests-strict' not in text
    assert 'runtime-strict' not in text
    assert 'CIBW_BUILD:' in text


def test_gitlab_legacy_setup_py_render_keeps_synthetic_strict_extras(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['gitlab', 'purepy'],
        use_setup_py=True,
        use_pyproject_requirements=False,
    )
    text = self.build_gitlab_ci()
    assert 'export INSTALL_EXTRAS="tests-strict,runtime-strict"' in text


def test_gitlab_purepy_gdal_cases_select_strict_and_loose_requirement_files(
    tmp_path,
):
    self = _make_applier(tmp_path, tags=['gitlab', 'purepy', 'gdal'])
    text = self.build_gitlab_ci()
    assert 'requirements/gdal.txt' in text
    assert 'requirements/gdal-strict.txt' in text
    assert "sed 's/>=/==/'" in text
    assert '--find-links https://girder.github.io/large_image_wheels' in text


def test_github_binpy_historical_versionless_flag_is_reusable(tmp_path):
    """
    The historical ci_versionless_wheels flag retains its behavior through the
    reusable-wheel contract: one wheel per platform, no per-python build fanout,
    and no coverage combining in the build job. The vcpkg tag still composes
    with it in both test and release workflows.
    """
    self = _make_applier(
        tmp_path, tags=['github', 'binpy', 'vcpkg'], min_python='3.11'
    )
    self.config['ci_versionless_wheels'] = True
    tests_text = self.build_github_actions_tests()
    release_text = self.build_github_actions_release()

    for text in (tests_text, release_text):
        # Single build per platform: the skip matrix dimension and the
        # msvc/matrix related cibuildwheel env vars disappear; build/skip
        # selection lives in [tool.cibuildwheel] in pyproject.toml.
        assert 'cibw_skip:' not in text
        assert 'CIBW_SKIP' not in text
        assert 'VSCMD_ARG_TGT_ARCH' not in text
        assert 'stable-ABI wheels' in text
        # vcpkg support pieces (shared between tests and release builds).
        assert 'Restore vcpkg caches (Windows)' in text
        assert 'Save vcpkg caches (Windows, even on failure)' in text
        assert (
            'CMAKE_ARGS=-DCMAKE_TOOLCHAIN_FILE='
            'C:/vcpkg/scripts/buildsystems/vcpkg.cmake'
        ) in text
        assert 'PYTHONUTF8=1' in text

    # The reusable build job runs only a smoke test inside cibuildwheel,
    # so it must not try to combine or upload coverage (the test job still
    # does, hence the split-scope assertion).
    build_job_section = tests_text.split('test_binpy_wheels:')[0]
    assert 'Codecov' not in build_job_section
    assert 'combine coverage' not in build_job_section


def test_github_binpy_default_keeps_per_python_builds(tmp_path):
    """
    Without a reusable-wheel flag, repos that link against the CPython C API
    keep the per-python-version cibuildwheel builds.
    """
    self = _make_applier(tmp_path, tags=['github', 'binpy'], min_python='3.11')
    text = self.build_github_actions_tests()
    assert 'cibw_skip:' in text
    assert 'CIBW_SKIP' in text
    assert 'msvc-dev-cmd' in text


def test_github_release_resolves_version_tag_before_tagging(tmp_path):
    """The release action must target the generated version tag, not the branch."""
    from xcookie.builders.github_actions import build_github_release

    self = _make_applier(tmp_path, tags=['github', 'binpy'], min_python='3.11')
    job = build_github_release(self)
    meta_steps = [
        step
        for step in job['steps']
        if step.get('name') == 'Resolve Release Tag'
    ]
    tag_steps = [
        step
        for step in job['steps']
        if step.get('name') == 'Tag Release Commit'
    ]
    release_steps = [
        step for step in job['steps'] if step.get('name') == 'Create Release'
    ]
    assert len(meta_steps) == len(tag_steps) == len(release_steps) == 1

    meta = meta_steps[0]
    assert meta['id'] == 'release_meta'
    assert 'test -n "$VERSION"' in meta['run']
    assert 'TAG="v$VERSION"' in meta['run']
    assert 'echo "tag=$TAG" >> "$GITHUB_OUTPUT"' in meta['run']

    tag_run = tag_steps[0]['run']
    assert 'git ls-remote --refs origin "refs/tags/$TAG"' in tag_run
    assert 'test "$REMOTE_SHA" = "$GITHUB_SHA"' in tag_run
    assert 'git tag "$TAG" "$GITHUB_SHA"' in tag_run
    assert 'git push origin "refs/tags/$TAG"' in tag_run

    release = release_steps[0]
    assert release['uses'].startswith('softprops/action-gh-release@')
    assert (
        release['with']['tag_name'] == '${{ steps.release_meta.outputs.tag }}'
    )
    assert (
        release['with']['name']
        == 'Release ${{ steps.release_meta.outputs.tag }}'
    )
    assert release['with']['target_commitish'] == '${{ github.sha }}'
    assert '${{ github.ref }}' not in str(release['with'])


def test_github_auto_setup_py_preserves_legacy_test_extras(tmp_path):
    (tmp_path / '.git').mkdir()
    (tmp_path / 'setup.py').write_text('from setuptools import setup\n')
    (tmp_path / 'pyproject.toml').write_text(
        '[build-system]\nrequires = ["setuptools"]\n'
    )
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_setup_py='auto',
        use_pyproject_requirements=False,
    )
    text = self.build_github_actions_tests()
    assert self.config['use_setup_py'] is True
    assert "install-extras: tests" in text
    assert "install-extras: tests-strict,runtime-strict" in text
    assert 'requirements/locks/runtime.txt' not in text
    assert 'requirements/locks/tests.txt' not in text


def test_github_allow_failure_rules_normalize_experimental_steps(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        ci_allow_failure=[{'python-version': '3.15'}],
        ci_prerelease_python_policy='strict',
    )
    text = self.build_github_actions_tests()
    continue_expr = 'continue-on-error: ${{ matrix.experimental || false }}'
    assert text.count(continue_expr) == 3
    assert 'id: setup_python' in text
    assert 'id: install_wheel' in text
    assert 'id: test_wheel' in text
    assert 'Report experimental failure' in text
    assert 'Experimental CI failure' in text
    assert "python-version: '3.15'" in text
    assert 'experimental: true' in text

    stable_self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        ci_prerelease_python_policy='strict',
    )
    stable_text = stable_self.build_github_actions_tests()
    assert continue_expr not in stable_text
    assert 'Report experimental failure' not in stable_text


def test_legacy_typecheck_installs_configured_requirement_groups(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['gitlab', 'purepy'],
        use_pyproject_requirements=False,
    )
    requirements_dpath = tmp_path / 'requirements'
    requirements_dpath.mkdir(exist_ok=True)
    for name in ['runtime', 'types', 'optional', 'headless']:
        (requirements_dpath / f'{name}.txt').write_text(f'# {name}\n')
    self.config['typecheck_install_extras'] = [
        'types', 'optional', 'headless'
    ]

    plan = common_ci.make_ci_plan(self)
    commands = common_ci.make_typecheck_parts(self, plan=plan)
    assert (
        'pip install -r requirements/runtime.txt '
        '-r requirements/types.txt '
        '-r requirements/optional.txt '
        '-r requirements/headless.txt'
    ) in commands


def test_github_typecheck_extra_paths_are_rendered(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy', 'mypy'],
        typecheck_extra_paths=['tests/typecheck_consumer.py'],
    )
    self.config['linter'] = True
    text = self.build_github_actions_tests()
    expected_targets = './demo_pkg ./tests/typecheck_consumer.py'
    assert f'mypy {expected_targets}' in text
    assert f'ty check {expected_targets}' in text


@pytest.mark.parametrize('policy', ['allow-failure', 'strict', 'skip'])
def test_gitlab_python_315_stays_stable_across_prerelease_policies(
    tmp_path, policy
):
    from xcookie.util_yaml import Yaml

    self = _make_applier(
        tmp_path,
        tags=['gitlab', 'purepy'],
        min_python='3.10',
        ci_prerelease_python_policy=policy,
    )
    body = Yaml.loads(self.build_gitlab_ci())
    jobs_315 = {
        key: job
        for key, job in body.items()
        if key.startswith('test/') and '/cp315-' in key
    }
    assert jobs_315
    assert all('allow_failure' not in job for job in jobs_315.values())
    assert all(job['image'] == 'python:3.15' for job in jobs_315.values())


def _write_workspace_demo(tmp_path):
    (tmp_path / 'demo_pkg').mkdir(exist_ok=True)
    (tmp_path / 'demo_pkg' / '__init__.py').write_text(
        "__version__ = '1.2.3'\n"
    )
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
dynamic = ["version"]
dependencies = ["demo-theory==1.2.3"]

[project.optional-dependencies]
tests = []
helm = []

[tool.setuptools.dynamic]
version = {attr = "demo_pkg.__version__"}

[tool.setuptools.packages.find]
where = ["."]
include = ["demo_pkg*"]

[tool.xcookie]
workspace_members = ["packages/demo-theory"]
workspace_sync_versions = true
typecheck_install_extras = ["tests", "helm"]
'''.lstrip()
    )
    member = tmp_path / 'packages' / 'demo-theory'
    (member / 'src' / 'demo_theory').mkdir(parents=True)
    (member / 'tests').mkdir()
    (member / 'src' / 'demo_theory' / '__init__.py').write_text(
        "__version__ = '1.2.3'\n"
    )
    (member / 'tests' / 'test_smoke.py').write_text(
        'import demo_theory\n\ndef test_import():\n    assert demo_theory\n'
    )
    (member / 'pyproject.toml').write_text(
        '''
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "demo-theory"
dynamic = ["version"]
dependencies = []

[tool.setuptools.dynamic]
version = {attr = "demo_theory.__version__"}

[tool.setuptools.packages.find]
where = ["src"]
include = ["demo_theory*"]

[tool.xcookie]
mod_name = "demo_theory"
rel_mod_parent_dpath = "src"
typed = true
'''.lstrip()
    )


def _write_binary_workspace_demo(tmp_path):
    (tmp_path / 'demo_pkg').mkdir(exist_ok=True)
    (tmp_path / 'demo_pkg' / '__init__.py').write_text(
        "__version__ = '1.2.3'\n"
    )
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
dynamic = ["version"]

[tool.setuptools.dynamic]
version = {attr = "demo_pkg.__version__"}

[tool.setuptools.packages.find]
where = ["."]
include = ["demo_pkg*"]

[tool.xcookie]
workspace_members = ["packages/demo-accel"]
'''.lstrip()
    )
    member = tmp_path / 'packages' / 'demo-accel'
    member.mkdir(parents=True)
    (member / 'pyproject.toml').write_text(
        '''
[build-system]
requires = ["maturin>=1.8,<2"]
build-backend = "maturin"

[project]
name = "demo-accel"
version = "1.2.3"
requires-python = ">=3.10"
dependencies = ["demo-pkg==1.2.3"]

[tool.xcookie]
tags = ["binpy"]
mod_name = "_demo_accel"
typed = false

[tool.cibuildwheel]
build = "cp310-*"
skip = "pp*"
'''.lstrip()
    )


def test_github_workspace_ci_installs_and_tests_member(tmp_path):
    _write_workspace_demo(tmp_path)
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-theory']
    self.config['typecheck_install_extras'] = ['tests', 'helm']
    self.config['linter'] = True
    text = self.build_github_actions_tests()
    assert 'workspace_demo_theory:' in text
    assert 'Build demo-theory' in text
    assert 'Test demo-theory in isolation' in text
    assert (
        'python -m build --sdist --wheel '
        '--outdir workspace_wheelhouse/demo_theory '
        './packages/demo-theory'
    ) in text
    assert (
        'pip install --prefer-binary -e ./packages/demo-theory '
        '-e ".[tests,helm]"'
    ) in text
    assert (
        'python -m pip install --prefer-binary ./packages/demo-theory '
        'wheelhouse/demo_pkg*.tar.gz -v'
    ) in text
    assert (
        'python -m pip install --prefer-binary '
        './packages/demo-theory "${INSTALL_TARGET}"'
    ) in text
    assert '--find-links workspace_wheelhouse/demo_theory' not in text
    assert (
        'python -m pytest -c ./packages/demo-theory/pyproject.toml '
        'packages/demo-theory/tests'
    ) in text
    assert 'expected dependency-free wheel' in text


def test_github_binary_workspace_uses_cibuildwheel_matrix(tmp_path):
    _write_binary_workspace_demo(tmp_path)
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-accel']
    text = self.build_github_actions_tests()
    lint_prefix = text.split('workspace_demo_accel:', 1)[0]
    assert 'pip install --prefer-binary -e ./packages/demo-accel' not in lint_prefix
    assert 'workspace_demo_accel:' in text
    assert 'Build demo-accel on ${{ matrix.os }}' in text
    assert 'pypa/cibuildwheel' in text
    assert 'package-dir: ./packages/demo-accel' in text
    assert 'config-file: ./packages/demo-accel/pyproject.toml' in text
    assert 'output-dir: workspace_wheelhouse/demo_accel' in text
    assert 'workspace-demo-accel-${{ matrix.os }}-${{ matrix.arch }}' in text
    assert 'python -m pip install -e .' in text
    assert '--no-index --find-links workspace_wheelhouse/demo_accel' in text
    assert 'Set up Python 3.10' in text
    assert 'Validate demo-accel on Python 3.10' in text


def test_github_binary_workspace_release_merges_platform_artifacts(tmp_path):
    _write_binary_workspace_demo(tmp_path)
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-accel']
    self.config['deploy'] = True
    self.config['deploy_pypi'] = True
    self.config['ci_pypi_trusted_publishing'] = True
    text = self.build_github_actions_release()
    assert 'ubuntu-24.04-arm' in text
    assert 'macos-15' in text
    assert 'macos-15-intel' in text
    assert 'Build demo-accel sdist (Linux)' in text
    assert 'workspace-demo-accel-release-${{ matrix.os }}-${{ matrix.arch }}' in text
    assert 'pattern: workspace-demo-accel-release-*' in text
    assert 'merge-multiple: true' in text
    assert 'Publish demo-accel to PyPI' in text


def test_github_workspace_release_builds_and_publishes_member(tmp_path):
    _write_workspace_demo(tmp_path)
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-theory']
    self.config['deploy'] = True
    self.config['deploy_pypi'] = True
    self.config['ci_pypi_trusted_publishing'] = True
    text = self.build_github_actions_release()
    assert 'workspace_demo_theory:' in text
    assert 'workspace-demo-theory-release' in text
    assert 'Publish demo-theory to PyPI' in text
    assert 'packages-dir: workspace_release/demo_theory' in text
    assert 'deploy_workspace_artifacts' in text
    assert 'workspace_release/**/*' in text


def test_github_workspace_publish_requires_trusted_publishing(tmp_path):
    _write_workspace_demo(tmp_path)
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-theory']
    self.config['deploy'] = True
    self.config['deploy_pypi'] = True
    self.config['ci_pypi_trusted_publishing'] = False
    import pytest

    with pytest.raises(ValueError, match='trusted publishing'):
        self.build_github_actions_release()


@pytest.mark.parametrize('provider', ['github', 'gitlab'])
def test_typecheck_rendering_with_optional_deps_and_versions(tmp_path, provider):
    (tmp_path / 'pyproject.toml').write_text(
        '[project.optional-dependencies]\ntests = []\noptional = []\n'
    )
    self = _make_applier(
        tmp_path,
        tags=[provider, 'purepy', 'mypy'],
        use_pyproject_requirements=True,
        typecheck_extra_paths=['tests/typecheck/public_api.py'],
    )
    self.config['linter'] = True
    self.config['typecheck_python_versions'] = ['3.10', '3.14', '3.10']
    if provider == 'github':
        text = self.build_github_actions_tests()
    else:
        text = self.build_gitlab_ci()
    assert 'pip install --prefer-binary -e ".[tests,optional]"' in text
    targets = './demo_pkg ./tests/typecheck/public_api.py'
    for version in ['3.10', '3.14']:
        assert text.count(f'ty check --python-version {version} {targets}') == 1
        assert text.count(f'mypy --python-version {version} {targets}') == 1


@pytest.mark.parametrize('provider', ['github', 'gitlab'])
@pytest.mark.parametrize('tools', [['pyrefly'], ['ty', 'pyrefly'], []])
def test_configurable_typecheck_rendering(tmp_path, provider, tools):
    (tmp_path / 'pyproject.toml').write_text(
        '[project.optional-dependencies]\ntests = []\noptional = []\n'
    )
    self = _make_applier(
        tmp_path,
        tags=[provider, 'purepy', 'mypy'],
        use_pyproject_requirements=True,
        typecheck_extra_paths=['tests/typecheck/public api.py'],
    )
    self.config['linter'] = True
    self.config['typecheck_tools'] = tools
    self.config['typecheck_python_versions'] = ['3.10', '3.15']
    plan = common_ci.make_ci_plan(self)
    commands = common_ci.make_typecheck_parts(self, plan=plan)
    from xcookie.util_yaml import Yaml

    if provider == 'github':
        text = self.build_github_actions_tests()
        steps = Yaml.loads(text)['jobs']['lint_job']['steps']
        rendered_commands = [
            command
            for step in steps if step.get('name') == 'Typecheck'
            for command in step['run'].splitlines()
        ]
        assert rendered_commands == commands
    else:
        text = self.build_gitlab_ci()
        script = Yaml.loads(text)['lint']['script']
        if commands:
            assert script[-len(commands):] == commands
        else:
            assert script[-1] == './run_linter.sh'
    assert 'flake8' in text or './run_linter.sh' in text
    for tool in ['ty', 'mypy', 'pyrefly']:
        assert (f'python -m pip install {tool}' in text) == (tool in tools)
    target = "./demo_pkg './tests/typecheck/public api.py'"
    for version in ['3.10', '3.15']:
        for tool in ['ty', 'pyrefly']:
            command = f'{tool} check --python-version {version} {target}'
            assert (command in commands) == (tool in tools)
    if not tools:
        assert commands == []
        if provider == 'github':
            assert 'name: Typecheck' not in text
    else:
        assert 'pip install --prefer-binary -e ".[tests,optional]"' in commands


def test_typecheck_tools_legacy_disable_tag(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'purepy', 'notypes'])
    self.config['linter'] = True
    self.config['typecheck_tools'] = ['pyrefly']
    assert common_ci.make_typecheck_parts(self) == []
    assert 'name: Typecheck' not in self.build_github_actions_tests()
