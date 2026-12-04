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
    p.add_argument('--limit', type=int, default=12)
    p.add_argument('--only', choices=['background_service', 'mcp', 'daily_task', 'skills'])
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
    skill_names = ('visual-reference-hub', 'visual-reference-hub-auth')
    skill_pairs = [
        (ROOT / 'skills' / name / 'SKILL.md', Path.home() / base / 'skills' / name / 'SKILL.md')
        for name in skill_names
        for base in ('.codex', '.agents')
    ]
    copies = [destination for _, destination in skill_pairs]
    commands = []
    only = args.only
    selected = lambda key: only is None or only == key
    stages = [
        {'id': 'app', 'state': 'ok', 'detail': '应用目录和配置可读取', 'error_code': None, 'next_action': None},
        {'id': 'dependencies', 'state': 'ok' if sys.executable else 'failed', 'detail': 'Python 运行环境已就绪', 'error_code': None, 'next_action': None},
    ]
    if binary and selected('mcp'):
        commands.append(([binary, *mcp_arguments(ROOT)], 'mcp'))
    supported = sys.platform in {'darwin', 'win32'}
    if not args.skip_service and supported:
        if selected('background_service'):
            commands.append(([sys.executable, str(ROOT / 'local_service.py'), 'install', '--data', str(data),
                             '--config', str(config), '--art-collector-data', str(daily)], 'background_service'))
    if not args.skip_schedule and supported:
        if selected('daily_task'):
            commands.append(([sys.executable, '-m', 'art_collector.cli', '--root', str(ROOT / 'art_collector_bundle'),
                             '--data-dir', str(daily), 'install-schedule', '--times', ','.join(times),
                             '--limit', str(prefs['limit']), '--platforms', ','.join(prefs['platforms'])], 'daily_task'))
    notes = [ready['detail']]
    if not supported:
        notes.append('Linux 可使用 MCP；请自行配置后台服务和 cron。')
    result = {'dry_run': args.dry_run, 'codex_cli': ready, 'commands': [c for c, _ in commands],
              'skill_copies': [str(p) for p in copies], 'schedule': {'times': times, **prefs}, 'notes': notes}
    stage_defaults = {'background_service': args.skip_service or not supported,
                      'daily_task': args.skip_schedule or not supported,
                      'mcp': not bool(binary)}
    stages.extend([{'id': key, 'state': 'skipped' if stage_defaults[key] or not selected(key) else 'unknown',
                    'detail': '未选择或当前系统不支持' if stage_defaults[key] or not selected(key) else '等待执行',
                    'error_code': None, 'next_action': None}
                   for key in ('background_service', 'mcp', 'daily_task')])
    result['stages'] = stages
    if args.dry_run:
        return result
    if selected('background_service') and not args.skip_service and supported:
        data.mkdir(parents=True, exist_ok=True)
    stage_map = {s['id']: s for s in stages}
    if selected('skills'):
      try:
        for source, destination in skill_pairs:
            if source.is_symlink() or not source.is_file():
                raise ValueError('项目技能文件缺失或不是普通文件')
            if destination.is_symlink() or (destination.exists() and not destination.is_file()):
                raise ValueError('技能目标必须是普通文件')
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.resolve() != source.resolve():
                shutil.copyfile(source, destination)
        stages.append({'id':'skills','state':'ok','detail':'技能已同步','error_code':None,'next_action':None})
      except (OSError, ValueError):
        stages.append({'id':'skills','state':'failed','detail':'技能同步未完成','error_code':'setup_step_failed','next_action':'检查目标路径权限后重试'})
    for command, stage_id in commands:
        try:
            if sys.platform == 'win32':
                from local_service import safe_cmd
                for part in command:
                    safe_cmd(part)
            process = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=180,
                                     **({'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)} if sys.platform == 'win32' else {}))
            failed = process.returncode != 0
        except (OSError, ValueError, subprocess.SubprocessError):
            failed = True
        if failed:
            stage_map[stage_id].update(state='failed', error_code='setup_step_failed', detail='该配置步骤未完成', next_action='检查系统权限与登录状态后重试')
            result['configured'] = False
            break
        stage_map[stage_id].update(state='ok', detail='配置步骤已完成')
    result['configured'] = not any(s.get('state') == 'failed' for s in stages)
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
        return 0 if value.get('configured', True) else 1
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        # Commands and child output never enter errors, to protect inherited credentials.
        error = '配置未完成，请检查 Codex 登录、Python 环境、路径与系统任务权限。'
        print(json.dumps({'error': error, 'stages': getattr(locals().get('value', {}), 'get', lambda *_: [])('stages', [])}, ensure_ascii=False) if args.json else error, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
