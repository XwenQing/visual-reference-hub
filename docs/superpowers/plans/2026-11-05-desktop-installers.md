# Desktop installers implementation plan

> Execute the authorized installer work in this session; verify each behavioral change before packaging. Preserve all pre-existing uncommitted work.

**Goal:** Deliver macOS DMGs and a Windows x64 installer with bundled Python and MCP.

**Architecture:** A small desktop supervisor configures writable state, starts one local service, and exposes the existing MCP toolset through stdio and HTTP. An allowlisted payload and platform dependencies are assembled into native installer formats.

**Tech Stack:** CPython 3.12.13, existing FastAPI and MCP 1.30.0, uv, DMG, NSIS.

**Spec:** `docs/superpowers/specs/2026-11-05-desktop-installers-design.md`

## Global constraints

- No private config, cookies, captured images, exports or handoff files in installers.
- Preserve existing source launch behavior and service; do not migrate existing user data.
- MCP and HTTP listen only on loopback; MCP stdout contains only JSON-RPC.
- Windows installer is per-user x64; macOS packages cover arm64 and x86_64.
- Report builds separately from native runtime verification.

## Review focus

- Chinese and space-containing install paths: use argument arrays and absolute paths.
- Concurrent launches and occupied ports: one backend per data directory, no unrelated process reuse.
- Stale discovery files: validate instance identity before reuse.
- Windows file locking and subprocess Python: preserve mutual exclusion and piped output.
- Runtime relocation and privacy: test from a copied payload and inspect packaged contents.

## Task 1: Cross-platform locks

- [x] Add real contention/release and Windows adapter tests; observe failures.
- [x] Implement `file_lock.lock_file(handle, blocking=True)` and `unlock_file(handle)`; replace direct fcntl calls in Eagle and Huaban.
- [x] Run new lock tests and existing Eagle/Huaban tests.

## Task 2: Desktop runtime and MCP

- [x] Test user directories, MCP config escaping, instance discovery, startup failure and loopback routing.
- [x] Add `desktop.py`: state bootstrap, serialized launch, browser opening, daemon mode, stdio auto-start, HTTP MCP lifespan and local connection page.
- [x] Verify stdio and HTTP initialize/list_tools/call_tool against an isolated real backend.

## Task 3: Reproducible installers

- [x] Add desktop requirements, allowlisted staging, bundled runtime/dependency assembly and metadata.
- [x] Build macOS .app + DMG and Windows NSIS installer; include start/open-config shortcuts and uninstall that keeps user state.
- [x] Add native CI smoke verification; inspect payload exclusion and cross-platform binary architecture.

## Task 4: Verification and handoff

- [x] Run full regression suite, Python/JavaScript syntax checks and diff whitespace check.
- [x] Run relocated macOS payload, frontend and both MCP transports; record Windows verification limits.
- [x] Write install/MCP instructions, checksums, build results and update existing HANDOFF.md without replacing prior entries.

## Execution result

2026-11-05: three installer artifacts built. 1505 regression tests passed; actual final DMG relocation, both MCP transports, LaunchServices, responsive UI and preserved signatures passed. Windows native execution is pending and explicitly documented in `docs/DESKTOP_VERIFICATION.md`; the added native CI workflow was not run. Independent review found no remaining Critical/Important issues. Existing source changes and production data were preserved; no commits or remote publishing.
