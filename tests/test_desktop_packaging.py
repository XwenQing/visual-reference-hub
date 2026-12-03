import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def builder():
    spec = importlib.util.spec_from_file_location('desktop_builder', ROOT / 'scripts/build_desktop.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_payload_uses_exact_source_allowlist_and_excludes_private_state(tmp_path):
    build = builder()
    manifest = build.stage_application(tmp_path / '安装 空格')
    paths = set(manifest)
    staged = {str(path.relative_to(ROOT)) for directory in build.STAGE_DIRS
              for path in (ROOT / directory).rglob('*') if path.is_file()
              and not any(part in {'__pycache__', 'state', 'staging', 'pending'} for part in path.relative_to(ROOT / directory).parts)
              and path.suffix != '.pyc'}
    assert paths == staged | set(build.SOURCES) | {'static/' + name for name in build.STATIC} | {'安装与MCP说明.md'}
    assert all(len(value) == 64 for value in manifest.values())
    assert not any(part in {'config', 'data', 'exports', '.venv', 'HANDOFF.md'}
                   for name in paths for part in Path(name).parts[:1])
    assert not any(part in {'__pycache__', 'state', 'staging', 'pending'}
                   for name in paths for part in Path(name).parts)
    assert not any(name.endswith('.backup') for name in paths)
    for path in (tmp_path / '安装 空格').rglob('*.py'):
        compile(path.read_text(encoding='utf-8'), str(path), 'exec')


def test_native_locks_pin_runtime_and_platform_specific_dependencies():
    pins = json.loads((ROOT / 'desktop_installers/runtime-sha256.json').read_text())
    assert set(pins) == {'macos-arm64', 'macos-x64', 'windows-x64'}
    assert all(len(value) == 64 for value in pins.values())
    for target in pins:
        content = (ROOT / f'desktop_installers/requirements-{target}.txt').read_text()
        assert 'mcp==1.30.0' in content
        assert 'tzdata==' in content
        assert '--hash=sha256:' in content
        assert ('pywin32==' in content) == target.startswith('windows')


def test_staged_directories_ignore_runtime_state_and_hash_every_file(tmp_path, monkeypatch):
    build = builder()
    source = tmp_path / 'source'
    source.mkdir()
    for name in build.SOURCES:
        (source / name).write_text('# isolated payload\n')
    (source / 'static').mkdir()
    for name in build.STATIC:
        (source / 'static' / name).write_text('isolated asset')
    (source / 'docs').mkdir()
    (source / 'docs/DESKTOP_INSTALLATION.md').write_text('instructions')
    for directory in build.STAGE_DIRS:
        root = source / directory
        root.mkdir()
        (root / 'keep.json').write_text('{}')
        for private in ('__pycache__', 'state', 'staging', 'pending'):
            (root / private).mkdir()
            (root / private / 'private.json').write_text('must not ship')
        (root / 'module.pyc').write_bytes(b'must not ship')
    monkeypatch.setattr(build, 'ROOT', source)
    destination = tmp_path / 'payload'
    manifest = build.stage_application(destination)
    assert set(manifest) == (set(build.SOURCES) | {'static/' + name for name in build.STATIC}
                             | {name + '/keep.json' for name in build.STAGE_DIRS}
                             | {'安装与MCP说明.md'})
    assert all(build.digest(destination / name) == digest for name, digest in manifest.items())


def test_windows_nsis_script_uses_windows_path_separator_for_payload():
    script = (ROOT / 'desktop_installers/windows.nsi').read_text(encoding='utf-8')
    assert r'File /r "${PAYLOAD}\*"' in script
    assert 'File /r "${PAYLOAD}/*"' not in script


def test_build_windows_passes_utf8_inputcharset_to_makensis(tmp_path, monkeypatch):
    build = builder()
    captured = {}

    def fake_run(command, **kwargs):
        captured['command'] = [str(part) for part in command]

    monkeypatch.setattr(build, 'run', fake_run)
    build.build_windows(tmp_path / 'stage', tmp_path / 'dist', '/usr/bin/makensis')
    cmd = captured['command']
    assert '-INPUTCHARSET' in cmd
    idx = cmd.index('-INPUTCHARSET')
    assert cmd[idx + 1] == 'UTF8'
    assert idx < len(cmd) - 1
