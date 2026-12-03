# Reference Desk 0.19.0 implementation report

Implemented Windows Chrome/Edge discovery, hidden Task Scheduler service management,
saved daily collection preferences, local onboarding readiness, Codex bootstrap,
GitHub source installers, double-click entry points, and tag-driven desktop releases.

Existing worktree changes and user data were retained. No production service was
restarted, dependencies installed, real collection scheduled, MCP configuration
changed, Git commit created, or GitHub Release published during implementation.

## Modified existing files (13)

- `app.py`
- `local_service.py`
- `art_collector_routes.py`
- `art_collector/platform_auth.py`
- `art_collector/config.py`
- `art_collector/scheduler.py`
- `art_collector/cli.py`
- `art_collector/storage.py`
- `requirements.txt`
- `scripts/build_desktop.py`
- `.github/workflows/desktop-installers.yml`
- `tests/test_workbench_summary.py`
- `tests/test_daily_enhancements.py`

Some existing files were already untracked when this task started; they are
classified here by whether they existed before this implementation.

## Created files (12, including this report)

- `codex_integration.py`
- `scripts/setup_codex.py`
- `scripts/install.ps1`
- `scripts/install.sh`
- `scripts/windows_launcher.py`
- `安装依赖_Windows.bat`
- `启动参考图工作台_Windows.bat`
- `启动花瓣专用浏览器_Windows.bat`
- `一键配置Codex接入与每日自动搜集_Windows.bat`
- `一键配置Codex接入与每日自动搜集_macOS.command`
- `tests/test_windows_and_codex_onboarding.py`
- `docs/REFERENCE_DESK_0.19.0.md`

## Validation

New portability/onboarding tests:

```text
NO_PROXY="" no_proxy="" .venv/bin/python -m pytest -q tests/test_windows_and_codex_onboarding.py
79 passed, 1 warning in 0.99s
```

Full requested suite:

```text
NO_PROXY="" no_proxy="" .venv/bin/python -m pytest -q
FAILED tests/test_desktop.py::test_live_stdio_client_can_stop_its_owned_backend_without_leaving_a_zombie
1 failed, 1801 passed, 34 warnings in 15.31s
```

The failing pre-existing integration test starts a real local backend. This
Codex sandbox rejects socket binding, including an OS-selected free port:

```text
bind 0: PermissionError, errno=1, Operation not permitted
bind 8766: PermissionError, errno=1, Operation not permitted
bind 8775: PermissionError, errno=1, Operation not permitted
```

The test was retained without skipping or weakening it. All other 1,801 tests
passed. Complete pytest output is saved at
`/tmp/reference-desk-v019-pytest.log` for this session.

Additional checks passed: `git diff --check`, parsing 13 changed/new Python
implementation and test files, workflow YAML parsing, and Bash syntax checks
for both macOS launch/install scripts and the workflow's Bash steps.
`scripts/setup_codex.py --dry-run --json` completed without applying changes.

The following protected files have identical SHA-256 hashes before and after:

```text
fce3b31f32cdb291fdfe65980b5a14f1e7a7d7460faa9d9d766db4cc30ee59a8  static/index.html
50728dd22fcb710c68ce420968f450b9400ae167524a5d8ec1433212c464bdfb  static/app.js
14d40a74fc2ec3f464eb97980afc8490f56c0ca97fe7d42e7daad5dbbf8d235e  static/style.css
```

## Install and release behavior

Source installers require Git plus either uv or Python 3.12. They install into
`~/VisualReferenceHub` unless `REFERENCE_HUB_INSTALL_DIR` is set, refuse to
overwrite another repository or local source edits, update with `--ff-only`,
create/check a Python 3.12 virtual environment, install both requirement files,
run bootstrap, and open the local workbench.

Bootstrap registers the MCP when Codex is available, copies the skill to both
user skill locations, installs the native service and daily schedule, and
prints a login/install hint when Codex is unavailable. Its default schedule is
09:00 and 21:00 Shanghai time, up to 30 images, using
ArtStation/Pinterest/X/Pixiv/Weibo. Existing saved query and target folder are
retained. Use `--dry-run --json`, `--skip-service`, or `--skip-schedule` to
inspect or limit setup. Missing Codex does not block service/schedule setup.

Daily schedule settings save platforms, limit, query and Eagle destination in
the data directory. Both native launchers use `--use-saved-prefs`; explicit CLI
arguments override saved defaults. Windows script contents contain paths and
fixed arguments, while the query stays in JSON. The Windows VBS service
launcher is stored as UTF-16 for Chinese paths, and its supervisor owns the
child process handle for safe stop/restart and crash recovery. Uninstall retains
data, configuration and logs.

The onboarding endpoint uses the existing local-only middleware and recursive
redaction. Codex status probes return fixed summaries instead of subprocess
output; platform login results expose only booleans.

The desktop workflow supports manual dispatch and `v*` tags. After successful
native installer verification, tags publish both macOS DMGs, the Windows x64
Setup EXE and a verified `SHA256SUMS.txt`; the tag must match `app.py`'s version.

Windows native execution, PowerShell execution, newly built desktop packages,
and GitHub Actions/Release execution were not available or run in this session.
Windows commands, lifecycle, quoting, preference roundtrips and API behavior
were verified with isolated tests and mocked native operations.
