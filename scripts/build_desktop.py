#!/usr/bin/env python3
"""Assemble relocatable, allowlisted desktop payloads and native installers.

Requires uv. macOS packaging additionally needs Xcode command line tools;
Windows installers require makensis (can run on macOS/Linux).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.19.0'
PYTHON_VERSION = '3.12.13'
PYTHON_RELEASE = '20260807'
SOURCES = (
    'art_collector_routes.py', 'app.py', 'ai_engine.py', 'api_settings.py', 'batch_collectors.py', 'collectors.py',
    'desktop.py', 'eagle_bridge.py', 'eagle_collections.py', 'file_lock.py', 'local_service.py', 'codex_integration.py',
    'huaban_browser.py', 'idea_optimizer.py', 'idea_routes.py', 'image_features.py',
    'model_api.py', 'model_catalog.py', 'pixiv_collector.py', 'precision_search.py',
    'process_utils.py', 'reference_cli.py', 'reference_mcp.py', 'source_discovery.py', 'social_collectors.py',
)
STATIC = ('app.js', 'index.html', 'style.css')
STAGE_DIRS = ('art_collector', 'art_collector_bundle')
TARGETS = {
    'macos-arm64': ('aarch64-apple-darwin', 'aarch64-apple-darwin'),
    'macos-x64': ('x86_64-apple-darwin', 'x86_64-apple-darwin'),
    'windows-x64': ('x86_64-pc-windows-msvc', 'x86_64-pc-windows-msvc'),
}


def run(command, **kwargs):
    print('+ ' + ' '.join(str(part) for part in command), flush=True)
    subprocess.run([str(part) for part in command], check=True, **kwargs)


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stage_application(destination: Path) -> dict[str, str]:
    destination.mkdir(parents=True, exist_ok=True)
    for name in SOURCES:
        shutil.copy2(ROOT / name, destination / name)
    (destination / 'static').mkdir(exist_ok=True)
    for name in STATIC:
        shutil.copy2(ROOT / 'static' / name, destination / 'static' / name)
    for name in STAGE_DIRS:
        shutil.copytree(ROOT / name, destination / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'state', 'staging', 'pending'))
    shutil.copy2(ROOT / 'docs/DESKTOP_INSTALLATION.md', destination / '安装与MCP说明.md')
    return {str(path.relative_to(destination)): digest(path)
            for path in sorted(destination.rglob('*')) if path.is_file()}


def get_runtime(target: str, cache: Path) -> tuple[Path, dict]:
    triple = TARGETS[target][0]
    name = f'cpython-{PYTHON_VERSION}+{PYTHON_RELEASE}-{triple}-install_only_stripped.tar.gz'
    url = f'https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{name.replace("+", "%2B")}'
    archive = cache / name
    cache.mkdir(parents=True, exist_ok=True)
    if not archive.exists():
        temporary = archive.with_suffix('.download')
        print('Downloading ' + url, flush=True)
        with urllib.request.urlopen(url, timeout=120) as response, temporary.open('wb') as output:
            shutil.copyfileobj(response, output)
        temporary.replace(archive)
    checksum = digest(archive)
    pins_path = ROOT / 'desktop_installers/runtime-sha256.json'
    pins = json.loads(pins_path.read_text(encoding='utf-8'))
    if pins[target] != checksum:
        raise RuntimeError('Runtime SHA-256 mismatch for ' + target)
    return archive, {'python': PYTHON_VERSION, 'url': url, 'sha256': checksum}


def assemble_payload(target: str, destination: Path, cache: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    source_hashes = stage_application(destination / 'app')
    archive, runtime_info = get_runtime(target, cache)
    with tarfile.open(archive) as packed:
        packed.extractall(destination / '_runtime', filter='data')
    (destination / '_runtime/python').rename(destination / 'runtime')
    (destination / '_runtime').rmdir()
    if target.startswith('macos'):
        site = destination / 'runtime/lib/python3.12/site-packages'
    else:
        site = destination / 'runtime/Lib/site-packages'
    requirement = ROOT / f'desktop_installers/requirements-{target}.txt'
    if not requirement.exists():
        raise RuntimeError('Generate the platform dependency lock before building: ' + str(requirement))
    environment = {**os.environ, 'MACOSX_DEPLOYMENT_TARGET': '13.0'}
    run(['uv', 'pip', 'install', '--python-version', '3.12', '--python-platform', TARGETS[target][1],
         '--target', site, '--only-binary', ':all:', '--link-mode', 'copy',
         '--require-hashes', '-r', requirement], env=environment)
    # Installed entry point scripts contain build-machine paths; our launchers use
    # python -m / explicit files and do not need any of those scripts.
    for extra in (site / 'bin', site / 'Scripts'):
        if extra.exists():
            shutil.rmtree(extra)
    for extra in (destination / 'runtime/bin', destination / 'runtime/Scripts'):
        if extra.is_dir():
            for file in extra.iterdir():
                if file.name.startswith(('pip', 'idle', 'pydoc', '2to3')):
                    file.unlink()
    for extra in destination.rglob('__pycache__'):
        shutil.rmtree(extra)
    (destination / 'build-info.json').write_text(json.dumps({
        'application': 'visual-reference-hub', 'version': VERSION, 'target': target,
        'runtime': runtime_info, 'source_sha256': source_hashes,
        'dependency_lock_sha256': digest(requirement),
        'source_snapshot_sha256': hashlib.sha256(json.dumps(source_hashes, sort_keys=True).encode()).hexdigest(),
    }, ensure_ascii=False, indent=2), encoding='utf-8')


def build_macos(target: str, stage: Path, output: Path) -> Path:
    if os.uname().sysname != 'Darwin':
        raise RuntimeError('DMG creation must run on macOS')
    volume = stage / 'volume'
    if volume.exists():
        shutil.rmtree(volume)
    application = volume / '参考图工作台.app'
    resources = application / 'Contents/Resources'
    shutil.copytree(stage / 'payload', resources, symlinks=True)
    binary = application / 'Contents/MacOS/ReferenceDesk'
    binary.parent.mkdir(parents=True)
    binary.write_text('#!/bin/sh\nset -eu\n'
        'DESK_RESOURCES=$(CDPATH= cd -- "$(dirname -- "$0")/../Resources" && pwd)\n'
        'unset PYTHONHOME PYTHONPATH\nexport PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1\n'
        'exec "$DESK_RESOURCES/runtime/bin/python3.12" -B -X utf8 "$DESK_RESOURCES/app/desktop.py" "$@"\n', encoding='utf-8')
    binary.chmod(0o755)
    with (application / 'Contents/Info.plist').open('wb') as stream:
        plistlib.dump({'CFBundleName': '参考图工作台', 'CFBundleDisplayName': '参考图工作台',
            'CFBundleIdentifier': 'com.visualreferencehub.desktop', 'CFBundleExecutable': 'ReferenceDesk',
            'CFBundlePackageType': 'APPL', 'CFBundleShortVersionString': VERSION,
            'CFBundleVersion': VERSION, 'LSMinimumSystemVersion': '13.0', 'LSUIElement': True,
            'NSHighResolutionCapable': True}, stream)
    (volume / 'Applications').symlink_to('/Applications')
    shutil.copy2(ROOT / 'docs/DESKTOP_INSTALLATION.md', volume / '安装与MCP说明.md')
    # Re-sign Mach-O dependencies after relocation; ad-hoc signing is not notarization.
    for path in sorted(resources.rglob('*')):
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as stream:
                magic = stream.read(4)
            if magic in {b'\xcf\xfa\xed\xfe', b'\xfe\xed\xfa\xcf', b'\xca\xfe\xba\xbe'}:
                run(['codesign', '--force', '--sign', '-', path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    run(['codesign', '--force', '--deep', '--sign', '-', application])
    run(['codesign', '--verify', '--deep', '--strict', application])
    artifact = output / f'ReferenceDesk-{VERSION}-{target}.dmg'
    run(['hdiutil', 'create', '-volname', '参考图工作台', '-srcfolder', volume,
         '-format', 'UDZO', '-ov', artifact])
    return artifact


def build_windows(stage: Path, output: Path, makensis: str) -> Path:
    artifact = output / f'ReferenceDesk-{VERSION}-windows-x64-setup.exe'
    environment = dict(os.environ)
    compiler = Path(makensis).resolve()
    if (compiler.parent / 'Stubs').is_dir():
        environment['NSISDIR'] = str(compiler.parent)
    run([makensis, '-V2', '-NOCD', '-INPUTCHARSET', 'UTF8', f'-DPAYLOAD={stage / "payload"}',
         f'-DOUTPUT={artifact}', f'-DAPP_VERSION={VERSION}', ROOT / 'desktop_installers/windows.nsi'], env=environment)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target', required=True, choices=TARGETS)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist')
    parser.add_argument('--makensis', default=shutil.which('makensis'))
    parser.add_argument('--stage-only', action='store_true')
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    stage = ROOT / 'build/desktop' / args.target
    stage.mkdir(parents=True, exist_ok=True)
    assemble_payload(args.target, stage / 'payload', ROOT / 'build/runtime-cache')
    if args.stage_only:
        return
    if args.target.startswith('macos'):
        artifact = build_macos(args.target, stage, output)
    else:
        if not args.makensis:
            parser.error('Windows installer creation requires --makensis PATH')
        artifact = build_windows(stage, output, args.makensis)
    checksum_path = output / (artifact.name + '.sha256')
    checksum_path.write_text(digest(artifact) + '  ' + artifact.name + '\n', encoding='utf-8')
    shutil.copy2(stage / 'payload/build-info.json', output / (artifact.stem + '.build-info.json'))
    print('Built ' + str(artifact), flush=True)


if __name__ == '__main__':
    main()
