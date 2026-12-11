"""
Provider-neutral CI planning helpers.

The GitHub Actions and GitLab CI renderers should share decisions about which
extras, variants, and install targets are valid.  This module keeps that policy
in one place while the provider-specific modules remain responsible for YAML
shape and provider syntax.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Iterable, Literal, Mapping

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from packaging.utils import canonicalize_name

from xcookie._toml import loads as toml_loads
from xcookie.requirements_layout import (
    DEFAULT_LOCKS_RELPATH,
    DEFAULT_REQUIREMENTS_RELPATH,
)

VariantKey = Literal[
    'minimal-loose',
    'full-loose',
    'minimal-strict',
    'full-strict',
]
DEFAULT_TYPECHECK_INSTALL_EXTRAS = ('tests', 'optional')

# Package names are also the CLI executable names. Store the checker-specific
# command prefix here so validation and rendering share one supported set.
TYPECHECK_COMMANDS = {
    'mypy': 'mypy',
    'ty': 'ty check',
    'pyrefly': 'pyrefly check',
}

DependencyMode = Literal['loose', 'strict']
TestScope = Literal['minimal', 'full']

VARIANT_KEYS: tuple[VariantKey, ...] = (
    'minimal-loose',
    'full-loose',
    'minimal-strict',
    'full-strict',
)


@dataclass(frozen=True)
class TestVariant:
    """A provider-neutral test dependency variant."""

    key: VariantKey
    scope: TestScope
    dependency_mode: DependencyMode
    extras: tuple[str, ...]

    @property
    def is_strict(self) -> bool:
        return self.dependency_mode == 'strict'

    @property
    def is_loose(self) -> bool:
        return self.dependency_mode == 'loose'

    @property
    def install_extras(self) -> str:
        """Comma-separated extras string used by generated CI matrices."""
        return ','.join(self.extras)

    @property
    def use_lockfile(self) -> bool:
        """Whether this variant should install using the checked-in uv.lock.

        In pyproject-only mode, strict jobs export constraints directly from
        ``uv.lock`` at installation time. Loose jobs resolve normally.
        """
        return self.is_strict


@dataclass(frozen=True)
class CISourceCheck:
    """A project-owned source-level validation job rendered by xcookie."""

    key: str
    name: str
    shell: str
    python_version: str | None
    runner: str
    gitlab_image: str | None
    setup_commands: tuple[str, ...]
    commands: tuple[str, ...]
    env: Mapping[str, str]
    allow_failure: bool
    artifact_paths: tuple[str, ...] = ()

    @property
    def job_key(self) -> str:
        return f'check_{self.key.replace("-", "_")}'


@dataclass(frozen=True)
class CIArtifact:
    """A project-owned artifact that xcookie should build and carry through CI."""

    key: str
    name: str
    runner: str
    shell: str
    python_version: str | None
    setup_commands: tuple[str, ...]
    build_commands: tuple[str, ...]
    post_build_commands: tuple[str, ...]
    artifact_paths: tuple[str, ...]
    release_paths: tuple[str, ...]
    test: bool
    release: bool
    publish_wheels: bool = False

    @property
    def job_key(self) -> str:
        return f'build_{self.key.replace("-", "_")}'

    @property
    def artifact_name(self) -> str:
        return self.key.replace('_', '-')

    @property
    def release_artifact_name(self) -> str:
        return self.artifact_name + '-release'


@dataclass(frozen=True)
class WorkspaceMember:
    """One additional Python distribution maintained in the repository."""

    key: str
    path: str
    pkg_name: str
    mod_name: str
    rel_mod_parent_dpath: str
    version: str | None
    dependencies: tuple[str, ...]
    optional_dependency_keys: frozenset[str]
    typecheck_extra_paths: tuple[str, ...]
    typed: bool
    publish: bool
    package_kind: Literal['purepy', 'binpy']
    cibuildwheel_skip: str
    required_by_root: bool
    python_versions: tuple[str, ...]

    @property
    def rel_mod_dpath(self) -> str:
        parent = self.rel_mod_parent_dpath.strip('./')
        if parent:
            return f'{self.path}/{parent}/{self.mod_name}'
        return f'{self.path}/{self.mod_name}'

    @property
    def test_dpath(self) -> str:
        return f'{self.path}/tests'

    @property
    def artifact_name(self) -> str:
        return f'workspace-{self.key.replace("_", "-")}'

    @property
    def release_artifact_name(self) -> str:
        return f'{self.artifact_name}-release'

    def artifact_pattern(self, *, release: bool = False) -> str:
        """Artifact selector used when one member emits one or many archives."""
        base = self.release_artifact_name if release else self.artifact_name
        if self.package_kind == 'binpy':
            return base + '-*'
        return base

    @property
    def dist_prefix(self) -> str:
        return re.sub(r'[-.]+', '_', self.pkg_name)

    @property
    def dependency_free(self) -> bool:
        return not self.dependencies

    @property
    def test_extras(self) -> tuple[str, ...]:
        if 'tests' in self.optional_dependency_keys:
            return ('tests',)
        return tuple()


def _coerce_string_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return tuple()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


def _infer_member_module_metadata(
    data: Mapping[str, Any], pkg_name: str
) -> tuple[str, str]:
    tool = data.get('tool', {}) or {}
    xcookie = tool.get('xcookie', {}) or {}
    mod_name = xcookie.get('mod_name')
    rel_parent = xcookie.get('rel_mod_parent_dpath')

    setuptools = tool.get('setuptools', {}) or {}
    packages = setuptools.get('packages', {}) or {}
    find_config = packages.get('find', {}) if isinstance(packages, Mapping) else {}
    if rel_parent is None and isinstance(find_config, Mapping):
        where = find_config.get('where', []) or []
        if isinstance(where, str):
            where = [where]
        if where:
            rel_parent = str(where[0])

    if mod_name is None and isinstance(find_config, Mapping):
        include = find_config.get('include', []) or []
        if isinstance(include, str):
            include = [include]
        if len(include) == 1:
            candidate = str(include[0]).rstrip('*').rstrip('.')
            if candidate and '/' not in candidate and '\\' not in candidate:
                mod_name = candidate

    if mod_name is None:
        mod_name = pkg_name.replace('-', '_').replace('.', '_')
    if rel_parent is None:
        rel_parent = '.'
    return str(mod_name), str(rel_parent)


def load_workspace_members(config: Mapping[str, Any]) -> tuple[WorkspaceMember, ...]:
    """Load additional distributions declared by ``workspace_members``."""
    raw_members = config.get('workspace_members') or []
    if isinstance(raw_members, str):
        raw_members = [raw_members]
    if not raw_members:
        return tuple()

    tags = config.get('tags', []) or []
    if isinstance(tags, str):
        tags = [tags]
    if 'github' not in tags:
        raise ValueError(
            'workspace_members currently requires the github xcookie tag'
        )

    repodir = Path(config['repodir']).resolve()
    root_pyproject = repodir / 'pyproject.toml'
    root_dependency_names: set[str] = set()
    if root_pyproject.exists():
        root_data = toml_loads(root_pyproject.read_text())
        root_dependencies = (
            root_data.get('project', {}).get('dependencies', []) or []
        )
        for item in root_dependencies:
            if not isinstance(item, str):
                continue
            try:
                req = Requirement(item)
            except Exception:
                continue
            root_dependency_names.add(canonicalize_name(req.name))
    members: list[WorkspaceMember] = []
    seen_keys: set[str] = set()
    seen_packages: set[str] = set()
    for raw_path in raw_members:
        relpath = Path(str(raw_path))
        if relpath.is_absolute():
            raise ValueError(
                f'workspace member paths must be repository-relative: {raw_path!r}'
            )
        member_dpath = (repodir / relpath).resolve()
        try:
            normalized_relpath = member_dpath.relative_to(repodir).as_posix()
        except ValueError as ex:
            raise ValueError(
                f'workspace member escapes repository root: {raw_path!r}'
            ) from ex

        pyproject_fpath = member_dpath / 'pyproject.toml'
        if not pyproject_fpath.exists():
            raise ValueError(
                f'workspace member {normalized_relpath!r} has no pyproject.toml'
            )
        data = toml_loads(pyproject_fpath.read_text())
        project = data.get('project', {}) or {}
        pkg_name = project.get('name')
        if not isinstance(pkg_name, str) or not pkg_name:
            raise ValueError(
                f'workspace member {normalized_relpath!r} requires [project].name'
            )
        normalized_pkg = re.sub(r'[-_.]+', '-', pkg_name).lower()
        key = re.sub(r'[^a-zA-Z0-9_]+', '_', normalized_pkg.replace('-', '_'))
        if key in seen_keys or normalized_pkg in seen_packages:
            raise ValueError(f'duplicate workspace package {pkg_name!r}')
        seen_keys.add(key)
        seen_packages.add(normalized_pkg)

        mod_name, rel_parent = _infer_member_module_metadata(data, pkg_name)
        dependencies = _coerce_string_list(project.get('dependencies'))
        optional = project.get('optional-dependencies', {}) or {}
        if not isinstance(optional, Mapping):
            optional = {}

        tool = data.get('tool', {}) or {}
        xcookie = tool.get('xcookie', {}) or {}
        typecheck_extra_paths = _coerce_string_list(
            xcookie.get('typecheck_extra_paths')
        )
        typed_value = xcookie.get('typed', True)
        typed = typed_value not in {False, None, 'false', 'none', 'off'}
        publish = bool(xcookie.get('deploy_pypi', True))
        member_tags = _coerce_string_list(xcookie.get('tags'))
        has_binpy = 'binpy' in member_tags
        has_purepy = 'purepy' in member_tags
        if has_binpy and has_purepy:
            raise ValueError(
                f'workspace member {pkg_name!r} cannot declare both '
                'purepy and binpy tags'
            )
        package_kind: Literal['purepy', 'binpy'] = (
            'binpy' if has_binpy else 'purepy'
        )
        root_python_versions = config.get('supported_python_versions') or []
        if isinstance(root_python_versions, str):
            root_python_versions = [] if root_python_versions == 'auto' else [root_python_versions]
        member_requires_python = project.get('requires-python')
        if member_requires_python and root_python_versions:
            spec = SpecifierSet(str(member_requires_python))
            python_versions = tuple(
                str(item)
                for item in root_python_versions
                if spec.contains(Version(str(item)), prereleases=True)
            )
        else:
            python_versions = tuple(str(item) for item in root_python_versions)
        if package_kind == 'binpy' and not python_versions:
            raise ValueError(
                f'workspace binary member {pkg_name!r} has no supported '
                'CPython versions in common with the root project'
            )

        cibuildwheel = tool.get('cibuildwheel', {}) or {}
        cibuildwheel_skip = ''
        if isinstance(cibuildwheel, Mapping):
            skip_value = cibuildwheel.get('skip', '') or ''
            if isinstance(skip_value, (list, tuple)):
                cibuildwheel_skip = ' '.join(str(item) for item in skip_value)
            else:
                cibuildwheel_skip = str(skip_value)

        from xcookie.versioning import find_version_source

        version_source = find_version_source(
            str(member_dpath), data=data, required=False
        )
        version = None if version_source is None else version_source.version
        members.append(
            WorkspaceMember(
                key=key,
                path=normalized_relpath,
                pkg_name=pkg_name,
                mod_name=mod_name,
                rel_mod_parent_dpath=rel_parent,
                version=version,
                dependencies=dependencies,
                optional_dependency_keys=frozenset(str(k) for k in optional),
                typecheck_extra_paths=typecheck_extra_paths,
                typed=typed,
                publish=publish,
                package_kind=package_kind,
                cibuildwheel_skip=cibuildwheel_skip,
                required_by_root=(normalized_pkg in root_dependency_names),
                python_versions=python_versions,
            )
        )
    return tuple(members)



def validate_workspace_sync(
    self: Any, members: tuple[WorkspaceMember, ...]
) -> None:
    """Reject a workspace whose synchronized package versions have drifted."""
    if not members or not self.config.get('workspace_sync_versions', False):
        return

    root_version = str(self.config.get('version') or '')
    if not root_version:
        raise ValueError(
            'workspace_sync_versions requires a resolved root package version'
        )

    pyproject = self.config._load_pyproject_config() or {}
    root_project = pyproject.get('project', {}) or {}
    root_pkg_name = root_project.get('name')
    if not isinstance(root_pkg_name, str) or not root_pkg_name:
        raise ValueError(
            'workspace_sync_versions requires the root [project].name'
        )

    def exact_pin_count(project: Mapping[str, Any], pkg_name: str) -> int:
        dependencies = project.get('dependencies', []) or []
        target_name = canonicalize_name(pkg_name)
        count = 0
        for item in dependencies:
            if not isinstance(item, str):
                continue
            try:
                req = Requirement(item)
            except Exception:
                continue
            if (
                canonicalize_name(req.name) == target_name
                and str(req.specifier) == f'=={root_version}'
                and req.marker is None
            ):
                count += 1
        return count

    for member in members:
        if member.version != root_version:
            raise ValueError(
                f'workspace member {member.pkg_name!r} version '
                f'{member.version!r} does not match root version '
                f'{root_version!r}'
            )
        member_pyproject = (
            Path(self.config['repodir']).resolve()
            / member.path
            / 'pyproject.toml'
        )
        member_data = toml_loads(member_pyproject.read_text())
        member_project = member_data.get('project', {}) or {}
        root_to_member = exact_pin_count(root_project, member.pkg_name)
        member_to_root = exact_pin_count(member_project, root_pkg_name)
        if root_to_member + member_to_root != 1:
            raise ValueError(
                'workspace_sync_versions requires exactly one direct exact '
                'dependency pin linking the root and workspace member; '
                f'root->{member.pkg_name}={root_to_member}, '
                f'{member.pkg_name}->{root_pkg_name}={member_to_root}'
            )


@dataclass(frozen=True)
class CIPlan:
    """Provider-neutral CI decisions shared by GitHub and GitLab renderers."""

    optional_dependency_keys: frozenset[str]
    test_variants: tuple[TestVariant, ...]
    active_test_variants: tuple[TestVariant, ...]
    typecheck_extras: tuple[str, ...]
    sdist_test_extras: tuple[str, ...]
    ci_artifacts: tuple[CIArtifact, ...]
    ci_source_checks: tuple[CISourceCheck, ...]
    workspace_members: tuple[WorkspaceMember, ...]
    typecheck_python_versions: tuple[str, ...] = ()
    typecheck_tools: tuple[str, ...] = ('ty',)

    def variants_by_key(self) -> dict[VariantKey, TestVariant]:
        return {variant.key: variant for variant in self.test_variants}

    def active_variants_by_key(self) -> dict[VariantKey, TestVariant]:
        return {variant.key: variant for variant in self.active_test_variants}

    def active_install_extras(self) -> dict[VariantKey, str]:
        return {
            variant.key: variant.install_extras
            for variant in self.active_test_variants
        }

    def iter_active_variants(
        self, keys: Iterable[VariantKey] | None = None
    ) -> Iterable[TestVariant]:
        if keys is None:
            yield from self.active_test_variants
        else:
            lookup = self.active_variants_by_key()
            for key in keys:
                variant = lookup.get(key)
                if variant is not None:
                    yield variant


def uses_pyproject_dependency_mode(self: Any) -> bool:
    """Return True when CI should avoid legacy setup.py synthesized extras.

    Legacy setup.py mode exposes generated extras such as ``tests-strict`` and
    ``runtime-strict``.  Pyproject-only repositories do not, even when their
    dependencies are still dynamically read from ``requirements/*.txt``.
    In those repositories, strictness is modeled by the installer / lock
    resolution policy instead of by synthetic extra names.
    """
    return bool(
        self.config.get('use_pyproject_requirements')
        or not self.config.get('use_setup_py', True)
    )


def uses_lockfile_ci(self: Any) -> bool:
    """Return True when CI should export constraints from checked-in uv.lock."""
    return bool(
        uses_pyproject_dependency_mode(self) and self.config.get('use_uv')
    )


LOCK_REQUIREMENTS_DPATH = DEFAULT_LOCKS_RELPATH.as_posix()


def lock_requirements_name(extras: Iterable[str]) -> str:
    """Return the checked-in lock requirements stem for an extras set."""
    normalized = _unique(extra.strip() for extra in extras)
    if not normalized:
        return 'runtime'
    return '-'.join(normalized)


def lock_requirements_path(extras: Iterable[str]) -> str:
    """Return the checked-in lock requirements path for an extras set."""
    return f'{LOCK_REQUIREMENTS_DPATH}/{lock_requirements_name(extras)}.txt'


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    """Return unique non-empty strings while preserving order."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if not item:
            continue
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return tuple(result)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def resolve_typecheck_tools(
    value: Any, tags: Iterable[str]
) -> tuple[str, ...]:
    """Resolve explicit checker selection, preserving legacy tag behavior."""
    if isinstance(value, str):
        tools = [value]
    elif isinstance(value, (list, tuple)):
        tools = list(value)
    else:
        raise ValueError(
            'typecheck_tools must be auto or a list of checker names'
        )
    if tools == ['auto']:
        tools = ['mypy', 'ty'] if 'mypy' in tags else ['ty']
    for tool in tools:
        if not isinstance(tool, str) or tool not in TYPECHECK_COMMANDS:
            raise ValueError(
                f'Unknown typecheck_tools entry {tool!r}; '
                f'choose from {", ".join(TYPECHECK_COMMANDS)}'
            )
    if 'notypes' in tags:
        return ()
    return _unique(tools)


def _load_ci_extras(config: Mapping[str, Any]) -> dict[str, list[str]]:
    """Load user-configured CI extras into a normalized dictionary."""
    ci_extras = config.get('ci_extras')
    if not ci_extras:
        return {}
    if isinstance(ci_extras, str):
        from xcookie.util_yaml import Yaml

        ci_extras = Yaml.loads(ci_extras)
    if not isinstance(ci_extras, Mapping):
        raise TypeError(f'ci_extras must be a mapping, got {type(ci_extras)!r}')
    return {str(key): _as_list(value) for key, value in ci_extras.items()}


def _as_commands(value: Any) -> tuple[str, ...]:
    if value is None:
        return tuple()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


def _validate_ci_key(key: str, *, field_name: str) -> None:
    if not key:
        raise ValueError(f'{field_name} keys must be non-empty')
    if not (key[0].isalpha() or key[0] == '_'):
        raise ValueError(
            f'{field_name} key must start with a letter or underscore: {key!r}'
        )
    invalid = [c for c in key if not (c.isalnum() or c in {'_', '-'})]
    if invalid:
        raise ValueError(
            f'{field_name} key contains unsupported characters: {key!r}'
        )


def _validate_artifact_key(key: str) -> None:
    _validate_ci_key(key, field_name='ci_artifacts')


def load_ci_source_checks(
    config: Mapping[str, Any],
) -> tuple[CISourceCheck, ...]:
    """Normalize independent source-check declarations."""
    raw = config.get('ci_source_checks')
    if not raw:
        return tuple()
    if isinstance(raw, str):
        from xcookie.util_yaml import Yaml

        raw = Yaml.loads(raw)
    if not isinstance(raw, Mapping):
        raise TypeError(
            f'ci_source_checks must be a mapping, got {type(raw)!r}'
        )

    checks = []
    for key_, item in raw.items():
        key = str(key_)
        _validate_ci_key(key, field_name='ci_source_checks')
        if not isinstance(item, Mapping):
            raise TypeError(
                f'ci_source_checks[{key!r}] must be a mapping, '
                f'got {type(item)!r}'
            )
        commands = _as_commands(item.get('commands', item.get('command')))
        if not commands:
            raise ValueError(
                f'ci_source_checks[{key!r}] requires command/commands'
            )
        env_raw = item.get('env', {}) or {}
        if not isinstance(env_raw, Mapping):
            raise TypeError(
                f'ci_source_checks[{key!r}].env must be a mapping, '
                f'got {type(env_raw)!r}'
            )
        python_version = item.get('python_version', 'main')
        if python_version is not None:
            python_version = str(python_version)
        gitlab_image = item.get('gitlab_image')
        if gitlab_image is not None:
            gitlab_image = str(gitlab_image)
        checks.append(
            CISourceCheck(
                key=key,
                name=str(
                    item.get(
                        'name',
                        key.replace('_', ' ').replace('-', ' ').title(),
                    )
                ),
                shell=str(item.get('shell', 'bash')),
                python_version=python_version,
                runner=str(item.get('runner', 'ubuntu-latest')),
                gitlab_image=gitlab_image,
                setup_commands=_as_commands(item.get('setup_commands')),
                commands=commands,
                env={str(k): str(v) for k, v in env_raw.items()},
                allow_failure=bool(item.get('allow_failure', False)),
                artifact_paths=_as_commands(item.get('artifact_paths')),
            )
        )
    return tuple(checks)


def load_ci_artifacts(config: Mapping[str, Any]) -> tuple[CIArtifact, ...]:
    """Normalize project-owned artifact build declarations.

    The artifact build itself remains in the target repository. xcookie only
    renders the checkout/setup/build/upload plumbing and, for release artifacts,
    carries the produced files through signing and GitHub release creation.
    Explicit publish_wheels additionally routes qualified wheels of the root
    purepy distribution through its ordinary Python publication pipeline.
    """
    raw = config.get('ci_artifacts')
    if not raw:
        return tuple()
    if isinstance(raw, str):
        from xcookie.util_yaml import Yaml

        raw = Yaml.loads(raw)
    if not isinstance(raw, Mapping):
        raise TypeError(f'ci_artifacts must be a mapping, got {type(raw)!r}')

    artifacts = []
    for key_, item in raw.items():
        key = str(key_)
        _validate_artifact_key(key)
        if not isinstance(item, Mapping):
            raise TypeError(
                f'ci_artifacts[{key!r}] must be a mapping, got {type(item)!r}'
            )

        build_commands = _as_commands(
            item.get('build_commands', item.get('build_command'))
        )
        artifact_paths = _as_commands(item.get('artifact_paths'))
        if not build_commands:
            raise ValueError(
                f'ci_artifacts[{key!r}] requires build_command/build_commands'
            )
        if not artifact_paths:
            raise ValueError(
                f'ci_artifacts[{key!r}] requires artifact_paths'
            )

        release_paths = _as_commands(item.get('release_paths'))
        release = bool(item.get('release', bool(release_paths)))
        publish_wheels = item.get('publish_wheels', False)
        if type(publish_wheels) is not bool:
            raise ValueError(f'ci_artifacts[{key!r}].publish_wheels must be boolean')
        if publish_wheels:
            if item.get('release') is not True or not release_paths:
                raise ValueError('publish_wheels requires explicit release=true and release_paths')
            if not all(path.endswith('.whl') for path in release_paths):
                raise ValueError('publish_wheels release_paths must select only .whl files')
            tags = config.get('tags', ()) or ()
            if 'purepy' not in tags or 'gitlab' in tags:
                raise ValueError('publish_wheels requires the GitHub purepy release pipeline')
        if release and not release_paths:
            release_paths = artifact_paths

        python_version = item.get('python_version')
        if python_version is not None:
            python_version = str(python_version)

        artifacts.append(
            CIArtifact(
                key=key,
                name=str(
                    item.get(
                        'name',
                        key.replace('_', ' ').replace('-', ' ').title(),
                    )
                ),
                runner=str(item.get('runner', 'ubuntu-latest')),
                shell=str(item.get('shell', 'bash')),
                python_version=python_version,
                setup_commands=_as_commands(item.get('setup_commands')),
                build_commands=build_commands,
                post_build_commands=_as_commands(
                    item.get('post_build_commands')
                ),
                artifact_paths=artifact_paths,
                release_paths=release_paths,
                test=bool(item.get('test', True)),
                release=release,
                publish_wheels=publish_wheels,
            )
        )
    return tuple(artifacts)


def get_pyproject_optional_dependency_keys(self: Any) -> set[str]:
    """Return static and setuptools-dynamic optional dependency keys."""
    pyproj_config = self.config._load_pyproject_config() or {}
    project_block = pyproj_config.get('project', {}) or {}
    optional_deps = project_block.get('optional-dependencies', {}) or {}

    tool_block = pyproj_config.get('tool', {}) or {}
    setuptools_block = tool_block.get('setuptools', {}) or {}
    setuptools_dynamic = setuptools_block.get('dynamic', {}) or {}
    dynamic_optional_deps = (
        setuptools_dynamic.get('optional-dependencies', {}) or {}
    )

    return set(optional_deps.keys()) | set(dynamic_optional_deps.keys())


def filter_pyproject_extras(
    self: Any, desired_extras: Iterable[str]
) -> tuple[str, ...]:
    """Filter desired extras to those declared by the target pyproject."""
    pyproject_fpath = self.config['repodir'] / 'pyproject.toml'
    desired = _unique(desired_extras)
    if not pyproject_fpath.exists():
        # New repo path: nothing to filter against, trust the desired list.
        return desired
    available = get_pyproject_optional_dependency_keys(self)
    return tuple(extra for extra in desired if extra in available)


def filter_requirement_groups(
    self: Any, desired_groups: Iterable[str]
) -> tuple[str, ...]:
    """Filter desired groups to checked-in ``requirements/*.txt`` files."""
    requirements_dpath = (
        Path(self.repodir) / str(DEFAULT_REQUIREMENTS_RELPATH)
    )
    desired = _unique(desired_groups)
    if not requirements_dpath.exists():
        # New repo path: nothing to filter against, trust the desired list.
        return desired
    available = {
        path.stem
        for path in requirements_dpath.glob('*.txt')
        if path.is_file()
    }
    return tuple(group for group in desired if group in available)


def format_pyproject_install_target(
    extras: Iterable[str], target: str = '.', editable: bool = False
) -> str:
    """
    Build a pip install target, omitting brackets when extras are empty.
    """
    extras = _unique(extras)
    extras_part = ''
    if extras:
        extras_part = '[' + ','.join(extras) + ']'
    quoted = f'"{target}{extras_part}"'
    if editable:
        return f'-e {quoted}'
    return quoted


def _variant_parts(key: VariantKey) -> tuple[TestScope, DependencyMode]:
    scope_text, mode_text = key.split('-', 1)
    scope: TestScope = 'minimal' if scope_text == 'minimal' else 'full'
    mode: DependencyMode = 'strict' if mode_text == 'strict' else 'loose'
    return scope, mode


def _base_variant_extras(self: Any) -> dict[VariantKey, list[str]]:
    """Return desired extras for each variant before user overrides/filtering."""
    special_loose_tags: list[str] = []
    if 'cv2' in self.tags:
        special_loose_tags.append('headless')

    use_pyproject = uses_pyproject_dependency_mode(self)
    if use_pyproject:
        # In pyproject mode the optional dependency table is authoritative.
        # Reuse the normal extras for strict jobs and let uv's resolver decide
        # lowest/highest constraints instead of inventing '-strict' extras.
        special_strict_tags = list(special_loose_tags)
        return {
            'minimal-loose': ['tests'] + special_loose_tags,
            'full-loose': ['tests', 'optional'] + special_loose_tags,
            'minimal-strict': ['tests'] + special_strict_tags,
            'full-strict': ['tests', 'optional'] + special_strict_tags,
        }
    else:
        special_strict_tags = [tag + '-strict' for tag in special_loose_tags]
        return {
            'minimal-loose': ['tests'] + special_loose_tags,
            'full-loose': ['tests', 'optional'] + special_loose_tags,
            'minimal-strict': ['tests-strict', 'runtime-strict']
            + special_strict_tags,
            'full-strict': [
                'tests-strict',
                'runtime-strict',
                'optional-strict',
            ]
            + special_strict_tags,
        }


# Maps a user-facing ci_extras key to the variant keys it expands to.
# Expressed as a lookup table (rather than an if/elif chain with an
# ``in VARIANT_KEYS`` membership test) so type checkers do not need to
# narrow a plain ``str`` key to ``VariantKey`` — narrowing semantics for
# membership tests differ across checkers and versions.
_CI_EXTRAS_TARGETS: dict[str, tuple[VariantKey, ...]] = {
    'loose': ('minimal-loose', 'full-loose'),
    'strict': ('minimal-strict', 'full-strict'),
    **{key: (key,) for key in VARIANT_KEYS},
}


def _apply_ci_extras(
    variant_extras: dict[VariantKey, list[str]],
    ci_extras: Mapping[str, list[str]],
) -> None:
    """Apply user extras in-place to variant-specific desired extras."""
    for variant_key, extras_list in ci_extras.items():
        target_keys = _CI_EXTRAS_TARGETS.get(variant_key)
        if target_keys is None:
            continue
        for key in target_keys:
            variant_extras[key] = variant_extras[key] + list(extras_list)


def make_ci_plan(self: Any) -> CIPlan:
    """Build the provider-neutral CI plan for an xcookie applier."""
    variant_extras = _base_variant_extras(self)
    _apply_ci_extras(variant_extras, _load_ci_extras(self.config))

    use_pyproject_dependencies = uses_pyproject_dependency_mode(self)
    use_pyproject_requirements = bool(
        self.config.get('use_pyproject_requirements')
    )
    if use_pyproject_dependencies:
        variant_extras = {
            key: list(filter_pyproject_extras(self, extras))
            for key, extras in variant_extras.items()
        }

    variants: list[TestVariant] = []
    for key in VARIANT_KEYS:
        scope, dependency_mode = _variant_parts(key)
        variants.append(
            TestVariant(
                key=key,
                scope=scope,
                dependency_mode=dependency_mode,
                extras=_unique(variant_extras[key]),
            )
        )

    requested_variant_keys = tuple(self.config['test_variants'])
    requested_set = set(requested_variant_keys)
    active_variants = tuple(
        variant for variant in variants if variant.key in requested_set
    )

    typecheck_tools = resolve_typecheck_tools(
        self.config.get('typecheck_tools', 'auto'),
        self.tags,
    )
    configured_typecheck_extras = self.config.get(
        'typecheck_install_extras', DEFAULT_TYPECHECK_INSTALL_EXTRAS
    )
    desired_typecheck_extras = _as_list(configured_typecheck_extras)
    typecheck_python_versions = _unique(
        _as_list(self.config.get('typecheck_python_versions', []))
    )
    for version in typecheck_python_versions:
        if re.fullmatch(r'[0-9]+\.[0-9]+', version) is None:
            raise ValueError(
                'typecheck_python_versions entries must be major.minor '
                f'strings, got {version!r}'
            )
    if use_pyproject_requirements:
        desired_sdist_extras = ['tests']
        if 'cv2' in self.tags:
            desired_sdist_extras.append('headless')
        if 'gdal' in self.tags:
            desired_sdist_extras.append('gdal')
        typecheck_extras = filter_pyproject_extras(
            self, desired_typecheck_extras
        )
        sdist_test_extras = filter_pyproject_extras(self, desired_sdist_extras)
    else:
        typecheck_extras = filter_requirement_groups(
            self, desired_typecheck_extras
        )
        sdist_test_extras = tuple()

    workspace_members = load_workspace_members(self.config)
    validate_workspace_sync(self, workspace_members)

    return CIPlan(
        optional_dependency_keys=frozenset(
            get_pyproject_optional_dependency_keys(self)
        ),
        test_variants=tuple(variants),
        active_test_variants=active_variants,
        typecheck_extras=tuple(typecheck_extras),
        typecheck_python_versions=typecheck_python_versions,
        typecheck_tools=typecheck_tools,
        sdist_test_extras=tuple(sdist_test_extras),
        ci_artifacts=load_ci_artifacts(self.config),
        ci_source_checks=load_ci_source_checks(self.config),
        workspace_members=workspace_members,
    )
