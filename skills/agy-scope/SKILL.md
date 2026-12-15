---
name: agy-scope
description: Monitor live context window size, KV cache-TTL health, runaway loops, and 90s EOF chunking using transcript.jsonl telemetry.
metadata:
  author: quadespressos
  version: "0.2.0"
---

# AGY Scope

Use this skill when the user asks about context usage, cache hit rates, quota burn, slow turns, or preparing a clean session handoff.

## Tools (`agy-scope` MCP)
1. `open_agy_scope(conversation_id?, transcript_path?)` — Opens the interactive AGY Scope side-pane panel with live context runway, KV-cache warmth countdown (learned gap / 5m RAM cliff / 19m / 12h Gemini 4 SSD), burn-rate pace, subagent rollup, and 1-click clean handoffs.
2. `get_context_health(conversation_id?, transcript_path?, detail?='summary'|'full')` — Reads `transcript.jsonl` (zero SQLite lock contention) to report:
   - `total_context_tokens` (`input_tokens + cache_read_tokens`), `compaction_ceiling` (128K Flash / 512K Gemini 4 / 1M Argon / 200K Claude & GPT), `native_context_limit`
   - `cache_hit_pct` (last turn) & `session_cache_hit_pct` (cumulative) & `zero_cache_streak`
   - `inter_turn_gap_seconds` (warns when >= learned per-model threshold, default 120s, at >= 30K context)
   - `latest_tps` / `avg_tps`, `latest_ttft_s` / `avg_ttft_s`, `burn_tokens_per_min`, `burn_anomaly_multiplier`, `context_breakdown`, `quota_pools`, `subagents` / `swarm` rollup, and `repeated_tool_streak`
3. `prepare_clean_handoff(conversation_id?, transcript_path?, goal_summary?, files_touched?, idempotency_key?, detail?)` — Generates a compact Markdown handoff summary before model-aware forced compaction (128K Flash / 512K Gemini 4 / 200K Claude & GPT).
4. `get_learned_insights()` — Returns per-model learned KV-cache TTL thresholds, average cache hit %, and uncached token burn from `agy_scope_stats.db`.
5. `get_latency_breakdown(conversation_id?, transcript_path?, include_subagents?=true)` — Splits session wall-clock time into model wait, tool execution, capacity/503 retries, and user idle gaps.
6. `get_model_error_rates(refresh?=false)` — Per-model HTTP 503 capacity-error rates (errors per 100 planner steps) from local transcripts, with a recommended lower-error model; `refresh=true` recomputes (rate-limited to once a minute).
7. `reset_killed_subagents_ledger(confirm=True)` — Clears the persisted killed-subagent IDs ledger (requires `confirm=True`; call only on explicit user request).
8. `inspect_storage_bloat()` — Read-only disk footprint audit of `brain/`, `browser_recordings/`, and `conversations/`.
9. `get_weekly_report(days?=7)` — Local usage report over the last 1-90 days: sessions, turns, cache-hit rate, estimated spend, cache savings, per-model breakdown, and period-over-period deltas.
10. CLI Tools:
   - Statusline: `python3 scripts/transcript_metrics.py --statusline --style pill|bar|compact`
   - Self-check diagnostic: `python3 scripts/doctor.py [--json] [--strict]` (exit 0 pass, 1 FAIL, 2 warnings with `--strict`)
   - Install / update / uninstall: `bash install.sh [--uninstall [--purge-data]]` (macOS/Linux/WSL) or `install.ps1 [-Uninstall [-PurgeData]]` (Windows PowerShell); uninstall keeps the local `agy_scope_*` stats files unless `--purge-data` / `-PurgeData` is given
   - All tools and hooks are local-only; `scripts/sync_upstream_docs.py` is a maintainer-only network tool and is never needed by users

## Guardrails Enforced Automatically
- **Rule-Bloat Audit (`SessionStart`):** Warns when `GEMINI.md` / `AGENTS.md` / `.agents/rules/*.md` exceed `3,000` chars (or `24,000` chars critical truncation risk).
- **Model-Scaled Context Warnings (60% / 80% / 115%+):** Prompts `/compact` or `prepare_clean_handoff` before model-aware forced compression (128K Flash, 512K Gemini 4 Carbon/Neon/Hydrogen, 1M Argon, 200K Claude/GPT), and escalates on silent bloat (`>= max(300K, 115% ceiling)`).
- **Gemini 4 Implicit Caching & ADK Context Engineering Alignment:** Reflects Google's 4,096-token implicit cache minimum, 95% cached-read discount, and 2,050-token multi-turn delta rule (turns adding <2,050 tokens re-process the trailing 2,050 tokens at standard input rate).
- **60s/90s `unexpected EOF` Chunking (`PreToolUse` deny):** When context >= `min(140K, 70% ceiling)`, chunk large file creations (> 150 lines or > 16 KB) into smaller `write_file` + `edit_file` steps to avoid 90s `unexpected EOF` retry loops.
- **Whole-File Read & Noisy Command Guards (`PreToolUse` deny/ask, `PostToolUse` warn):** Flags `read_file`/`view_file` without `StartLine`/`EndLine` (for non-media files > 200 lines or > 16 KB) or > 400-line slices, and on unfiltered `pytest`/`vitest`/`jest`/`tsc`/`npm test`/`git log` commands.
- **Plan-Mode & Model-Switch Cache Guards:** Alerts on `enter_plan_mode`/`exit_plan_mode` at >= 30K context (`PostToolUse` / `PreToolUse`), and on mid-session model/effort/`-tiered` swaps at >= the model's implicit-cache minimum (4,096 tokens on Gemini 4, 15K otherwise).
- **Compaction & Context-Spike Guards:** Alerts on `>= 10K` single-turn context spikes, retained `[Attachment: image/...]` markers post-compaction, and reminds to verify `always_on` rules after compaction.
- **Runaway Loop & Revived Subagent Guard:** Flags >= 25 steps per user turn, denies the 4th identical tool call in a row, and hard-blocks (`decision: deny`) subagents/workers killed via `manage_subagents` (`kill` / `kill_all`) or `swarm` (`action="kill"`) that auto-resume on restart.
- **Background Commands (`rules/AGENTS.md`):** Set `IsDaemon: true` on `run_command` for long-running servers/watchers to avoid 30-minute idle wakeup cache misses.

## Hook Control Environment Variables & Kill-Switch
- Kill-switch: `AGY_HOOKS_DISABLED=1` or a `hooks_disabled` file in the Antigravity home disables all AGY Scope hooks.
- `AGY_SCOPE_USER_ONLY=1` (alerts to the user only, no `<agy-scope>` model tokens), `AGY_SCOPE_AUTO_DAEMON=1` (auto-set `IsDaemon: true` instead of asking), `AGY_SCOPE_AUTO_OPEN=0` (no turn-1 auto-open), `AGY_SCOPE_APP_HTML=<path>` (UI override).
- Per-guard bypasses: `AGY_ALLOW_WHOLE_READ=1`, `AGY_ALLOW_NOISY_CMD=1`, `AGY_ALLOW_LOOP=1`, `AGY_ALLOW_FULL_OVERWRITE=1` (diff-only overwrite guard for existing >= 80-line files).
- Thresholds and the remaining variables are documented in the plugin `README.md`.
