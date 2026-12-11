"""Opt-in wheel routing must fail closed before publication."""
import subprocess
import sys
import zipfile

import pytest

from xcookie.builders.ci_plan import load_ci_artifacts
from xcookie.builders.github_actions import optional_wheel_merge_script


def declaration(**overrides):
    item = dict(build_command='build-and-qualify', artifact_paths=['dist/*'],
                release=True, release_paths=['dist/*.whl'], publish_wheels=True)
    item.update(overrides)
    return {'tags': ['github', 'purepy'], 'ci_artifacts': {'rust': item}}


def test_publish_wheels_explicit():
    artifact, = load_ci_artifacts(declaration())
    assert artifact.publish_wheels and artifact.release
    artifact, = load_ci_artifacts(declaration(publish_wheels=False))
    assert not artifact.publish_wheels


@pytest.mark.parametrize('overrides', [dict(release=False), dict(release_paths=[]),
    dict(release_paths=['dist/*.txt']), dict(publish_wheels='true')])
def test_publish_wheels_rejects_ambiguous_declarations(overrides):
    with pytest.raises(ValueError, match='publish_wheels'):
        load_ci_artifacts(declaration(**overrides))


@pytest.mark.parametrize('tags', [['gitlab', 'purepy'], ['github', 'binpy']])
def test_publish_wheels_rejects_other_pipelines(tags):
    config = declaration()
    config['tags'] = tags
    with pytest.raises(ValueError, match='publish_wheels'):
        load_ci_artifacts(config)


def make_wheel(folder, name='demo', version='1.0', tag='cp310-abi3-manylinux_2_28_x86_64',
               pure=False, metadata_name=None, metadata_version=None, wheel_tag=None):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{name}-{version}-{tag}.whl'
    with zipfile.ZipFile(path, 'w') as zf:
        prefix = f'{name}-{version}.dist-info/'
        zf.writestr(prefix + 'METADATA', f'Name: {metadata_name or name}\nVersion: {metadata_version or version}\n')
        zf.writestr(prefix + 'WHEEL', f'Root-Is-Purelib: {str(pure).lower()}\nTag: {wheel_tag or tag}\n')
    return path


def execute_merge(root, keys):
    script = optional_wheel_merge_script(keys)
    # Test the exact generated Python payload without requiring Bash on Windows.
    assert script.startswith("python - <<'PY'\n") and script.endswith('\nPY')
    return subprocess.run([sys.executable, '-c', script.split('\n', 1)[1].rsplit('\n', 1)[0]],
                          cwd=root, capture_output=True, text=True)


def test_valid_optional_wheels(tmp_path):
    pure = make_wheel(tmp_path / 'wheelhouse', tag='py3-none-any', pure=True)
    linux = make_wheel(tmp_path / 'optional_wheels' / 'linux' / 'nested')
    win = make_wheel(tmp_path / 'optional_wheels' / 'win', tag='cp310-abi3-win_amd64')
    result = execute_merge(tmp_path, ['linux', 'win'])
    assert result.returncode == 0, result.stderr
    for path in [linux, win]:
        assert (pure.parent / path.name).read_bytes() == path.read_bytes()


@pytest.mark.parametrize('failure', ['missing', 'duplicate', 'wrong-name', 'wrong-version',
    'raw-linux', 'pure', 'wrong-tag', 'wrong-metadata', 'extra-file'])
def test_merge_rejects_invalid_artifacts_atomically(tmp_path, failure):
    pure = make_wheel(tmp_path / 'wheelhouse', tag='py3-none-any', pure=True)
    make_wheel(tmp_path / 'optional_wheels' / 'valid')
    invalid = tmp_path / 'optional_wheels' / 'invalid'
    if failure == 'duplicate':
        make_wheel(invalid)
    elif failure == 'wrong-name':
        make_wheel(invalid, name='other')
    elif failure == 'wrong-version':
        make_wheel(invalid, version='2.0')
    elif failure == 'raw-linux':
        make_wheel(invalid, tag='cp310-abi3-linux_x86_64')
    elif failure == 'pure':
        make_wheel(invalid, tag='py3-none-any', pure=True)
    elif failure == 'wrong-tag':
        make_wheel(invalid, wheel_tag='cp310-abi3-win_amd64')
    elif failure == 'wrong-metadata':
        make_wheel(invalid, metadata_version='2.0')
    elif failure == 'extra-file':
        make_wheel(invalid, tag='cp310-abi3-win_amd64')
        (invalid / 'log.txt').write_text('not a wheel')
    result = execute_merge(tmp_path, ['valid', 'invalid'])
    assert result.returncode != 0
    assert list(pure.parent.iterdir()) == [pure]
