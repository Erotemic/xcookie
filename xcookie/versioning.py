"""Package-version discovery and maintenance for xcookie."""

from __future__ import annotations

import ast
import dataclasses
import datetime as datetime_mod
import re
from typing import Literal

import ubelt as ub
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from xcookie._toml import loads as toml_loads


_RELATIVE_BUMPS = {'major', 'minor', 'patch', 'micro'}


@dataclasses.dataclass(frozen=True)
class VersionSource:
    """A statically editable package-version source."""

    path: ub.Path
    kind: Literal['python', 'pyproject', 'version-file']
    version: str
    variable: str | None = None

    def updated_text(self, new_version: str) -> str:
        """Return this source with only its authoritative version changed."""
        text = self.path.read_text()
        if self.kind == 'python':
            assert self.variable is not None
            pattern = re.compile(
                rf"(?m)^(?P<prefix>\s*{re.escape(self.variable)}"
                r"(?:\s*:\s*[^=]+)?\s*=\s*)"
                rf"(?P<quote>['\"]){re.escape(self.version)}(?P=quote)"
                r"(?P<suffix>\s*(?:#.*)?)$"
            )
            matches = list(pattern.finditer(text))
            if len(matches) != 1:
                raise RuntimeError(
                    f'Expected exactly one assignment to {self.variable!r} '
                    f'in {self.path}, found {len(matches)}'
                )
            match = matches[0]
            quote = match.group('quote')
            replacement = (
                match.group('prefix')
                + quote
                + new_version
                + quote
                + match.group('suffix')
            )
            return text[: match.start()] + replacement + text[match.end() :]

        if self.kind == 'pyproject':
            lines = text.splitlines(keepends=True)
            section = None
            replaced = 0
            pattern = re.compile(
                rf"^(?P<prefix>\s*version\s*=\s*)"
                rf"(?P<quote>['\"]){re.escape(self.version)}(?P=quote)"
                r"(?P<suffix>\s*(?:#.*)?(?:\r?\n)?)$"
            )
            for index, line in enumerate(lines):
                section_match = re.match(r'^\s*\[([^]]+)\]\s*$', line.strip())
                if section_match:
                    section = section_match.group(1)
                    continue
                if section == 'project':
                    project_match = pattern.match(line)
                    if project_match:
                        quote = project_match.group('quote')
                        lines[index] = (
                            project_match.group('prefix')
                            + quote
                            + new_version
                            + quote
                            + project_match.group('suffix')
                        )
                        replaced += 1
            if replaced != 1:
                raise RuntimeError(
                    'Expected exactly one [project] version assignment in '
                    f'{self.path}, found {replaced}'
                )
            return ''.join(lines)

        if self.kind == 'version-file':
            stripped = text.strip()
            if stripped != self.version:
                raise RuntimeError(
                    f'Expected {self.path} to contain only version '
                    f'{self.version!r}, found {stripped!r}'
                )
            prefix_len = len(text) - len(text.lstrip())
            suffix_len = len(text) - len(text.rstrip())
            prefix = text[:prefix_len]
            suffix = text[len(text) - suffix_len :] if suffix_len else ''
            return prefix + new_version + suffix

        raise AssertionError(f'Unknown version source kind={self.kind!r}')


@dataclasses.dataclass(frozen=True)
class VersionTextEdit:
    """One additional file edit coupled to a root version bump."""

    path: ub.Path
    text: str


@dataclasses.dataclass(frozen=True)
class VersionBumpPlan:
    """Resolved edits for one package-version bump."""

    current_version: str
    next_version: str
    version_source: VersionSource
    changelog_path: ub.Path
    version_text: str
    changelog_text: str
    additional_edits: tuple[VersionTextEdit, ...] = ()

    def apply(self) -> None:
        """Write the validated version and changelog edits."""
        self.version_source.path.write_text(self.version_text)
        for edit in self.additional_edits:
            edit.path.write_text(edit.text)
        self.changelog_path.write_text(self.changelog_text)


def _parse_python_assignment(path: ub.Path, variable: str) -> str | None:
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id == variable:
                    value_node = node.value
                    if value_node is None:
                        continue
                    try:
                        value = ast.literal_eval(value_node)
                    except (TypeError, ValueError):
                        return None
                    return value if isinstance(value, str) else None
    return None


def _candidate_module_paths(
    repodir: ub.Path, data: dict, module_name: str
) -> list[ub.Path]:
    tool = data.get('tool', {})
    xcookie_config = tool.get('xcookie', {})
    setuptools = tool.get('setuptools', {})
    roots = [ub.Path(xcookie_config.get('rel_mod_parent_dpath', '.'))]

    packages = setuptools.get('packages', {})
    if isinstance(packages, dict):
        find_config = packages.get('find', {})
        if isinstance(find_config, dict):
            where = find_config.get('where', []) or []
            roots.extend(ub.Path(item) for item in where)

    roots.append(ub.Path('.'))
    rel_module = ub.Path(*module_name.split('.'))
    candidates = []
    for root in ub.oset(roots):
        candidates.extend(
            [
                repodir / root / rel_module / '__init__.py',
                repodir / root / f'{rel_module}.py',
            ]
        )
    return list(ub.oset(candidates))



def _find_legacy_setup_version_source(repodir: ub.Path) -> VersionSource | None:
    """Recognize the static ``setup.py`` version pattern used by line_profiler.

    Its ``VERSION = parse_version(INIT_PATH)`` reads the ``__version__``
    assignment in a named Python source file. Inspect the AST rather than
    executing setup.py or importing the package.
    """
    setup_path = repodir / 'setup.py'
    if not setup_path.is_file():
        return None
    try:
        tree = ast.parse(setup_path.read_text())
    except (OSError, SyntaxError):
        return None

    init_path = None
    uses_init_version = False
    for statement in tree.body:
        if not isinstance(statement, ast.Assign) or len(statement.targets) != 1:
            continue
        target = statement.targets[0]
        if not isinstance(target, ast.Name):
            continue
        if target.id == 'INIT_PATH':
            try:
                init_path = ast.literal_eval(statement.value)
            except (ValueError, TypeError):
                continue
        if target.id == 'VERSION':
            call = statement.value
            uses_init_version = (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == 'parse_version'
                and len(call.args) == 1
                and isinstance(call.args[0], ast.Name)
                and call.args[0].id == 'INIT_PATH'
                and not call.keywords
            )

    if not uses_init_version or not isinstance(init_path, str):
        return None
    candidate = (repodir / init_path).resolve()
    if not candidate.is_relative_to(repodir.resolve()) or not candidate.is_file():
        return None
    version = _parse_python_assignment(candidate, '__version__')
    if version is None:
        return None
    return VersionSource(
        path=candidate,
        kind='python',
        version=version,
        variable='__version__',
    )


def find_version_source(
    repodir: str | ub.Path,
    data: dict | None = None,
    *,
    required: bool = True,
) -> VersionSource | None:
    """Locate the authoritative package version without importing package code."""
    repodir = ub.Path(repodir).absolute()
    pyproject_path = repodir / 'pyproject.toml'
    if data is None:
        if not pyproject_path.exists():
            if required:
                raise RuntimeError(
                    f'Cannot find version: {pyproject_path} does not exist'
                )
            return None
        data = toml_loads(pyproject_path.read_text())

    project = data.get('project', {})
    static_version = project.get('version')
    if isinstance(static_version, str):
        return VersionSource(
            path=pyproject_path,
            kind='pyproject',
            version=static_version,
        )

    tool = data.get('tool', {})
    setuptools = tool.get('setuptools', {})
    dynamic = setuptools.get('dynamic', {})
    version_spec = dynamic.get('version', {})
    if not isinstance(version_spec, dict):
        version_spec = {}

    attr = version_spec.get('attr')
    if isinstance(attr, str):
        module_name, sep, variable = attr.rpartition('.')
        if not sep:
            if required:
                raise RuntimeError(
                    f'Invalid tool.setuptools.dynamic.version.attr={attr!r}'
                )
            return None
        matches = []
        for path in _candidate_module_paths(repodir, data, module_name):
            version = _parse_python_assignment(path, variable)
            if version is not None:
                matches.append((path, version))
        if len(matches) == 1:
            path, version = matches[0]
            return VersionSource(
                path=path,
                kind='python',
                version=version,
                variable=variable,
            )
        if matches:
            if required:
                raise RuntimeError(
                    f'Version attr {attr!r} resolved to multiple files: '
                    + ', '.join(str(path) for path, _ in matches)
                )
            return None
        if required:
            raise RuntimeError(
                f'Could not resolve version attr {attr!r} to a Python file'
            )
        return None

    version_files = version_spec.get('file')
    if isinstance(version_files, str):
        version_files = [version_files]
    if isinstance(version_files, (list, tuple)):
        matches = []
        for relpath in version_files:
            path = repodir / relpath
            if path.exists():
                version = path.read_text().strip()
                if version:
                    matches.append((path, version))
        if len(matches) == 1:
            path, version = matches[0]
            return VersionSource(
                path=path, kind='version-file', version=version
            )
        if matches:
            if required:
                raise RuntimeError(
                    'Dynamic version file resolved to multiple candidates: '
                    + ', '.join(str(path) for path, _ in matches)
                )
            return None

    legacy_source = _find_legacy_setup_version_source(repodir)
    if legacy_source is not None:
        return legacy_source

    if required:
        raise RuntimeError(
            'Could not find an editable package version. Expected '
            '[project].version, [tool.setuptools.dynamic].version.attr/file, '
            'or a recognized static setup.py version source.'
        )
    return None


def build_initial_changelog(version: str) -> str:
    """Build the changelog scaffold used for a newly generated project."""
    return ub.codeblock(
        f"""
        # Changelog
        We [keep a changelog](https://keepachangelog.com/en/1.0.0/).
        We aim to adhere to [semantic versioning](https://semver.org/spec/v2.0.0.html).

        ## Version {version} - Unreleased

        ### Added
        * Initial version
        """
    )


def update_changelog_for_bump(
    text: str,
    current_version: str,
    next_version: str,
    release_date: datetime_mod.date,
) -> str:
    """Close the current changelog entry and prepend the next version.

    Older xcookie repositories do not all use the current changelog heading
    convention. In particular, some released versions use headings such as
    ``## [Version 2.2.0] -`` or omit the current package version entirely.
    Treat an older leading version as stale history and start the new cycle
    above it instead of requiring a manual changelog rewrite first.
    """
    heading_pattern = re.compile(
        r'^##\s+\[?Version(?P<colon>:?)\s+'
        r'(?P<version>[^\]\s]+)'
        r'\]?'
        r'(?P<tail>.*)$'
    )
    lines = text.splitlines(keepends=True)
    headings = []
    for index, line in enumerate(lines):
        match = heading_pattern.match(line.rstrip('\r\n'))
        if match:
            tail = match.group('tail').strip()
            status = tail.lstrip('-').strip() if tail.startswith('-') else tail
            headings.append((index, match, status))

    if not headings:
        raise RuntimeError('Could not find any version headings in CHANGELOG.md')

    current_matches = [
        item for item in headings if item[1].group('version') == current_version
    ]
    if len(current_matches) > 1:
        raise RuntimeError(
            f'Expected at most one changelog heading for version '
            f'{current_version}, found {len(current_matches)}'
        )
    if any(m.group('version') == next_version for _, m, _ in headings):
        raise RuntimeError(f'CHANGELOG.md already contains version {next_version}')

    if current_matches:
        current_index, _, status = current_matches[0]
        if headings[0][1].group('version') != current_version:
            raise RuntimeError(
                'The current package version appears in CHANGELOG.md but is '
                'not the first version heading; '
                f'package={current_version}, changelog='
                f'{headings[0][1].group("version")}'
            )
    else:
        first_index, first_match, _ = headings[0]
        try:
            first_version = Version(first_match.group('version'))
        except ValueError as ex:
            raise RuntimeError(
                'Cannot compare the package version against the first '
                f'changelog version {first_match.group("version")!r}'
            ) from ex
        if first_version >= Version(current_version):
            raise RuntimeError(
                'The package version is missing from the changelog and the '
                'first changelog version is not older; '
                f'package={current_version}, changelog={first_version}'
            )
        current_index = first_index
        status = None

    # Preserve the leading heading style ("Version" vs "Version:") so that
    # the next development section matches the project's existing changelog.
    heading_prefix = (
        '## Version:' if headings[0][1].group('colon') else '## Version'
    )

    if status in {'Unreleased', ''}:
        newline = '\n' if lines[current_index].endswith('\n') else ''
        if lines[current_index].endswith('\r\n'):
            newline = '\r\n'
        lines[current_index] = (
            f'{heading_prefix} {current_version} - '
            f'Released {release_date.isoformat()}{newline}'
        )
    elif status is not None and not re.fullmatch(
        r'Released\s+\d{4}-\d{2}-\d{2}', status
    ):
        raise RuntimeError(
            f'Expected version {current_version} changelog status to be '
            f'Unreleased, blank, or Released YYYY-MM-DD, found {status!r}'
        )

    new_heading = f'{heading_prefix} {next_version} - Unreleased\n\n\n'
    lines.insert(current_index, new_heading)
    return ''.join(lines)


def update_rst_changelog_for_bump(
    text: str,
    current_version: str,
    next_version: str,
) -> str:
    """Advance an underlined-version reStructuredText changelog.

    Unlike xcookie's Markdown changelog, legacy RST changelogs such as
    line_profiler's do not mark releases explicitly. If their first entry is
    *ahead* of the package version, treat it as an existing draft: leave it
    alone when it already matches the target, or retitle it for a larger bump
    while keeping its notes. Otherwise prepend a new empty entry.
    """
    lines = text.splitlines(keepends=True)
    headings = []
    for index in range(len(lines) - 1):
        title = lines[index].rstrip('\r\n')
        if not re.fullmatch(r'\d+(?:\.\d+)+[a-zA-Z0-9.+-]*', title):
            continue
        try:
            version = Version(title)
        except ValueError:
            continue
        underline = lines[index + 1].rstrip('\r\n')
        if (
            not underline
            or underline[0] not in '-~^=+*#'
            or underline != underline[0] * len(underline)
            or len(underline) < len(title)
        ):
            continue
        headings.append((index, version, underline[0], len(underline)))

    if not headings:
        raise RuntimeError('Could not find any version headings in CHANGELOG.rst')

    first_index, first_version, underline_char, underline_width = headings[0]
    current = Version(current_version)
    target = Version(next_version)
    if any(version == target for _, version, _, _ in headings[1:]):
        raise RuntimeError(f'CHANGELOG.rst already contains version {next_version}')

    newline = '\r\n' if lines[first_index].endswith('\r\n') else '\n'
    if first_version > current:
        if first_version > target:
            raise RuntimeError(
                'The first changelog version is newer than the requested '
                f'bump: package={current}, changelog={first_version}, '
                f'target={target}'
            )
        if any(version > current for _, version, _, _ in headings[1:]):
            raise RuntimeError(
                'CHANGELOG.rst has multiple entries newer than the package '
                f'version {current}; cannot identify the draft section'
            )
        if first_version == target:
            return text
        # Retitle the already-started development notes, not past releases.
        lines[first_index] = next_version + newline
        lines[first_index + 1] = (
            underline_char * max(underline_width, len(next_version)) + newline
        )
    else:
        if any(version == current for _, version, _, _ in headings[1:]):
            raise RuntimeError(
                'The current package version appears in CHANGELOG.rst but '
                f'is not its first entry: package={current}'
            )
        lines.insert(
            first_index,
            next_version
            + newline
            + underline_char * max(underline_width, len(next_version))
            + newline * 2,
        )
    return ''.join(lines)


def _load_workspace_sync_config(repodir: ub.Path) -> tuple[bool, list[str], dict]:
    pyproject_path = repodir / 'pyproject.toml'
    if not pyproject_path.exists():
        return False, [], {}
    data = toml_loads(pyproject_path.read_text())
    xcookie = data.get('tool', {}).get('xcookie', {}) or {}
    sync = bool(xcookie.get('workspace_sync_versions', False))
    members = xcookie.get('workspace_members', []) or []
    if isinstance(members, str):
        members = [members]
    return sync, [str(item) for item in members], data


def _find_exact_dependency_pins(
    project_data: dict,
    pkg_name: str,
    version: str,
) -> list[str]:
    dependencies = project_data.get('project', {}).get('dependencies', []) or []
    target_name = canonicalize_name(pkg_name)
    matching_entries = []
    for entry in dependencies:
        if not isinstance(entry, str):
            continue
        try:
            req = Requirement(entry)
        except Exception:
            continue
        if canonicalize_name(req.name) != target_name:
            continue
        if str(req.specifier) == f'=={version}' and not req.marker:
            matching_entries.append(entry)
    return matching_entries


def _replace_exact_dependency_pin(
    text: str,
    project_data: dict,
    pkg_name: str,
    current_version: str,
    next_version: str,
) -> str:
    matching_entries = _find_exact_dependency_pins(
        project_data,
        pkg_name,
        current_version,
    )
    if len(matching_entries) != 1:
        raise RuntimeError(
            f'workspace_sync_versions requires exactly one direct dependency '
            f'pin {pkg_name}=={current_version}; found {matching_entries!r}'
        )
    old_entry = matching_entries[0]
    new_entry = re.sub(
        rf'=={re.escape(current_version)}$',
        f'=={next_version}',
        old_entry,
    )
    pattern = re.compile(
        r'(?P<quote>[\"\'])' + re.escape(old_entry) + r'(?P=quote)'
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise RuntimeError(
            f'Expected exactly one textual dependency {old_entry!r} in '
            f'pyproject.toml, found {len(matches)}'
        )
    match = matches[0]
    quote = match.group('quote')
    return text[: match.start()] + quote + new_entry + quote + text[match.end() :]


def _updated_toml_section_version_text(
    path: ub.Path,
    *,
    section_name: str,
    current_version: str,
    next_version: str,
) -> str:
    """Update exactly one ``version`` key in a named TOML section."""
    text = path.read_text()
    lines = text.splitlines(keepends=True)
    section = None
    replaced = 0
    pattern = re.compile(
        rf"^(?P<prefix>\s*version\s*=\s*)"
        rf"(?P<quote>['\"]){re.escape(current_version)}(?P=quote)"
        r"(?P<suffix>\s*(?:#.*)?(?:\r?\n)?)$"
    )
    for index, line in enumerate(lines):
        section_match = re.match(r'^\s*\[([^]]+)\]\s*$', line.strip())
        if section_match:
            section = section_match.group(1)
            continue
        if section == section_name:
            match = pattern.match(line)
            if match:
                quote = match.group('quote')
                lines[index] = (
                    match.group('prefix')
                    + quote
                    + next_version
                    + quote
                    + match.group('suffix')
                )
                replaced += 1
    if replaced != 1:
        raise RuntimeError(
            f'Expected exactly one [{section_name}] version assignment equal '
            f'to {current_version!r} in {path}, found {replaced}'
        )
    return ''.join(lines)


def _plan_local_version_mirror_edits(
    repodir: ub.Path,
    source: VersionSource,
    next_version: str,
) -> tuple[VersionTextEdit, ...]:
    """Synchronize recognized local mirrors that matched before the bump.

    Static PEP 621 projects often duplicate their distribution version in a
    package ``__version__`` and, for Maturin projects, in the Rust crate
    manifest.  Treat those locations as mirrors only when they already equal
    the authoritative version.  A deliberately independent version therefore
    remains untouched.
    """
    pyproject_path = repodir / 'pyproject.toml'
    if not pyproject_path.exists():
        return tuple()
    data = toml_loads(pyproject_path.read_text())
    project = data.get('project', {}) or {}
    tool = data.get('tool', {}) or {}
    xcookie_config = tool.get('xcookie', {}) or {}

    additional: list[VersionTextEdit] = []
    seen_paths: set[ub.Path] = {source.path.resolve()}

    module_name = xcookie_config.get('mod_name')
    if not isinstance(module_name, str) or not module_name:
        project_name = project.get('name')
        if isinstance(project_name, str) and project_name:
            module_name = project_name.replace('-', '_')
        else:
            module_name = None

    if module_name is not None:
        python_mirrors = []
        for path in _candidate_module_paths(repodir, data, module_name):
            if not path.exists() or path.resolve() in seen_paths:
                continue
            version = _parse_python_assignment(path, '__version__')
            if version == source.version:
                python_mirrors.append(path)
        if len(python_mirrors) > 1:
            raise RuntimeError(
                'Multiple package __version__ mirrors match the authoritative '
                f'version: {python_mirrors!r}'
            )
        if python_mirrors:
            path = python_mirrors[0]
            mirror_source = VersionSource(
                path=path,
                kind='python',
                version=source.version,
                variable='__version__',
            )
            additional.append(
                VersionTextEdit(
                    path=path,
                    text=mirror_source.updated_text(next_version),
                )
            )
            seen_paths.add(path.resolve())

    # Even when pyproject.toml supplies the version, legacy setup.py may
    # still read a separate source file to determine the wheel version.
    # Treat that source as a required mirror, not an independent package.
    legacy_source = _find_legacy_setup_version_source(repodir)
    if legacy_source is not None and legacy_source.path.resolve() not in seen_paths:
        if legacy_source.version != source.version:
            raise RuntimeError(
                'setup.py package version does not match the authoritative '
                f'version: setup.py={legacy_source.version}, '
                f'authoritative={source.version}'
            )
        additional.append(
            VersionTextEdit(
                path=legacy_source.path,
                text=legacy_source.updated_text(next_version),
            )
        )
        seen_paths.add(legacy_source.path.resolve())

    # Script entry points can also carry a copy of the package version.
    entry_points = xcookie_config.get('entry_points', {}) or {}
    console_scripts = (
        entry_points.get('console_scripts', [])
        if isinstance(entry_points, dict)
        else []
    ) or []
    if isinstance(console_scripts, str):
        console_scripts = [console_scripts]
    for script in console_scripts:
        if not isinstance(script, str) or '=' not in script:
            continue
        module_spec = script.partition('=')[2].strip().partition(':')[0]
        if not re.fullmatch(r'[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*', module_spec):
            continue
        matching_paths = [
            path
            for path in _candidate_module_paths(repodir, data, module_spec)
            if path.is_file()
            and path.resolve() not in seen_paths
            and _parse_python_assignment(path, '__version__') == source.version
        ]
        if len(matching_paths) > 1:
            raise RuntimeError(
                f'Multiple version mirrors match script {script!r}: '
                f'{matching_paths!r}'
            )
        if matching_paths:
            mirror_path = matching_paths[0]
            mirror_source = VersionSource(
                path=mirror_path,
                kind='python',
                version=source.version,
                variable='__version__',
            )
            additional.append(
                VersionTextEdit(
                    path=mirror_path,
                    text=mirror_source.updated_text(next_version),
                )
            )
            seen_paths.add(mirror_path.resolve())

    maturin = tool.get('maturin', {}) or {}
    manifest_path = maturin.get('manifest-path')
    if isinstance(manifest_path, str) and manifest_path:
        cargo_path = (repodir / manifest_path).resolve()
        if cargo_path.exists() and cargo_path not in seen_paths:
            cargo_data = toml_loads(cargo_path.read_text())
            cargo_version = (cargo_data.get('package', {}) or {}).get('version')
            if cargo_version == source.version:
                additional.append(
                    VersionTextEdit(
                        path=cargo_path,
                        text=_updated_toml_section_version_text(
                            cargo_path,
                            section_name='package',
                            current_version=source.version,
                            next_version=next_version,
                        ),
                    )
                )
                seen_paths.add(cargo_path)

    return tuple(additional)


def _plan_workspace_version_edits(
    repodir: ub.Path,
    source: VersionSource,
    next_version: str,
    version_text: str,
) -> tuple[str, tuple[VersionTextEdit, ...]]:
    sync, member_paths, root_data = _load_workspace_sync_config(repodir)
    if not sync:
        return version_text, tuple()
    if not member_paths:
        raise RuntimeError(
            'workspace_sync_versions=true requires at least one workspace member'
        )

    root_pyproject_path = repodir / 'pyproject.toml'
    root_project = root_data.get('project', {}) or {}
    root_pkg_name = root_project.get('name')
    if not isinstance(root_pkg_name, str) or not root_pkg_name:
        raise RuntimeError(
            'workspace_sync_versions requires the root [project].name'
        )

    root_pyproject_text = (
        version_text
        if source.path.resolve() == root_pyproject_path.resolve()
        else root_pyproject_path.read_text()
    )
    additional: list[VersionTextEdit] = []
    seen_paths: set[ub.Path] = set()
    for relpath in member_paths:
        member_dpath = (repodir / relpath).resolve()
        member_pyproject = member_dpath / 'pyproject.toml'
        if not member_pyproject.exists():
            raise RuntimeError(
                f'workspace member {relpath!r} has no pyproject.toml'
            )
        member_data = toml_loads(member_pyproject.read_text())
        member_project = member_data.get('project', {}) or {}
        member_pkg_name = member_project.get('name')
        if not isinstance(member_pkg_name, str):
            raise RuntimeError(
                f'workspace member {relpath!r} requires [project].name'
            )
        member_source = find_version_source(
            member_dpath, data=member_data, required=True
        )
        assert member_source is not None
        if member_source.version != source.version:
            raise RuntimeError(
                f'workspace member {member_pkg_name!r} version '
                f'{member_source.version} does not match root version '
                f'{source.version}'
            )
        member_pyproject_text = member_pyproject.read_text()
        root_pins = _find_exact_dependency_pins(
            root_data,
            member_pkg_name,
            source.version,
        )
        member_pins = _find_exact_dependency_pins(
            member_data,
            root_pkg_name,
            source.version,
        )
        if len(root_pins) + len(member_pins) != 1:
            raise RuntimeError(
                'workspace_sync_versions requires exactly one direct exact '
                'dependency pin linking the root and workspace member; '
                f'root->{member_pkg_name}={len(root_pins)}, '
                f'{member_pkg_name}->{root_pkg_name}={len(member_pins)}'
            )

        root_pin_count = len(root_pins)
        member_pin_count = len(member_pins)
        if root_pin_count:
            root_pyproject_text = _replace_exact_dependency_pin(
                root_pyproject_text,
                root_data,
                member_pkg_name,
                source.version,
                next_version,
            )
        if member_pin_count:
            member_pyproject_text = _replace_exact_dependency_pin(
                member_pyproject_text,
                member_data,
                root_pkg_name,
                source.version,
                next_version,
            )

        member_version_text = member_source.updated_text(next_version)
        if member_source.path.resolve() == member_pyproject.resolve():
            # Apply the dependency pin update and version update to the same
            # text without emitting two competing edits for pyproject.toml.
            member_version_text = _replace_exact_dependency_pin(
                member_version_text,
                member_data,
                root_pkg_name,
                source.version,
                next_version,
            ) if member_pin_count else member_version_text
            member_pyproject_text = member_version_text

        member_edit = VersionTextEdit(
            path=member_source.path,
            text=member_version_text,
        )
        if member_edit.path.resolve() in seen_paths:
            raise RuntimeError(
                f'duplicate workspace version source: {member_edit.path}'
            )
        seen_paths.add(member_edit.path.resolve())
        additional.append(member_edit)

        if (
            member_pin_count
            and member_source.path.resolve() != member_pyproject.resolve()
        ):
            if member_pyproject.resolve() in seen_paths:
                raise RuntimeError(
                    f'duplicate workspace version source: {member_pyproject}'
                )
            seen_paths.add(member_pyproject.resolve())
            additional.append(
                VersionTextEdit(
                    path=member_pyproject,
                    text=member_pyproject_text,
                )
            )

        for mirror_edit in _plan_local_version_mirror_edits(
            member_dpath, member_source, next_version
        ):
            if mirror_edit.path.resolve() in seen_paths:
                raise RuntimeError(
                    f'duplicate workspace version source: {mirror_edit.path}'
                )
            seen_paths.add(mirror_edit.path.resolve())
            additional.append(mirror_edit)

    original_root_pyproject_text = root_pyproject_path.read_text()
    if source.path.resolve() == root_pyproject_path.resolve():
        version_text = root_pyproject_text
    elif root_pyproject_text != original_root_pyproject_text:
        additional.append(
            VersionTextEdit(
                path=root_pyproject_path,
                text=root_pyproject_text,
            )
        )
    return version_text, tuple(additional)


class VersionBumper:
    """Bump a package version and roll its changelog to the next cycle."""

    def __init__(self, repodir: str | ub.Path = '.') -> None:
        self.repodir = ub.Path(repodir).absolute()

    def find_version_source(self) -> VersionSource:
        """Locate the authoritative version without importing package code."""
        source = find_version_source(self.repodir, required=True)
        assert source is not None
        return source

    def create_branch(self, branch_name: str) -> None:
        """Create and switch to the requested branch before editing files."""
        info = ub.cmd(
            ['git', 'switch', '-c', branch_name],
            cwd=self.repodir,
            verbose=2,
        )
        if info['ret'] != 0:
            detail = (info.get('err') or info.get('out') or '').strip()
            suffix = f': {detail}' if detail else ''
            raise RuntimeError(f'Could not create branch {branch_name!r}{suffix}')

    @staticmethod
    def resolve_next_version(current: str, target: str) -> str:
        """Resolve ``patch``/``minor``/``major`` or an explicit version."""
        current_version = Version(current)
        target = target.lower() if target.lower() in _RELATIVE_BUMPS else target
        if target in _RELATIVE_BUMPS:
            if any(
                [
                    current_version.epoch,
                    current_version.pre,
                    current_version.post,
                    current_version.dev,
                    current_version.local,
                ]
            ):
                raise ValueError(
                    'Relative bumps require a plain release version; use an '
                    f'explicit target for current version {current!r}'
                )
            major = current_version.major
            minor = current_version.minor
            patch = current_version.micro
            if target == 'major':
                next_version = Version(f'{major + 1}.0.0')
            elif target == 'minor':
                next_version = Version(f'{major}.{minor + 1}.0')
            else:
                next_version = Version(f'{major}.{minor}.{patch + 1}')
        else:
            next_version = Version(target)

        if next_version <= current_version:
            raise ValueError(
                f'Next version {next_version} must be greater than current '
                f'version {current_version}'
            )
        return str(next_version)

    def plan(
        self,
        target: str = 'patch',
        *,
        release_date: datetime_mod.date | None = None,
    ) -> VersionBumpPlan:
        """Validate and construct the coordinated bump before writing files."""
        source = self.find_version_source()
        next_version = self.resolve_next_version(source.version, target)
        changelog_paths = [
            self.repodir / name for name in ('CHANGELOG.md', 'CHANGELOG.rst')
            if (self.repodir / name).is_file()
        ]
        if not changelog_paths:
            raise RuntimeError(
                'Cannot bump version: expected CHANGELOG.md or CHANGELOG.rst'
            )
        if len(changelog_paths) > 1:
            raise RuntimeError(
                'Cannot bump version: both CHANGELOG.md and CHANGELOG.rst '
                'exist; select a single authoritative changelog'
            )
        changelog_path = changelog_paths[0]
        if release_date is None:
            release_date = datetime_mod.date.today()
        version_text = source.updated_text(next_version)
        local_mirror_edits = _plan_local_version_mirror_edits(
            self.repodir, source, next_version
        )
        version_text, workspace_edits = _plan_workspace_version_edits(
            self.repodir, source, next_version, version_text
        )
        additional_edits = local_mirror_edits + workspace_edits
        resolved_paths = [edit.path.resolve() for edit in additional_edits]
        if len(resolved_paths) != len(set(resolved_paths)):
            raise RuntimeError(
                'A version bump planned multiple edits for the same file'
            )
        if changelog_path.suffix == '.rst':
            changelog_text = update_rst_changelog_for_bump(
                changelog_path.read_text(), source.version, next_version
            )
        else:
            changelog_text = update_changelog_for_bump(
                changelog_path.read_text(),
                source.version,
                next_version,
                release_date,
            )
        return VersionBumpPlan(
            current_version=source.version,
            next_version=next_version,
            version_source=source,
            changelog_path=changelog_path,
            version_text=version_text,
            changelog_text=changelog_text,
            additional_edits=additional_edits,
        )

    def bump(
        self,
        target: str = 'patch',
        *,
        release_date: datetime_mod.date | None = None,
        branch: bool = False,
    ) -> VersionBumpPlan:
        """Apply a validated package/changelog bump and report the transition."""
        plan = self.plan(target, release_date=release_date)
        if branch:
            branch_name = f'dev/{plan.next_version}'
            self.create_branch(branch_name)
            print(f'Created branch {branch_name}')
        plan.apply()
        print(f'Bumped version {plan.current_version} -> {plan.next_version}')
        print(f'Updated {plan.version_source.path}')
        for edit in plan.additional_edits:
            print(f'Updated {edit.path}')
        print(f'Updated {plan.changelog_path}')
        return plan
