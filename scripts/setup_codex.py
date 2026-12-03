#!/usr/bin/env python3
"""One-command, repeatable local Codex + service + daily collection setup."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from codex_integration import codex_binary, codex_readiness, mcp_arguments
from art_collector.config import saved_auto_run, validate_auto_run
from art_collector.scheduler import parse_times


def parser():
    p = argparse.ArgumentParser(description='配置 Codex MCP、技能、常驻服务与每日自动搜集')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--json', action='store_true')
    p.add_argument('--times', default='09:00,21:00')
    p.add_argument('--limit', type=int, default=30)
    p.add_argument('--platforms', default='artstation,pinterest,x_twitter,pixiv,weibo')
    p.add_argument('--skip-service', action='store_true')
    p.add_argument('--skip-schedule', action='store_true')
    return p


def setup(args):
    times = parse_times(args.times)
    ready = codex_readiness(ROOT, probe=not args.dry_run)
    binary = codex_binary()
    data = Path(os.environ.get('REFERENCE_HUB_DATA') or ROOT / 'data').expanduser().resolve()
    config = Path(os.environ.get('REFERENCE_HUB_CONFIG') or ROOT / 'config/ai.json').expanduser().resolve()
    daily = Path(os.environ.get('ART_COLLECTOR_DATA_DIR') or data / 'art_collector').expanduser().resolve()
    prefs = validate_auto_run(platforms=[p.strip() for p in args.platforms.split(',') if p.strip()],
                              limit=args.limit, defaults=saved_auto_run(daily))
    source = ROOT / 'skills/visual-reference-hub/SKILL.md'
    copies = [Path.home() / base / 'skills/visual-reference-hub/SKILL.md' for base in ('.codex', '.agents')]
    commands = []
    if binary:
        commands.append([binary, *mcp_arguments(ROOT)])
    supported = sys.platform in {'darwin', 'win32'}
    if not args.skip_service and supported:
        commands.append([sys.executable, str(ROOT / 'local_service.py'), 'install', '--data', str(data),
                         '--config', str(config), '--art-collector-data', str(daily)])
    if not args.skip_schedule and supported:
        commands.append([sys.executable, '-m', 'art_collector.cli', '--root', str(ROOT / 'art_collector_bundle'),
                         '--data-dir', str(daily), 'install-schedule', '--times', ','.join(times),
                         '--limit', str(prefs['limit']), '--platforms', ','.join(prefs['platforms'])])
    notes = [ready['detail']]
    if not supported:
        notes.append('Linux 可使用 MCP；请自行配置后台服务和 cron。')
    result = {'dry_run': args.dry_run, 'codex_cli': ready, 'commands': commands,
              'skill_copies': [str(p) for p in copies], 'schedule': {'times': times, **prefs}, 'notes': notes}
    if args.dry_run:
        return result
    if source.is_symlink() or not source.is_file():
        raise ValueError('项目技能文件缺失或不是普通文件')
    for destination in copies:
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError('技能目标必须是普通文件')
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.resolve() != source.resolve():
            shutil.copyfile(source, destination)
    if not args.skip_service and supported:
        data.mkdir(parents=True, exist_ok=True)
    for command in commands:
        if sys.platform == 'win32':
            # Windows can implicitly use cmd.exe for npm's codex.cmd shim.
            # Never let shell syntax reach that shim, even with shell=False.
            from local_service import safe_cmd
            for part in command:
                safe_cmd(part)
        process = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=180,
                                 **({'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)} if sys.platform == 'win32' else {}))
        if process.returncode:
            raise RuntimeError('配置步骤未完成：' + ('Codex MCP' if command[0] == binary else '后台服务' if 'install' in command else '每日定时') + '；请检查安装和登录状态。')
    result['configured'] = True
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        value = setup(args)
        if args.json:
            print(json.dumps(value, ensure_ascii=False, indent=2))
        else:
            print('配置预览（未修改系统）' if args.dry_run else '配置已完成，请打开 http://127.0.0.1:8766/')
            for note in value['notes']:
                print(note)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # Commands and child output never enter errors, to protect inherited credentials.
        error = '配置未完成，请检查 Codex 登录、Python 环境、路径与系统任务权限。'
        print(json.dumps({'error': error}, ensure_ascii=False) if args.json else error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
