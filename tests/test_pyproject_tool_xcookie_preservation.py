import toml


def test_pyproject_regen_does_not_write_inferred_tool_xcookie_defaults(
    tmp_path,
):
    """Self-regeneration should not persist resolver defaults as config."""
    from xcookie.main import TemplateApplier, XCookieConfig

    repodir = tmp_path / 'demo'
    pkgdir = repodir / 'demo_mod'
    pkgdir.mkdir(parents=True)
    (pkgdir / '__init__.py').write_text("__version__ = '2.0.0'\n")
    (repodir / 'pyproject.toml').write_text(
        toml.dumps(
            {
                'tool': {
                    'xcookie': {
                        'tags': ['github', 'purepy'],
                        'mod_name': 'demo_mod',
                        'repo_name': 'demo_mod',
                        'author': 'Existing Author',
                        'author_email': 'author@example.com',
                        'url': 'https://github.com/example/demo_mod',
                        'description': 'Demo module',
                        'min_python': '3.10',
                        'typed': True,
                    }
                }
            }
        )
    )

    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=repodir,
        interactive=False,
        init_new_remotes=False,
        use_vcs=False,
        use_setup_py=False,
        use_pyproject_requirements=False,
    )

    applier = TemplateApplier(config)
    applier.setup()

    pyproject_data = toml.loads(
        (applier.staging_dpath / 'pyproject.toml').read_text()
    )
    xcookie_block = pyproject_data['tool']['xcookie']

    assert xcookie_block['use_setup_py'] is False
    assert xcookie_block['use_pyproject_requirements'] is False
    assert xcookie_block['tags'] == ['github', 'purepy']
    assert xcookie_block['mod_name'] == 'demo_mod'

    # These values are all resolvable defaults.  Writing them creates noisy
    # self-update diffs and, for version, can conflict with PEP 621 dynamic
    # version metadata.
    assert 'version' not in xcookie_block
    assert 'pkg_name' not in xcookie_block
    assert 'rel_mod_parent_dpath' not in xcookie_block
    assert 'os' not in xcookie_block
    assert 'license' not in xcookie_block
    assert 'dev_status' not in xcookie_block
    assert 'remote_host' not in xcookie_block
    assert 'remote_group' not in xcookie_block
    assert 'ci_prerelease_python_policy' not in xcookie_block


def test_pyproject_regen_preserves_explicit_tool_xcookie_values(tmp_path):
    """Existing explicit tool.xcookie values should survive regeneration."""
    from xcookie.main import TemplateApplier, XCookieConfig

    repodir = tmp_path / 'demo'
    pkgdir = repodir / 'src' / 'demo_mod'
    pkgdir.mkdir(parents=True)
    (pkgdir / '__init__.py').write_text("__version__ = '2.0.0'\n")
    (repodir / 'pyproject.toml').write_text(
        toml.dumps(
            {
                'tool': {
                    'xcookie': {
                        'tags': ['github', 'purepy'],
                        'mod_name': 'demo_mod',
                        'repo_name': 'demo_repo',
                        'pkg_name': 'demo-pkg',
                        'rel_mod_parent_dpath': 'src',
                        'os': ['linux'],
                        'version': '2.0.0',
                        'license': 'Apache-2.0',
                        'dev_status': 'beta',
                        'remote_host': 'github.com',
                        'remote_group': 'example',
                        'github_url': 'https://github.com/example/demo_repo',
                        'typecheck_extra_paths': [
                            'tests/typecheck_consumer.py'
                        ],
                        'ci_prerelease_python_policy': 'strict',
                        'entry_points': {
                            'console_scripts': [
                                'demo=demo_mod.__main__:main',
                            ]
                        },
                    }
                }
            }
        )
    )

    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=repodir,
        interactive=False,
        init_new_remotes=False,
        use_vcs=False,
        use_setup_py=False,
        use_pyproject_requirements=False,
    )

    applier = TemplateApplier(config)
    applier.setup()

    pyproject_data = toml.loads(
        (applier.staging_dpath / 'pyproject.toml').read_text()
    )
    xcookie_block = pyproject_data['tool']['xcookie']

    assert xcookie_block['pkg_name'] == 'demo-pkg'
    assert xcookie_block['rel_mod_parent_dpath'] == 'src'
    assert xcookie_block['os'] == ['linux']
    assert xcookie_block['version'] == '2.0.0'
    assert xcookie_block['license'] == 'Apache-2.0'
    assert xcookie_block['dev_status'] == 'beta'
    assert xcookie_block['remote_host'] == 'github.com'
    assert xcookie_block['remote_group'] == 'example'
    assert xcookie_block['github_url'] == 'https://github.com/example/demo_repo'
    assert xcookie_block['typecheck_extra_paths'] == [
        'tests/typecheck_consumer.py'
    ]
    assert xcookie_block['ci_prerelease_python_policy'] == 'strict'
    assert xcookie_block['entry_points']['console_scripts'] == [
        'demo=demo_mod.__main__:main',
    ]


def test_pyproject_writes_nondefault_prerelease_policy(tmp_path):
    import toml

    from xcookie.main import TemplateApplier, XCookieConfig

    repodir = tmp_path / 'demo'
    pkgdir = repodir / 'demo_mod'
    pkgdir.mkdir(parents=True)
    (pkgdir / '__init__.py').write_text("__version__ = '2.0.0'\n")
    (repodir / 'pyproject.toml').write_text(
        toml.dumps(
            {
                'tool': {
                    'xcookie': {
                        'tags': ['github', 'purepy'],
                        'mod_name': 'demo_mod',
                        'repo_name': 'demo_mod',
                        'author': 'Existing Author',
                        'author_email': 'author@example.com',
                        'url': 'https://github.com/example/demo_mod',
                        'description': 'Demo module',
                        'min_python': '3.10',
                    }
                }
            }
        )
    )

    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=repodir,
        interactive=False,
        init_new_remotes=False,
        use_vcs=False,
        use_setup_py=False,
        use_pyproject_requirements=False,
        ci_prerelease_python_policy='skip',
    )
    applier = TemplateApplier(config)
    applier.setup()
    pyproject_data = toml.loads(
        (applier.staging_dpath / 'pyproject.toml').read_text()
    )
    assert (
        pyproject_data['tool']['xcookie']['ci_prerelease_python_policy']
        == 'skip'
    )


def test_invalid_prerelease_python_policy_is_rejected(tmp_path):
    import pytest

    from xcookie.main import XCookieConfig

    with pytest.raises(ValueError, match='ci_prerelease_python_policy'):
        XCookieConfig(
            repodir=tmp_path,
            repo_name='demo_pkg',
            mod_name='demo_pkg',
            tags=['github', 'purepy'],
            interactive=False,
            ci_prerelease_python_policy='maybe',
        )


def test_pyproject_regen_preserves_equivalent_os_spelling(tmp_path):
    from xcookie.main import TemplateApplier, XCookieConfig

    repodir = tmp_path / 'demo'
    pkgdir = repodir / 'demo_mod'
    pkgdir.mkdir(parents=True)
    (pkgdir / '__init__.py').write_text("__version__ = '2.0.0'\n")
    original_os = ['linux', 'windows', 'osx']
    (repodir / 'pyproject.toml').write_text(
        toml.dumps(
            {
                'tool': {
                    'xcookie': {
                        'tags': ['github', 'purepy'],
                        'mod_name': 'demo_mod',
                        'repo_name': 'demo_mod',
                        'author': 'Existing Author',
                        'author_email': 'author@example.com',
                        'url': 'https://github.com/example/demo_mod',
                        'description': 'Demo module',
                        'min_python': '3.10',
                        'os': original_os,
                    }
                }
            }
        )
    )

    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=repodir,
        interactive=False,
        init_new_remotes=False,
        use_vcs=False,
        use_setup_py=False,
        use_pyproject_requirements=False,
    )
    applier = TemplateApplier(config)
    applier.setup()
    pyproject_data = toml.loads(
        (applier.staging_dpath / 'pyproject.toml').read_text()
    )

    assert pyproject_data['tool']['xcookie']['os'] == original_os


def test_pyproject_preserves_workspace_and_typecheck_settings(tmp_path):
    from xcookie.main import TemplateApplier, XCookieConfig

    repodir = tmp_path / 'demo'
    pkgdir = repodir / 'demo_mod'
    pkgdir.mkdir(parents=True)
    (pkgdir / '__init__.py').write_text("__version__ = '2.0.0'\n")
    (repodir / 'pyproject.toml').write_text(
        toml.dumps(
            {
                'project': {
                    'name': 'demo-mod',
                    'dynamic': ['version'],
                    'dependencies': ['demo-theory==2.0.0'],
                },
                'tool': {
                    'xcookie': {
                        'tags': ['github', 'purepy'],
                        'mod_name': 'demo_mod',
                        'repo_name': 'demo_mod',
                        'min_python': '3.11',
                        'typecheck_tools': ['pyrefly', 'ty'],
                        'typecheck_install_extras': ['tests', 'helm'],
                        'typecheck_python_versions': ['3.11', '3.14'],
                        'workspace_members': ['packages/demo-theory'],
                        'workspace_sync_versions': True,
                    }
                }
            }
        )
    )
    member = repodir / 'packages' / 'demo-theory'
    (member / 'src' / 'demo_theory').mkdir(parents=True)
    (member / 'src' / 'demo_theory' / '__init__.py').write_text(
        "__version__ = '2.0.0'\n"
    )
    (member / 'pyproject.toml').write_text(
        '''
[project]
name = "demo-theory"
version = "2.0.0"
'''.lstrip()
    )

    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=repodir,
        interactive=False,
        init_new_remotes=False,
        use_vcs=False,
        use_setup_py=False,
        use_pyproject_requirements=False,
    )
    config['version'] = '2.0.0'
    applier = TemplateApplier(config)
    applier.setup()
    data = toml.loads((applier.staging_dpath / 'pyproject.toml').read_text())
    block = data['tool']['xcookie']
    assert block['typecheck_tools'] == ['pyrefly', 'ty']
    assert block['typecheck_install_extras'] == ['tests', 'helm']
    assert block['typecheck_python_versions'] == ['3.11', '3.14']
    assert block['workspace_members'] == ['packages/demo-theory']
    assert block['workspace_sync_versions'] is True


def test_typecheck_settings_persist_only_when_explicit(tmp_path):
    from xcookie.builders.pyproject import _build_xcookie_tool_config
    from xcookie.main import TemplateApplier, XCookieConfig

    config = XCookieConfig(
        repodir=tmp_path,
        tags=['github', 'purepy'],
        interactive=False,
    )
    applier = TemplateApplier(config)
    default = _build_xcookie_tool_config(applier, {})
    assert 'typecheck_tools' not in default
    assert 'typecheck_install_extras' not in default
    assert 'typecheck_python_versions' not in default
    config['typecheck_tools'] = []
    config['typecheck_install_extras'] = ['tests']
    config['typecheck_python_versions'] = ['3.10', '3.14']
    explicit = _build_xcookie_tool_config(applier, {})
    assert explicit['typecheck_tools'] == []
    assert explicit['typecheck_install_extras'] == ['tests']
    assert explicit['typecheck_python_versions'] == ['3.10', '3.14']


def test_typecheck_tools_and_pyrefly_settings_roundtrip(tmp_path):
    from xcookie.main import TemplateApplier, XCookieConfig

    (tmp_path / 'pyproject.toml').write_text(
        '''
[tool.xcookie]
mod_name = "demo_pkg"
repo_name = "demo_pkg"
tags = ["github", "purepy"]
typecheck_tools = ["pyrefly", "ty"]

[tool.pyrefly]
project-includes = ["demo_pkg"]
python-version = "3.10"

[tool.pyrefly.errors]
bad-return = "warn"
'''.lstrip()
    )
    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=0,
        repodir=tmp_path,
        interactive=False,
        use_vcs=False,
        use_setup_py=False,
    )
    applier = TemplateApplier(config)
    applier._presetup()
    original = toml.loads((tmp_path / 'pyproject.toml').read_text())
    generated = toml.loads(applier.build_pyproject())
    assert generated['tool']['xcookie']['typecheck_tools'] == ['pyrefly', 'ty']
    assert generated['tool']['pyrefly'] == original['tool']['pyrefly']

    # CLI overrides must also persist the empty list, rather than fall back
    # to the legacy default on the next generation.
    config = XCookieConfig.load_from_cli_and_pyproject(
        argv=['--typecheck_tools'],
        repodir=tmp_path,
        interactive=False,
        use_vcs=False,
        use_setup_py=False,
    )
    applier = TemplateApplier(config)
    applier._presetup()
    generated = toml.loads(applier.build_pyproject())
    assert generated['tool']['xcookie']['typecheck_tools'] == []
