# Changelog

We are currently working on porting this changelog to the specifications in
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/).
This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).


## Version 0.5.3 - Unreleased

### Added
* `xcookie setup-publishing` ensures GitHub environments for PyPI and TestPyPI
  Trusted Publishing and prints registration details for each distribution.
* GitHub purepy projects can explicitly route qualified additional Python
  platform wheels through the normal publication pipeline using
  `ci_artifacts.<key>.publish_wheels`; the universal wheel remains required.
  Validate distribution identity, tags, and unique filenames before merging.
* Source checks can upload successful qualification evidence with `artifact_paths`;
  generated GitHub checks can also be dispatched manually. These outputs are
  never release artifacts.
* Preserve explicit build requirements for purepy in-tree PEP 517 backends.
* ``xcookie secrets --backend=github`` and ``--backend=gitlab`` select a
  single configured CI provider; the default ``all`` preserves existing rotation.
* ``typecheck_python_versions`` configures explicit Python target versions for
  generated root type-checking jobs on GitHub and GitLab.

* ``typecheck_tools`` selects ``ty``, ``mypy``, and/or ``pyrefly`` in root CI
  jobs on GitHub and GitLab, with legacy defaults preserved.

### Fixed
* Type-checking jobs install available ``tests`` and ``optional`` dependency
  groups by default so optional imports resolve. Explicit overrides and the
  minimal-dependency runtime test variants are unchanged.
* Use kwconf's inherited CLI description property instead of overriding its
  lazy descriptor, preserving help text and Pyrefly compatibility.


## Version 0.5.2 - Released 2026-11-18


## Version 0.5.1 - Released 2026-11-18

### Added
* ``xcookie bump`` now supports version-underlined ``CHANGELOG.rst`` files,
  including carrying existing draft notes forward when a release target changes.
* Legacy ``setup.py`` projects that use ``VERSION = parse_version(INIT_PATH)``
  can now bump their static version source without importing package code.
* Added first-class Python workspace members for same-repository distributions.
  GitHub CI builds and tests each member in isolation, root jobs install local
  members only when the root declares them as dependencies, and
  trusted-publishing release jobs publish member distributions alongside the
  root distribution. Workspace members may now be pure-Python or binary
  ``binpy`` packages, including optional native accelerators that depend on the
  root package without leaking back into the root install.
* Added ``typecheck_install_extras`` so generated typecheck jobs can install
  optional dependencies needed to resolve the source surface they check.
* Added ``workspace_sync_versions`` so ``xcookie bump`` can keep workspace
  package versions synchronized and update exact root dependency pins.
* Added reusable binary-wheel CI for stable-ABI packages such as ``abi3``:
  one project-selected wheel per platform can be exercised across every
  configured CPython version while preserving the historical
  ``ci_versionless_wheels`` spelling.
* Added generic source-check and post-wheel-build validation hooks so projects
  can run backend parity checks in normal CI and inspect built wheel artifacts
  without hand-editing generated workflows.
* Source checks now render as a dedicated GitHub ``checks.yml`` workflow and,
  on GitLab, as a standalone local include beside the self-contained primary
  pipeline. Repositories without source checks keep their existing CI layout.
* GitLab binary test jobs now honor the existing ``test_env`` configuration,
  matching GitHub so backend-forcing and other runtime validation environment
  variables are generator-owned on both providers.
* Binary projects with an explicit non-setuptools PEP 517 backend (for example
  maturin) now retain that backend and its cibuildwheel configuration instead
  of having xcookie reintroduce the legacy scikit-build/Cython/CMake stack.
* Generated binary-wheel helpers now clear stale wheelhouses, honor reusable
  wheel build selectors from ``[tool.cibuildwheel]``, and run configured
  post-build artifact validation commands.
* PyPI Trusted Publishing can now be selected per CI provider. Legacy
  ``true`` retains its historical GitHub-only meaning, while provider lists
  such as ``["github", "gitlab"]`` opt GitLab into OIDC publishing.
  GitLab emits a dedicated minimal PyPI publication job that requests a
  ``pypi`` audience ID token, binds it to the ``pypi`` environment, and
  publishes with Twine without long-lived PyPI credentials. Generated GitLab
  setup notes document the self-managed issuer onboarding requirement.

### Fixed
* Reusable binary-wheel projects now normalize cibuildwheel's implicit
  ``auto`` architecture policy to ``auto64``. On 64-bit Windows runners,
  ``auto`` currently expands to both AMD64 and x86, which violates the
  one-native-artifact reusable-wheel contract and breaks x64 artifact
  validation. Explicit project architecture policies remain authoritative.
* GitHub live releases now use the exact ``release`` branch as the production
  entry point, matching GitLab's ``git push <remote> main:release`` release
  contract. Tags are release outputs rather than alternate workflow triggers;
  TestPyPI publishing is manual-only, and successful GitHub releases are
  published rather than left as drafts. Binary release matrices also add the
  native Intel macOS runner alongside Apple Silicon so both macOS wheel
  families are built without changing normal test matrices.
* Workspace version synchronization now accepts an exact dependency pin in
  either direction (root -> member or member -> root), allowing optional
  accelerator distributions to pin the matching pure-Python root release.
* Regenerating project classifiers now drops stale generated Python-version
  classifiers before applying the currently configured support range.
* ``xcookie bump`` now keeps recognized local package-version mirrors in sync
  when they matched before the bump: a package ``__version__`` assignment and
  the Rust ``[package].version`` selected by ``tool.maturin.manifest-path``.
  Deliberately independent versions are left unchanged.
* GitHub Actions PyPy jobs now test the minimal dependency surface instead of
  installing full optional extras. Optional binary/scientific dependencies
  remain covered by CPython full-loose jobs, avoiding unrelated PyPy source
  build failures when third-party wheels are unavailable.
* Legacy requirements-file projects now honor ``typecheck_install_extras``.
* Workspace root CI now passes member source directories and the root package
  to the same resolver invocation. Exact synchronized development versions
  therefore resolve from the checkout even when they do not exist on PyPI.
* Workspace isolation tests now use each member's own ``pyproject.toml`` as the
  pytest configuration, preventing root-only pytest plugins from leaking into
  dependency-free member environments.
* Version bumping now recognizes legacy changelog headings that use two dashes
  before ``Released``.
* GitHub trusted-publisher setup instructions now honor an explicit
  ``github_url`` when a project has a non-GitHub primary repository URL.


## Version 0.5.0 - Released 2026-08-28


## Version 0.4.3 - Released 2026-08-28


## Version 0.4.2 - Released 2026-08-28

### Changed
* Split template inventory, remote resolution, Git URL parsing, and new-repository initialization out of `xcookie.main` while preserving the generator entrypoints.
* Initial changelogs now use the configured package version and an `Unreleased` heading, matching the contract used by `xcookie bump`.
* Package-version inference and `xcookie bump` now share the same static version-source discovery.
* Small generated files now use explicit builder functions instead of the `TemplateApplier.lut` fallback.
* Removed unused generator plumbing for `deploy_gitlab`, the old docs quickstart scratchpad, and inactive TemplateApplier wrappers for disabled templates.
* Added ``xcookie bump`` for package-version maintenance. It supports patch,
  minor, major (plus ``micro`` as a patch alias), and explicit target versions;
  it updates the authoritative static version source, marks the current
  changelog section released, and inserts the next ``Unreleased`` section.
* Secret rotation is now the separate `xcookie rotate-secrets` command instead
  of a side effect of `xcookie generate`.
* Sphinx API refresh is now the separate `xcookie refresh-docs` command instead
  of a post-generation side effect.
* xcookie no longer generates `[tool.uv] exclude-newer` or exposes an
  `uv_exclude_newer` generator option. Existing user-owned `[tool.uv]` settings
  are preserved during regeneration.
* The console entrypoint is now a modal CLI. Existing project generation lives
  under `xcookie generate`, leaving the root command namespace available for
  maintenance subcommands. `python -m xcookie.main`
  remains the direct generator entrypoint for compatibility.
* Require `kwconf>=0.11.0` so modal commands preserve explicit child CLI
  arguments during dispatch.
* Unreleased CPython interpreter test jobs now default to non-blocking failures.
  Projects can
  set `tool.xcookie.ci_prerelease_python_policy` to `allow-failure`, `strict`,
  or `skip` to control that behavior explicitly.

### Fixed
* Generated Sphinx configuration reads `ast.Constant.value`, restoring Python
  3.14 compatibility after removal of the legacy `.s` alias.


## Version 0.4.1 - Released 2026-07-30


## Version 0.4.0 - Released 2026-07-18

### Changed
* Migrated `XCookieConfig` from scriptconfig to kwconf. CLI behavior is
  unchanged (fuzzy hyphens, flags, aliases, autocomplete); kwconf only applies
  string parsers to CLI/env input, so list-valued TOML metadata such as
  multi-author `tool.xcookie.author` now survives config loading intact.

### Fixed
* The generated `release.yml` workflow now only triggers on pushes to the
  default branch, `release*` branches, and tags (plus `workflow_dispatch`).
  Previously an unfiltered `push:` trigger ran its sdist/wheel build jobs on
  every push to every branch even though the deploy jobs were ref-gated and
  would deploy nothing.
* Multi-author repos no longer generate a syntactically invalid `docs/conf.py`
  (and mangled PEP 621 author entries): list-valued author metadata was being
  flattened to its Python repr by the resolved-config round trip and template
  renderers.

### Added
* Added a structured `PatchPlan` staging model with explicit copy, permission, and directory tasks.
* Added tests for staging-plan classification, selective application, search-style generation filters, and template boolean coercion.
* Added `KNOWN_PYPY_VERSIONS` constant enumerating the released PyPy interpreters.
* Restored the legacy `all` convenience extra in pure-pyproject mode so users
  can run `pip install pkg[all]`. It aggregates the runtime-optional extras via
  a multi-file dynamic `optional-dependencies` entry and excludes development
  extras (`tests`, `docs`, `linting`). The loose/strict split remains handled by
  lock-file constraints in CI, so there is intentionally no `all-strict`.

### Fixed
* The generated `pyproject.toml` now keeps a trailing newline and re-emits the
  `[tool.uv] exclude-newer` supply-chain comment that `toml.dumps` would
  otherwise strip.

### Changed
* The default `[tool.uv] exclude-newer` supply-chain guard is now a relative
  `P7D` window (ignore packages published in the last 7 days) instead of a
  hard-coded current date, so the value no longer goes stale. Existing values
  on disk are still preserved, and `uv_exclude_newer=False` disables the guard.
* Auto-selection of `ci_pypy_versions` now locks onto the supported python range
  instead of hardcoding PyPy 3.9. Purepy repos test on the most recent released
  PyPy compatible with the supported python versions (e.g. a `python >= 3.10`
  project now uses PyPy 3.11), and emit no PyPy job when no released PyPy is
  compatible. Explicit `ci_pypy_versions` outside the supported range now warn.
* Refactored staged-file gathering so it returns a side-effect-light plan instead of a pair of nested dictionaries.
* Moved patch-plan rendering and generation-filter matching into testable helper code.
* Cleaned up generated Sphinx configuration defaults to avoid stale theme path, source suffix, static path, and unsupported theme-option warnings.
* Stopped placing both `auto/{mod_name}` and `auto/modules` in the generated docs index to avoid duplicate toctree entries.
* Hardened `TemplateInfo` boolean coercion so strings like `"false"` no longer behave as truthy values.


## Version 0.3.3 - Released 2026-04-12


## Version 0.3.2 - Released 2026-04-09

### Added
* New `ci_extras` configuration option in `pyproject.toml` to specify extra CI test dependencies.
  Supports keys: `loose`, `strict`, `minimal-loose`, `full-loose`, `minimal-strict`, `full-strict`.
  Values are lists of extra package names to add to the corresponding test variant.
  Example: `ci_extras = 'full-loose: [tests-binary]'`

### Changed
* working towards pure pyproject.toml support
* Using ruff as the backend formatter now

## Version 0.3.1 - Released 2025-08-04

### Changed

* Prerelease versions are no longer considered as "max" versions.


## [Version 0.3.0] - 

### Added

* Lots more undocumented stuff while working on making this generally useful

## [Version 0.2.0] - Release 2023-06-23

### Added
* so much stuff

## [Version 0.1.0] - Release 2022-06-14

### Added
* Initial version
