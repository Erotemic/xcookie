from dataclasses import replace

import pytest

from xcookie.builders import ci_model, ci_plan
from xcookie.main import TemplateApplier, XCookieConfig


def _make_applier(
    tmp_path,
    *,
    tags=None,
    use_pyproject_requirements=False,
    min_python=None,
    use_setup_py=False,
    ci_allow_failure=None,
    ci_prerelease_python_policy=None,
):
    if tags is None:
        tags = ['github', 'purepy']
    kwargs = dict(
        repodir=tmp_path,
        repo_name='demo_pkg',
        mod_name='demo_pkg',
        tags=tags,
        interactive=False,
        test_variants=[
            'minimal-loose',
            'full-loose',
            'minimal-strict',
            'full-strict',
        ],
    )
    if min_python is not None:
        kwargs['min_python'] = min_python
    cfg = XCookieConfig(**kwargs)
    cfg['enable_gpg'] = False
    cfg['deploy'] = False
    cfg['use_pyproject_requirements'] = use_pyproject_requirements
    cfg['use_setup_py'] = use_setup_py
    if ci_allow_failure is not None:
        cfg['ci_allow_failure'] = ci_allow_failure
    if ci_prerelease_python_policy is not None:
        cfg['ci_prerelease_python_policy'] = ci_prerelease_python_policy
    self = TemplateApplier(cfg)
    self._presetup()
    return self


def test_format_pyproject_install_target_omits_empty_brackets():
    assert (
        ci_plan.format_pyproject_install_target([], editable=True) == '-e "."'
    )
    assert (
        ci_plan.format_pyproject_install_target(
            ['tests', 'optional'], editable=True
        )
        == '-e ".[tests,optional]"'
    )


def test_lock_requirements_path_names_extras_cases():
    assert (
        ci_plan.lock_requirements_path([]) == 'requirements/locks/runtime.txt'
    )
    assert (
        ci_plan.lock_requirements_path(['tests'])
        == 'requirements/locks/tests.txt'
    )
    assert (
        ci_plan.lock_requirements_path(['tests', 'optional'])
        == 'requirements/locks/tests-optional.txt'
    )


def test_ci_plan_filters_pyproject_extras(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        """
[project]
name = "demo-pkg"
version = "0.0.0"

[project.optional-dependencies]
tests = []
optional = []
headless = []
"""
    )
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy', 'cv2'],
        use_pyproject_requirements=True,
    )
    plan = ci_plan.make_ci_plan(self)
    assert plan.optional_dependency_keys == frozenset(
        {'tests', 'optional', 'headless'}
    )
    assert plan.typecheck_extras == ('tests', 'optional')
    assert plan.sdist_test_extras == ('tests', 'headless')
    variants = plan.active_variants_by_key()
    assert variants['minimal-loose'].extras == ('tests', 'headless')
    assert variants['full-strict'].extras == ('tests', 'optional', 'headless')
    assert variants['full-strict'].use_lockfile is True


def test_pyproject_only_dynamic_requirements_do_not_invent_strict_extras(
    tmp_path,
):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_setup_py=False,
        use_pyproject_requirements=False,
        min_python='3.10',
    )
    plan = ci_plan.make_ci_plan(self)
    variants = plan.active_variants_by_key()
    assert variants['minimal-strict'].extras == ('tests',)
    assert variants['full-strict'].extras == ('tests', 'optional')
    cases = ci_model.make_artifact_test_cases(
        self, plan=plan, provider='github'
    )
    locked_cases = [case for case in cases if case.use_lockfile]
    assert locked_cases
    assert {case.lock_requirements for case in locked_cases} == {
        'requirements/locks/tests.txt',
        'requirements/locks/tests-optional.txt',
    }
    assert all('strict' not in case.install_extras for case in cases)


def test_legacy_setup_py_mode_keeps_synthetic_strict_extras(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_setup_py=True,
        use_pyproject_requirements=False,
    )
    plan = ci_plan.make_ci_plan(self)
    variants = plan.active_variants_by_key()
    assert variants['minimal-strict'].extras == (
        'tests-strict',
        'runtime-strict',
    )
    assert variants['full-strict'].extras == (
        'tests-strict',
        'runtime-strict',
        'optional-strict',
    )


def test_artifact_test_cases_preserve_github_minimal_loose_platform_reduction(
    tmp_path,
):
    self = _make_applier(tmp_path, tags=['github', 'purepy'])
    plan = ci_plan.make_ci_plan(self)
    cases = ci_model.make_artifact_test_cases(
        self, plan=plan, provider='github'
    )
    minimal_loose_cpython = [
        case
        for case in cases
        if case.variant.key == 'minimal-loose'
        and not case.python_version.startswith('pypy-')
    ]
    full_loose = [case for case in cases if case.variant.key == 'full-loose']
    assert len(full_loose) >= len(minimal_loose_cpython)
    assert all(
        case.platform.github_os != 'ubuntu-latest'
        for case in minimal_loose_cpython
    )


@pytest.mark.parametrize('use_pyproject_requirements', [False, True])
def test_github_linux_arm_runner_kept_distinct_from_x86(
    tmp_path, use_pyproject_requirements
):
    # Both native runners have (logical_os='linux', arch='auto'), but they
    # produce different wheel artifacts. Legacy requirements must not raise
    # a duplicate-job assertion, and pyproject requirements must not silently
    # dedupe away ARM coverage.
    if use_pyproject_requirements:
        (tmp_path / 'pyproject.toml').write_text(
            '[project]\nname = "demo-pkg"\nversion = "0.0.0"\n'
            '[project.optional-dependencies]\ntests = []\noptional = []\n'
        )
    self = _make_applier(
        tmp_path,
        tags=['github', 'binpy', 'binpy-ubuntu-arm'],
        use_setup_py=not use_pyproject_requirements,
        use_pyproject_requirements=use_pyproject_requirements,
        min_python='3.10',
    )
    cases = ci_model.make_artifact_test_cases(self, provider='github')
    assert len({case.key for case in cases}) == len(cases)
    full_loose_315 = [
        case
        for case in cases
        if case.variant.key == 'full-loose'
        and case.python_version == '3.15'
    ]
    assert {
        case.platform.github_os for case in full_loose_315
    } >= {'ubuntu-latest', 'ubuntu-24.04-arm'}
    assert len({case.key for case in full_loose_315}) == len(full_loose_315)


def test_github_pypy_cases_use_minimal_loose_extras(tmp_path):
    self = _make_applier(
        tmp_path, tags=['github', 'purepy'], min_python='3.10'
    )
    # Make this regression independent of whichever PyPy release ``auto``
    # resolves to when the xcookie constants are next updated.
    self.config['ci_pypy_versions'] = ['3.11']
    plan = ci_plan.make_ci_plan(self)
    cases = ci_model.make_artifact_test_cases(
        self, plan=plan, provider='github'
    )

    pypy_cases = [
        case for case in cases if case.python_version == 'pypy-3.11'
    ]
    assert pypy_cases
    assert {case.variant.key for case in pypy_cases} == {'minimal-loose'}
    assert {case.install_extras for case in pypy_cases} == {'tests'}
    assert {case.platform.github_os for case in pypy_cases} == {
        'ubuntu-latest',
        'macOS-latest',
        'windows-latest',
    }

    full_loose_pypy = [
        case
        for case in cases
        if case.variant.key == 'full-loose'
        and case.python_version.startswith('pypy-')
    ]
    assert not full_loose_pypy


def test_ci_platform_mapping_adds_gitlab_linux_platform(tmp_path):
    self = _make_applier(tmp_path, tags=['gitlab', 'purepy'])
    platforms = ci_model.make_ci_platforms(self, provider='gitlab')
    assert len(platforms) == 1
    assert platforms[0].logical_os == 'linux'
    assert platforms[0].gitlab_arch == 'x86_64'


def test_binpy_workflow_plan_uses_shared_topology(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'binpy'], min_python='3.9')
    plan = ci_plan.make_ci_plan(self)
    workflow_plan = ci_model.make_test_workflow_plan(
        self, plan=plan, provider='github'
    )
    assert workflow_plan.package_kind == 'binpy'
    assert workflow_plan.sdist_job_key == 'build_and_test_sdist'
    assert workflow_plan.wheel_build_job_key == 'build_binpy_wheels'
    assert workflow_plan.artifact_test_job_key == 'test_binpy_wheels'
    assert workflow_plan.artifact_test_cases


def test_gitlab_binpy_workflow_plan_has_template_job_keys(tmp_path):
    self = _make_applier(tmp_path, tags=['gitlab', 'binpy'], min_python='3.9')
    plan = ci_plan.make_ci_plan(self)
    workflow_plan = ci_model.make_test_workflow_plan(
        self, plan=plan, provider='gitlab'
    )
    assert workflow_plan.package_kind == 'binpy'
    assert workflow_plan.sdist_job_key is None
    assert workflow_plan.wheel_build_job_key == 'build/{swenv_key}'
    assert (
        workflow_plan.artifact_test_job_key == 'test/{variant_key}/{swenv_key}'
    )
    assert workflow_plan.artifact_test_cases


def test_gitlab_purepy_workflow_plan_builds_one_reusable_wheel(tmp_path):
    self = _make_applier(tmp_path, tags=['gitlab', 'purepy'])
    plan = ci_plan.make_ci_plan(self)
    workflow_plan = ci_model.make_test_workflow_plan(
        self, plan=plan, provider='gitlab'
    )
    assert workflow_plan.package_kind == 'purepy'
    assert workflow_plan.sdist_job_key == 'build/sdist'
    assert workflow_plan.wheel_build_job_key == 'build/wheel'
    assert (
        workflow_plan.artifact_test_job_key == 'test/{variant_key}/{swenv_key}'
    )
    assert workflow_plan.artifact_test_cases


def test_auto_setup_py_mode_preserves_existing_legacy_ci_contract(tmp_path):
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
    assert self.config['use_setup_py'] is True
    plan = ci_plan.make_ci_plan(self)
    variants = plan.active_variants_by_key()
    assert variants['minimal-loose'].extras == ('tests',)
    assert variants['minimal-strict'].extras == (
        'tests-strict',
        'runtime-strict',
    )
    cases = ci_model.make_artifact_test_cases(
        self, plan=plan, provider='github'
    )
    assert all(case.use_lockfile is False for case in cases)
    assert all(case.lock_requirements is None for case in cases)


def test_github_allow_failure_rules_mark_matching_cases_experimental(tmp_path):
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        ci_allow_failure=[{'python-version': '3.15'}],
        ci_prerelease_python_policy='strict',
    )
    cases = ci_model.make_artifact_test_cases(self, provider='github')
    prerelease_cases = [
        case for case in cases if case.python_version == '3.15'
    ]
    stable_cases = [case for case in cases if case.python_version != '3.15']
    assert prerelease_cases
    assert stable_cases
    assert all(case.allow_failure for case in prerelease_cases)
    assert all(not case.allow_failure for case in stable_cases)
    assert all(
        case.github_matrix_item()['experimental'] is True
        for case in prerelease_cases
    )


def test_python_315_stable_cases_are_blocking_by_default(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'purepy'])
    cases = ci_model.make_artifact_test_cases(self, provider='github')
    cases_315 = [case for case in cases if case.python_version == '3.15']
    assert cases_315
    assert all(not case.allow_failure for case in cases_315)
    assert all(
        case.github_matrix_item()['allow-prereleases'] == 'false'
        for case in cases_315
    )


def test_prerelease_policy_applies_to_explicit_future_preview(tmp_path):
    self = _make_applier(tmp_path, tags=['github', 'purepy'])
    stable = ci_model.make_artifact_test_cases(self, provider='github')[0]
    preview = replace(stable, python_version='3.16.0rc1')
    for policy, expected in [
        ('allow-failure', [False, True]),
        ('strict', [False, False]),
        ('skip', [False]),
    ]:
        self.config['ci_prerelease_python_policy'] = policy
        selected = ci_model._apply_prerelease_python_policy(
            self, [stable, preview]
        )
        assert [case.allow_failure for case in selected] == expected


def test_typecheck_install_extras_are_configurable(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
version = "0.0.0"

[project.optional-dependencies]
tests = []
helm = []
'''.lstrip()
    )
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['typecheck_install_extras'] = ['tests', 'helm', 'missing']
    plan = ci_plan.make_ci_plan(self)
    assert plan.typecheck_extras == ('tests', 'helm')


def test_typecheck_install_extras_use_requirement_groups_in_legacy_mode(tmp_path):
    requirements_dpath = tmp_path / 'requirements'
    requirements_dpath.mkdir()
    for name in ['runtime', 'types', 'optional']:
        (requirements_dpath / f'{name}.txt').write_text(f'# {name}\n')

    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=False,
    )
    self.config['typecheck_install_extras'] = [
        'types', 'optional', 'missing'
    ]
    plan = ci_plan.make_ci_plan(self)
    assert plan.typecheck_extras == ('types', 'optional')


def test_ci_plan_loads_python_workspace_members(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
version = "1.2.3"

[project.optional-dependencies]
tests = []

[tool.xcookie]
workspace_members = ["packages/demo-theory"]
'''.lstrip()
    )
    member = tmp_path / 'packages' / 'demo-theory'
    (member / 'src' / 'demo_theory').mkdir(parents=True)
    (member / 'src' / 'demo_theory' / '__init__.py').write_text(
        "__version__ = '1.2.3'\n"
    )
    (member / 'pyproject.toml').write_text(
        '''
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
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-theory']
    plan = ci_plan.make_ci_plan(self)
    assert len(plan.workspace_members) == 1
    item = plan.workspace_members[0]
    assert item.pkg_name == 'demo-theory'
    assert item.mod_name == 'demo_theory'
    assert item.rel_mod_dpath == 'packages/demo-theory/src/demo_theory'
    assert item.version == '1.2.3'
    assert item.dependency_free is True
    assert item.package_kind == 'purepy'
    assert item.required_by_root is False


def test_ci_plan_loads_binary_workspace_member(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
version = "1.2.3"

[tool.xcookie]
workspace_members = ["packages/demo-accel"]
'''.lstrip()
    )
    member = tmp_path / 'packages' / 'demo-accel'
    member.mkdir(parents=True)
    (member / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-accel"
version = "1.2.3"
dependencies = ["demo-pkg==1.2.3"]

[tool.xcookie]
tags = ["binpy"]
mod_name = "_demo_accel"
typed = false

[tool.cibuildwheel]
skip = ["pp*", "*-musllinux_*"]
'''.lstrip()
    )
    self = _make_applier(tmp_path, tags=['github', 'purepy'])
    self.config['workspace_members'] = ['packages/demo-accel']
    plan = ci_plan.make_ci_plan(self)
    item = plan.workspace_members[0]
    assert item.package_kind == 'binpy'
    assert item.pkg_name == 'demo-accel'
    assert item.mod_name == '_demo_accel'
    assert item.cibuildwheel_skip == 'pp* *-musllinux_*'
    assert item.required_by_root is False


def test_workspace_members_require_github_provider(tmp_path):
    member = tmp_path / 'packages' / 'demo-theory'
    member.mkdir(parents=True)
    (member / 'pyproject.toml').write_text(
        '[project]\nname = "demo-theory"\nversion = "1.0.0"\n'
    )
    self = _make_applier(
        tmp_path,
        tags=['gitlab', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['workspace_members'] = ['packages/demo-theory']
    import pytest

    with pytest.raises(ValueError, match='github'):
        ci_plan.make_ci_plan(self)


def test_workspace_sync_rejects_version_drift(tmp_path):
    (tmp_path / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-pkg"
version = "1.2.3"
dependencies = ["demo-theory==1.2.3"]

[tool.xcookie]
workspace_members = ["packages/demo-theory"]
workspace_sync_versions = true
'''.lstrip()
    )
    member = tmp_path / 'packages' / 'demo-theory'
    member.mkdir(parents=True)
    (member / 'pyproject.toml').write_text(
        '[project]\nname = "demo-theory"\nversion = "1.2.4"\n'
    )
    self = _make_applier(
        tmp_path,
        tags=['github', 'purepy'],
        use_pyproject_requirements=True,
    )
    self.config['version'] = '1.2.3'
    self.config['workspace_members'] = ['packages/demo-theory']
    self.config['workspace_sync_versions'] = True
    import pytest

    with pytest.raises(ValueError, match='does not match root version'):
        ci_plan.make_ci_plan(self)


@pytest.mark.parametrize('use_pyproject_requirements', [True, False])
def test_default_typecheck_extras_are_independent_of_test_variants(
    tmp_path, use_pyproject_requirements
):
    if use_pyproject_requirements:
        (tmp_path / 'pyproject.toml').write_text(
            '[project.optional-dependencies]\ntests = []\noptional = []\n'
        )
    else:
        reqdir = tmp_path / 'requirements'
        reqdir.mkdir()
        for name in ['runtime', 'tests', 'optional']:
            (reqdir / f'{name}.txt').write_text('')
    self = _make_applier(
        tmp_path, use_pyproject_requirements=use_pyproject_requirements
    )
    plan = ci_plan.make_ci_plan(self)
    assert plan.typecheck_extras == ('tests', 'optional')
    assert plan.variants_by_key()['minimal-loose'].extras == ('tests',)
    assert plan.variants_by_key()['full-loose'].extras == ('tests', 'optional')
    self.config['typecheck_install_extras'] = ['tests']
    assert ci_plan.make_ci_plan(self).typecheck_extras == ('tests',)
    self.config['typecheck_install_extras'] = []
    assert ci_plan.make_ci_plan(self).typecheck_extras == ()


def test_typecheck_python_versions_rejects_invalid_version(tmp_path):
    self = _make_applier(tmp_path)
    self.config['typecheck_python_versions'] = ['3.10; echo bad']
    with pytest.raises(ValueError, match='typecheck_python_versions'):
        ci_plan.make_ci_plan(self)


@pytest.mark.parametrize(
    'value, tags, expected',
    [
        ('auto', ['github', 'purepy'], ('ty',)),
        ('auto', ['github', 'purepy', 'mypy'], ('mypy', 'ty')),
        (['auto'], ['github', 'purepy'], ('ty',)),
        ('pyrefly', ['github', 'purepy', 'mypy'], ('pyrefly',)),
        (
            ['pyrefly', 'ty', 'pyrefly'],
            ['github', 'purepy'],
            ('pyrefly', 'ty'),
        ),
        ([], ['github', 'purepy', 'mypy'], ()),
        (['pyrefly'], ['github', 'purepy', 'notypes'], ()),
    ],
)
def test_typecheck_tools_selection(tmp_path, value, tags, expected):
    self = _make_applier(tmp_path, tags=tags)
    self.config['typecheck_tools'] = value
    assert ci_plan.make_ci_plan(self).typecheck_tools == expected


@pytest.mark.parametrize(
    'value', [['pyrfly'], ['ty; echo bad'], ['auto', 'ty'], [1], False]
)
def test_invalid_typecheck_tools(tmp_path, value):
    self = _make_applier(tmp_path)
    self.config['typecheck_tools'] = value
    with pytest.raises(ValueError, match='typecheck_tools'):
        ci_plan.make_ci_plan(self)
