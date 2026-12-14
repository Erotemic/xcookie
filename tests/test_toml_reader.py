"""Regression for formatter-generated dotted multiline CI command arrays."""
from xcookie._toml import loads


FORMATTED = r'''[tool.xcookie]
ci_source_checks.c-linux.commands = [
  """\
  python dev/ci/qualify_native.py --implementation c --output-dir wheelhouse/qualification/c-linux --versions 3.10 \
  3.11 3.12 3.13 3.14\
  """,
]
ci_source_checks.c-linux.artifact_paths = [
  "wheelhouse/qualification/c-linux/native/*.whl",
]
ci_source_checks.rust-linux.commands = [
  """\
  python dev/ci/qualify_native.py --implementation rust --output-dir wheelhouse/qualification/rust-linux --versions \
  3.10 3.11 3.12 3.13 3.14\
  """,
]
ci_source_checks.rust-linux.env.RUSTUP_TOOLCHAIN = "1.100.0"
'''


def test_dotted_multiline_commands():
    policy = loads(FORMATTED)['tool']['xcookie']
    checks = policy['ci_source_checks']
    for key, impl in [('c-linux', 'c'), ('rust-linux', 'rust')]:
        assert checks[key]['commands'] == [
            f'python dev/ci/qualify_native.py --implementation {impl} '
            f'--output-dir wheelhouse/qualification/{key} '
            '--versions 3.10 3.11 3.12 3.13 3.14'
        ]
    assert checks['rust-linux']['env'] == {'RUSTUP_TOOLCHAIN': '1.100.0'}
    assert checks['c-linux']['artifact_paths'] == [
        'wheelhouse/qualification/c-linux/native/*.whl',
    ]
    assert 'commands' not in policy
