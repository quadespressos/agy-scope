# Changelog

All notable changes to AGY Scope. Versions follow `MAJOR.MINOR.PATCH`; each release is tagged `vX.Y.Z`.
Update with `install.sh` (`install.ps1` on Windows). Check whether you're behind with `python3 scripts/doctor.py --check-updates`.

## [0.3.0] — 2026-12-15

### Added
- **Update awareness.**
  - `doctor.py --check-updates` checks online for a newer release.
  - Doctor's new `agy_scope_version` check shows the installed version and any cached result.
  - Opt-in `AGY_SCOPE_UPDATE_CHECK=1` runs a background check at most once a week. When an update is available, the dashboard shows a banner and SessionStart mentions it once.
  - Git installs that haven't contacted the remote in 30+ days get an offline reminder.
  - Installers print `vOLD -> vNEW` after updating.
- `doctor.py --strict` exits `2` on warnings. The JSON output gains `warn_count`, `fail_count` and `exit_code`.
- New keys: `context_window_inferred`, `blocked_planner_attempts`, latency `idle_gaps`, and error-rate `planner_steps`/`attempts`/`tool_calls`.

### Fixed — numbers
- Subagents no longer list their parent as a child. Sessions reporting subagents went from 1,115 to 144, and 145 false "8x guardrail" alerts are gone.
- Blocked planner attempts no longer reset live context to 0.
- The runaway-loop step count is correct, and the alert escalates (25, 50, 100 steps) instead of repeating every turn. Across 42 replayed sessions it now fires 39 times instead of 413.
- A manual `/compact` is no longer learned as the auto-compaction point. Already-stored outliers are ignored, so Hydrogen headroom is no longer halved.
- Sonnet 5.5 sessions above 200K use the observed window, so there are no false "silent bloat" alerts.
- The latency breakdown never exceeds 100%, and user idle time is no longer counted as model or system time.
- 503 capacity errors on tool steps are counted. Tool backends such as search_web on flash-lite now get coherent error rates.
- Quota window counts, snapshot dedupe and calibration intervals are fixed.
- Pricing:
  - In custom prices, the longest matching key wins.
  - `gemini-omni-1.1-flash` uses Omni pricing.
  - The 2027 cache-write cutoff uses the UTC day.
  - The cache-write surcharge is kept in stored costs.
- The "swarm/loop ping-pong" alert no longer fires on a single cache miss.

### Fixed — hooks
- The server guard catches real foreground servers: `python -m uvicorn`, `cd x && …`, `sudo -u … gunicorn`, `uv run …`, and `timeout N` when N is over 120s. Commands that only mention a server stay quiet.
- The noisy-command guard catches `yarn jest`, `pnpm vitest` and `pytest.exe`.
- search_web 429s are detected in long error responses, but not in search results that merely quote "429".
- Approved asks are no longer re-injected on the next turn.
- The read guard handles StartLine-only, EndLine-only and ByteOffset reads, and its messages match the 400-line limit.
- Hooks are 20–35% faster because each event loads only the modules it needs. PreToolUse went from 94ms to 64ms.

### Fixed — reliability and security
- The MCP server never emits invalid JSON (NaN), validates boolean arguments, and returns proper JSON-RPC errors.
- The sidecar:
  - shares one computation between identical concurrent requests (16 concurrent requests went from 8 timeouts to 0)
  - caps in-flight calls
  - shuts down cleanly on SIGTERM
- Dashboard:
  - no longer gets stuck on "Loading…" when the data contains a null entry
  - polling backs off after failures
  - no NaN or `undefined` values are shown
  - works in narrow panes
  - transcript fields are escaped
- Windows:
  - process liveness checks no longer send Ctrl+C (`os.kill(pid, 0)` is not a probe on Windows)
  - uninstall removes junctions without deleting their targets
- Python 3.10: timestamps with unusual fractions or colon-less offsets now parse.
- Doctor no longer crashes on another plugin's non-UTF-8 files, and the false `ssd_write_amp` warning is gone.
- `install.sh` no longer `git pull`s symlinked developer checkouts.
- `--purge-data` also removes `plugin_data/agy-scope/` and the hook state files.
- The benchmark no longer writes into the live Antigravity home.

### Changed
- The stats DB keeps its `-wal` file between hook runs (faster hooks). Don't delete the `.db` without its `-wal`.
- The README now covers the local Language Server polling (127.0.0.1), and 9 previously undocumented env vars.

Details and measurements: [docs/SWARM_HARDENING_DEC_15_2026.md](docs/SWARM_HARDENING_DEC_15_2026.md).

## [0.2.0]
- Baseline before this changelog was started. See the git history and `docs/UPDATE_LOG_DEC_2026.md`.
