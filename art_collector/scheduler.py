from __future__ import annotations
import json
import os
import plistlib
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
try:
    import yaml
except ImportError:
    yaml = None
from .storage import atomic_text
from .config import saved_auto_run, validate_auto_run

LABEL = "local.artcollector.daily"


def parse_times(times):
    values = times.split(",") if isinstance(times, str) else list(times)
    values = [t.strip() for t in values]
    if not values or any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in values):
        raise ValueError("Times must be HH:MM,HH:MM (24-hour)")
    if len(set(values)) != len(values):
        raise ValueError("Duplicate run times")
    return sorted(values)


def schedule(config_path, times, os_name="auto", dry_run=False, output_dir=None, data_dir=None, root=None, executable=None, runner=None, platforms=None, limit=None, target_folder_id=None, query=None):
    times = parse_times(times)
    target = ("macos" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "unsupported") if os_name == "auto" else os_name
    if target not in ("macos", "windows"):
        raise ValueError("Specify --os macos or windows")
    config_path = Path(config_path).resolve()
    root = Path(root or config_path.parent.parent).resolve()
    data_dir = Path(data_dir or root / "state").resolve()
    prefs = validate_auto_run(platforms, limit, target_folder_id, query, defaults=saved_auto_run(data_dir))
    pkg_parent = Path(__file__).resolve().parents[1]
    python_path = str(pkg_parent) if (pkg_parent / "art_collector_bundle").is_dir() else str(root / "src")
    # The launcher is an argument array, never shell-interpolated user text.
    args = [str(executable or sys.executable), "-m", "art_collector.cli", "--root", str(root), "--data-dir", str(data_dir), "auto-run", "--slot", "manual", "--limit", str(prefs['limit']), "--use-saved-prefs"]
    raw_text = config_path.read_text(encoding="utf-8")
    is_json_cfg = config_path.suffix.lower() == ".json" or yaml is None
    config = json.loads(raw_text) if is_json_cfg else yaml.safe_load(raw_text)
    config["schedule"]["runs"] = times
    config["schedule"]["runs_per_day"] = len(times)
    config["schedule"]["cron_times"] = [{"label": "run_%d" % i, "schedule_slot": "manual", "time_24h": t, "cron": "%d %d * * *" % (int(t[3:]), int(t[:2]))} for i, t in enumerate(times)]
    environment = {"PYTHONPATH": python_path, "ART_COLLECTOR_ROOT": str(root), "ART_COLLECTOR_DATA_DIR": str(data_dir), "PYTHONUTF8": "1"}
    if target == "macos":
        native_local = datetime.now().astimezone().tzinfo
        # launchd calendars use the host zone; convert Shanghai wall-clock to host wall-clock.
        # On DST hosts regenerate after timezone/DST changes (reported in result).
        calendars = []
        for t in times:
            china = datetime.now(timezone(timedelta(hours=8))).replace(hour=int(t[:2]), minute=int(t[3:]), second=0, microsecond=0)
            local = china.astimezone(native_local)
            calendars.append({"Hour": local.hour, "Minute": local.minute})
        artifact = plistlib.dumps({"Label": LABEL, "ProgramArguments": args, "WorkingDirectory": str(root), "EnvironmentVariables": environment, "StartCalendarInterval": calendars, "StandardOutPath": str(data_dir / "scheduler.stdout.log"), "StandardErrorPath": str(data_dir / "scheduler.stderr.log")}).decode()
        path = Path(output_dir).expanduser() / (LABEL + ".plist") if output_dir else Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
        uid = os.getuid() if hasattr(os, "getuid") else 0
        commands = [["launchctl", "bootout", "gui/%d/%s" % (uid, LABEL)], ["launchctl", "bootstrap", "gui/%d" % uid, str(path)]]
    else:
        namespace = "http://schemas.microsoft.com/windows/2004/02/mit/task"
        ET.register_namespace("", namespace)
        def add(parent, tag, text=None, **attrs):
            child = ET.SubElement(parent, "{" + namespace + "}" + tag, attrs)
            child.text = text
            return child
        task = ET.Element("{" + namespace + "}Task", {"version": "1.2"})
        triggers = add(task, "Triggers")
        for t in times:
            trigger = add(triggers, "CalendarTrigger")
            add(trigger, "StartBoundary", "2026-01-01T" + t + ":00+08:00")
            add(trigger, "Enabled", "true")
            add(add(trigger, "ScheduleByDay"), "DaysInterval", "1")
        principals = add(task, "Principals")
        principal = add(principals, "Principal", id="Author")
        add(principal, "LogonType", "InteractiveToken")
        add(principal, "RunLevel", "LeastPrivilege")
        settings = add(task, "Settings")
        add(settings, "MultipleInstancesPolicy", "IgnoreNew")
        add(settings, "StartWhenAvailable", "true")
        action = add(add(task, "Actions", Context="Author"), "Exec")
        # A portable .cmd wrapper sets PYTHONPATH without requiring package installation.
        wrapper = data_dir / "schedule-run.cmd"
        add(action, "Command", "cmd.exe")
        add(action, "Arguments", '/d /s /c ""' + str(wrapper) + '""')
        add(action, "WorkingDirectory", str(root))
        artifact = '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(task, encoding="unicode")
        path = Path(output_dir or data_dir) / "art-collector-task.xml"
        commands = [["schtasks", "/Create", "/TN", LABEL, "/XML", str(path), "/F"]]
    result = {"dry_run": dry_run, "os": target, "times": times, "timezone": "Asia/Shanghai", "artifact_path": str(path), "artifact": artifact, "commands": commands, "config_path": str(config_path), "capture_input": str(data_dir / "inbox/session.json"), "notes": ["Scheduled runs execute auto-run to discover, screen, classify, and import into Eagle (00-07).", "macOS: regenerate schedule after host timezone/DST changes; computer must be awake and user logged in."]}
    result['auto_run'] = prefs
    wrapper_content = None
    if target == "windows":
        def safe(value):
            if any(c in value for c in '%!\r\n\x00"&|<>^'):
                raise ValueError("Unsupported metacharacters in Windows launcher path")
            return value
        lines = ["@echo off", "setlocal DisableDelayedExpansion", "chcp 65001 >nul"]
        lines += ['set "' + key + '=' + safe(value) + '"' for key, value in environment.items()]
        # list2cmdline alone does not quote shell metacharacters. Reject them first.
        lines += [subprocess.list2cmdline([safe(x) for x in args])]
        wrapper_content = "\r\n".join(lines) + "\r\n"
        result["launcher"] = wrapper_content
    if not dry_run:
        native = "macos" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "unsupported"
        if target != native and runner is None:
            raise ValueError("Cannot install another OS schedule; use --dry-run")
        data_dir.mkdir(parents=True, exist_ok=True)
        atomic_text(path, artifact, encoding='utf-16' if target == 'windows' else 'utf-8')
        if target == "windows":
            atomic_text(wrapper, wrapper_content)
        execute = runner or subprocess.run
        for i, command in enumerate(commands):
            execute(command, check=not (target == "macos" and i == 0), capture_output=True, text=True)
        atomic_text(data_dir / "schedule_override.json", json.dumps({"schedule": config["schedule"], "auto_run": prefs, "os": target}, ensure_ascii=False, indent=2) + "\n", mode=0o600 if os.name != 'nt' else None)
        if not (pkg_parent / "art_collector_bundle").is_dir() and not is_json_cfg:
            serialized = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
            atomic_text(config_path, serialized)
    return result
