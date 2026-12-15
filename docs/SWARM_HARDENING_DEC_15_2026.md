# AGY Scope — Swarm Hardening Run (2026-12-15)

This is a record of a three-wave run in which coordinated agents fixed and improved `agy-scope`. It covers what was done, what was measured on real data, what went wrong along the way, and what is still open.

**Baseline:** `HEAD` `bdcf28e`, plus the uncommitted Dec 12–15 working tree. **Tests:** 389 at the start, 583 at the end, all passing on Python 3.12 and on a real Python 3.10.22. **Doctor:** PASS, with 1 genuine warning. **Nothing is committed yet.**

## Rollback checkpoints

Each checkpoint is a private git ref holding the full working tree, including untracked files. None of them changes your branch or index.

| Ref | State |
|---|---|
| `refs/snapshots/pre-swarm` | Your work before any agent ran |
| `refs/snapshots/post-wave1` | After the per-module bug hunt and integration fixes |
| `refs/snapshots/post-wave2` | After the latency work, docs, review, compatibility check and replay |
| `refs/snapshots/post-wave3` | Final state |

Restore one with `git checkout refs/snapshots/<name> -- .`, or compare with `git diff refs/snapshots/post-wave2 refs/snapshots/post-wave3`.

---

## How the run was organized

1. **Snapshot first.** The tree held a lot of uncommitted user work, so it was saved to a private ref before any agent touched it. A temporary `GIT_INDEX_FILE` kept the real index untouched.
2. **One file, one owner.** All agents shared one working tree. Each agent got an explicit list of files it could edit and a new test file of its own. Nobody edited shared test files without the lead's say-so.
3. **Every fix gets a regression test** in that agent's own `tests/test_swarm_*.py` or `tests/test_wave*_*.py` file.
4. **Real data stayed read-only.** Agents checked fixes against about 1,800 real transcripts under `~/.gemini/antigravity-insiders`, working on copies in the scratchpad. Tests use `tests/_isolated_env.py`.
5. **Cross-file findings went to the owning agent.** When an agent found a bug in a file it didn't own, the lead passed it to the owner, or queued it until the owner finished.
6. **Each wave was aimed at what the last one couldn't see:**
   - **Wave 1** hunted bugs module by module (6 agents).
   - **Wave 2** looked across the whole system (5 agents):
     - hook latency
     - doc accuracy
     - a replay of real sessions through the full pipeline
     - an independent review of the wave-1 diff
     - Python 3.10 and Windows compatibility
   - **Wave 3** fixed what wave 2 found (3 agents, with files split between them).

---

## Wave 1: per-module bug hunt (389 → 510 tests)

### transcript_metrics.py
- **Subagent inversion.** Every subagent listed its own parent as a child, because of the `[Message] sender=<parent>` line. Sessions reporting subagents went from 1,115 to 144, and 145 false "8x guardrail" alerts disappeared.
- **Blocked planner attempts zeroed the context.** These are `PLANNER_RESPONSE` nodes with status ERROR and no usage fields, mostly safety-filter blocks. One session showed 0 tokens over 29 turns and triggered false "context spike" alerts.
- **Tool arguments kept their JSON quotes.** Handoff file paths appeared as `"/path"`, and the `"kill_all"` check never matched.
- **`splitlines()` broke JSONL records** at a raw U+0085 character (3 real files). It now splits on `\n` only.
- **Python 3.10 `parse_timestamp`:** fractional seconds are now padded to 6 digits.
- **`is_killed_subagent` created directories** on a read path.
- **Context window reconciliation.** When observed prompts exceed the model table, the window is raised to 1M (new key `context_window_inferred`). Sonnet 5.5 reaches 744K in real use.

### hook_runner.py, fanout_detectors.py, subagent_ledger.py
- Server and noisy-command guards no longer fired on commands that only *mention* a server: false server asks dropped from 36 to 0 across 18,839 real commands. This went too far, and wave 3 corrected it.
- An approved ask was queued again and re-injected on the next turn; this no longer happens.
- Search results that merely quote "HTTP 429" no longer trigger a false rate-limit alert, and search 429 alerts are no longer held back until the next turn.
- Whole-file-read denies now count the lines actually returned (a 150-line file is no longer denied).
- `toolName`/`toolInput` field shapes and JSON-string `args` are accepted. Before, they silently disabled every guard.
- Fan-out and straggler alerts no longer fire across separate requests or repeat for 2 hours.

### mcp_server.py, sidecar_server.py
- NaN request ids or NaN values in results produced invalid JSON on the protocol stream. Output is now strict JSON, and bad requests get -32600.
- `prepare_clean_handoff` returned a stale result when `files_touched` changed.
- **Sidecar under concurrent load:** 16 concurrent dashboard requests got 8 timeouts (504) after 16s. Identical requests now share one computation, and all 16 succeed in 1.7s.
- The sidecar answers 503 once 16 calls are in flight, and SIGTERM shuts it down cleanly.
- Boolean flags given as the string `"false"` counted as true; they are now type-checked.
- `SKILL.md` documented a parameter that doesn't exist.

### ui/viewer.html
- A null entry in any array crashed rendering, leaving the pane stuck on "Loading telemetry…".
- Polling retried every 6s forever; it now backs off to 60s after failures.
- `$NaN`, `NaNK` and `undefinedMB` no longer appear, and a fake "1.0x / $0.00" card no longer shows on empty sessions.
- Layout works at 280px and 360px pane widths, focus is kept across polls, and scrolling respects reduced motion.
- **XSS:** rendered with hostile input in headless Chrome, no injected script ran. A test now checks that transcript-derived fields are escaped.

### quota, pricing, telemetry, latency and worker health
- **Latency breakdown summed to more than 100%** in 252 of 1,798 sessions; gaps are now measured on a clock that never goes backwards.
- 413 HTTP 503 "No capacity" errors on GENERIC steps were never counted.
- **Quota window count:** Claude showed 1,069 windows at 0% used; the real count is 0.
- **Pricing:** `gemini-4` no longer shadows `gemini-4-neon` in custom pricing (longest key now wins). `gemini-omni-1.1-flash` was priced at $0.30 instead of $1.50 per 1M input tokens. The 2027 cache-write date check uses the UTC day.
- The telemetry learner lost the cache-write surcharge when storing each turn's cost.
- **`benchmark_agy_scope.py` wrote into the live Antigravity home**; it is now isolated.
- The `benchmark_ab` p95 index was off by one.

### doctor, storage, diagnostics, installers
- Doctor crashed on non-UTF-8 JSON from another plugin. Each check is now guarded, so a crash becomes a WARN.
- **False `ssd_write_amp` warning:** only task logs modified in the last 24h are flagged now.
- Storage findings are deduplicated by device and inode, so files seen through overlapping homes aren't counted twice.
- The diagnostics issue title leaked home paths into the GitHub URL.
- **Upstream sync:** an error page was being treated as "all docs removed".
- **`install.sh`:** it ran `git pull` on symlinked dev checkouts, and `set -e` aborted it before the next-step lines.
- **`install.ps1`:** on Windows PowerShell 5.1, `Remove-Item -Recurse` on a junction deletes the target's contents; uninstall now removes only the link.
- New: `doctor.py --strict` exits 2 when there are warnings but no failures.

### Integration fixes by the lead
- `hook_runner._extract_subagent_ids_from_nodes` had the same parent-as-child inversion.
- **`telemetry_learner.record_and_check_tool_streak` race:** a read-then-write could lose increments. It now takes `BEGIN IMMEDIATE` first, and the test fails without the fix.
- *(Mistake: the post-build etag re-sign was reverted in wave 2; see below.)*

---

## Wave 2: whole-system passes

### Hook latency (median ms, 21 interleaved runs, ~2MB real transcripts)

| Event | Before | After |
|---|---|---|
| SessionStart | 92 | 68 |
| PreInvocation | 135 | 115 |
| PostInvocation | 119 | 94 |
| PreToolUse (allow) | 94 | 64 |
| PostToolUse | 95 | 71 |
| Stop | 98 | 63 |

- `hook_runner` now loads `tm`, `tl`, `sqlite3`, `subprocess` and similar modules on first use, and tests can still patch them. The PreToolUse allow path never imports `transcript_metrics`.
- The telemetry DB skips its ~20 schema statements when the `user_version` fingerprint matches. On Python ≥3.12, closing a connection no longer checkpoints and deletes the WAL file. **Trade-off:** a `-wal` file of up to ~4MB now stays next to the stats DB.
- `transcript_metrics` no longer imports `dataclasses`, `tempfile` or `hashlib`.
- Later, in wave 3, importing `latency_breakdown` went from 112ms to 15ms because it loads `transcript_metrics` only where needed.

### Docs accuracy (README, SKILL.md, ROI doc, AGENTS.md)
- **Corrected claims:**
  - "40s learned gap" → 120s default, learned per model.
  - Argon's ceiling is 1M, not 512K.
  - EOF chunking and whole-file reads are *denies*, not nudges.
  - "No network / no RPC polling" was false: `quota_collector` polls the local Language Server at `127.0.0.1`.
- 9 environment variables were undocumented and are now in the README.
- `rules/AGENTS.md` went from about 800 to 609 characters (it is loaded into every model context).
- The ROI doc now marks the 4,612-turn baseline as non-reproducible and the 1.5–2.5x figure as an estimate.

### Independent review of the wave-1 diff (read-only, run against the snapshot refs)
- **Confirmed regression, introduced by the lead:** re-signing the dashboard etag *after* the build could pair a newer etag with older metrics, so every later poll returned `unchanged` and the dashboard stuck on stale data. Reverted, with a race test added.
- **Confirmed regression:** the daemon guard matched only the first word, so it missed `python -m uvicorn`, `cd x && …`, `.venv/bin/uvicorn`, `sudo -u www gunicorn`, `uv run … uvicorn` and `timeout 3600 npm run dev`. The noisy guard also missed `yarn jest` and `pnpm vitest`.
- **Argued:** long 429 error strings (over 600 characters) were ignored.
- **Verified sound:**
  - sidecar Host/Origin/token checks on every route
  - single-flight request sharing (no poisoning across callers)
  - installer deletion paths
  - no renamed JSON keys
  - no new XSS sinks

### Compatibility
- **Static review:** everything parses with `ast.parse(feature_version=(3,10))`, no 3.11+ APIs are used, encodings are explicit, and `os.replace` is used throughout.
- **Critical Windows bug:** `os.kill(pid, 0)` is not a liveness probe on Windows, because signal 0 is `CTRL_C_EVENT`. `quota_collector` could send Ctrl+C to the Language Server's process group. A new `quota_collector.pid_exists()` uses OpenProcess and GetExitCodeProcess on Windows.
- **Real Python 3.10.22** (uv-managed, scratchpad only): no failures specific to 3.10. Two timestamp-parsing bugs were found and fixed in wave 3.
- The first compatibility agent was blocked by the auto-mode classifier because it would have downloaded an interpreter. It was relaunched static-only, and the real 3.10 run happened only after the user approved agent launches via `/permissions`.

### Real-data replay (42 sessions, about 19k hook calls, plus every MCP tool)
- No crashes, no bad JSON, and incremental analysis matched fresh analysis on all 42 sessions.
- It found the bugs fixed in wave 3: runaway-step miscount and nagging, manual `/compact` poisoning the learned ceiling, the Sonnet bloat false alarm, latency idle time, false ping-pong alerts, read-range messages and flash-lite error rates.
- The harness is in the session scratchpad (`replay.py`, `hookwrap.py`, `report.py`, `mcp_drive.py`, `compare.py`). It is not in the repo.

### Uninstall purge (lead)
- `--purge-data` missed `plugin_data/agy-scope/` (stats DB and UI prefs) and the hook state files `inflight_tools.json`, `tool_timings.jsonl` and `pre_invocation_dedup.json`. Both installers now remove them, along with the empty folder. Tested against a fake home: Antigravity's own DB and other plugins' data are left alone.

---

## Wave 3: fixes for wave 2's findings (526 → 583 tests)

| Problem | Before | After |
|---|---|---|
| Runaway-loop alerts over 42 real sessions | 413 (up to 52 consecutive) | 39 (never repeated) |
| Step count in session 8557b696 | 34, then shrinking | 76 (true count) |
| False "swarm/loop ping-pong" alerts | 60 | 16 |
| False Sonnet 5.5 "CRITICAL SILENT BLOAT" | fired at 744K | 0 |
| Hydrogen headroom (session d27554f6) | 12,664 | 243,872 |
| `model_thinking`, session d322d415 | 99.2% | 2.5% (idle counted as idle) |
| flash-lite error rate | 0 steps, 100% errors | 375 errors / 15,414 calls = 2.4% |
| Daemon asks over 34,075 real commands | 17 (regressed) | 20, all real servers |
| Noisy asks | 260 | 265, all real unfiltered runs |
| search_web 429 | — | 924 caught, 0 false |

- **Runaway:** after the 120-node window, counting continues back to the last user prompt. The hook alert now escalates at 25, 50 and 100 steps (new `conversation_milestones.loop_steps/loop_level` columns) instead of repeating.
- **Manual `/compact`:** a `/compact` user prompt followed by a CHECKPOINT with no model step between them is tagged `manual|` and never learned. Already-stored samples below 0.5× the table ceiling are ignored, and a lone sample needs 0.75×. The median is kept.
- **Bloat and the header percentage** use the reconciled context window.
- **Ping-pong** now needs either a spread-out climb (largest step ≤60% of the total) or at least 2 miss turns.
- **Latency:** `is_user_turn()` recognizes `type: USER_INPUT` with `source: USER_EXPLICIT`. Gaps that end at a user turn, or last longer than 1,800s, count as `user_idle`.
- **Error rates:** tool-backend models (search_web runs on flash-lite) count every tool call as an attempt. `recommend_model` ranks by planner steps, so a tool backend is never recommended.
- **Daemon/noisy unwrapping:** commands are split into `&&`/`;`/`|` segments, then path prefixes, `.exe`, `python -m`, sudo/env/timeout/nice options and uv/poetry/pipenv/npx runners are unwrapped. `timeout N` counts as a daemon only when N is over 120s.
- **429:** a long response counts only when it starts with an error shape. Results that merely quote "429" stay quiet.
- **Read guard:** StartLine alone reads to the end of the file, EndLine alone reads from line 1, ByteOffset is respected, and the messages say 400 lines.
- **Windows companion:** uses `pid_exists`, and takes the WSL branch only on actual WSL.
- **Python 3.10:** colon-less offsets (`+0530`) are normalized in both `transcript_metrics` and `pricing_and_cost`.
- **User-approved test change:** two old tests encoded the 200K Sonnet bloat alert. `test_agy_scope`'s 310K fixture now uses `gemini-3-flash`, so the 300K guard is still covered, and `test_swarm_transcript_metrics` asserts no bloat alert at 744K on Sonnet 5.5.

---

## What we learned

1. **Unit-level fixing over-corrects; replay catches it.** Wave 1 drove false server asks to 0 by matching only the first word, which silently stopped catching real servers. Only an independent reviewer and a real-data replay noticed. For any heuristic guard, measure both false positives *and* recall on real commands.
2. **Replaying real sessions through the whole pipeline beats per-module testing** for finding user-visible bugs: nagging alerts, poisoned learned state, wrong model ceilings and idle time counted as model time. Isolated module tests passed every one of these.
3. **The lead's own "small" fixes need review too.** The etag re-sign looked like a free optimization and caused stale dashboards. An unanchored reviewer working from snapshot refs caught it.
4. **Learned state needs to be checked at read time.** A single manual `/compact` poisoned the learned ceiling for every Hydrogen session. Filter what gets learned, and also distrust outliers already stored.
5. **Model tables go stale; trust observed data.** Sonnet 5.5 sessions run at 744K against a 200K table entry. Reconcile with what you observe rather than hard-coding.
6. **Transcript shapes differ from what the code assumed.** User turns are `type: USER_INPUT` with `source: USER_EXPLICIT`. Errors sit on GENERIC steps. search_web runs on a flash-lite backend. Subagents receive `sender=<parent>`. Check real nodes before writing a detector.
7. **`os.kill(pid, 0)` is not portable.** On Windows it delivers CTRL_C_EVENT.
8. **Python 3.10's `fromisoformat` is strict** (fractions of 3 or 6 digits only, colon-less offsets rejected). Normalize first, or test on a real 3.10.
9. **Hook latency is mostly import cost.** Loading only the modules each event needs cut 20–35%. The remaining ~18ms floor is interpreter startup.
10. **Shared-tree swarms work when each file has exactly one owner.** Agents only ever broke the suite briefly, while another agent was mid-edit. Snapshot refs between waves made every stage reversible.
11. **Respect permission denials.** The auto-mode classifier blocked an interpreter download, and later an agent's edit to tests outside its ownership. Both were surfaced to the user instead of worked around; the user then approved the launch and the test change.

---

## Open items

- **Compaction cost:** CHECKPOINT/compaction calls use real tokens (e.g. 153K input) but are not counted in session cost. This is a product decision.
- **`gemini-3.8-flash-lite`** has no price-table entry and falls back to generic Flash Lite ($0.10/1M input). This is a pricing-data decision, not a code bug.
- **WAL file:** the stats DB now keeps a `-wal` file of up to ~4MB. Purge handles it; don't delete the `.db` without its `-wal`.
- **`hooks.json`:** running hooks with `python3 -S` could save ~9ms each, but the `install.ps1` python3 rewrite would need checking first.
- **Remaining warning:** the `antigravity-qa` plugin's `.*` PreToolUse hook conflicts with Turbo Mode (outside this repo).
- **Untested platforms:** `install.ps1` and the Windows code paths have been reviewed and unit-tested with mocks, but not run on Windows. The same goes for macOS.
- **Replay harness:** it lives only in the session scratchpad. Moving it into `scripts/` as a maintainer tool would make wave-2-style checks repeatable.
- **Commit:** everything is still in the working tree. It could go in as one commit or split by wave.
