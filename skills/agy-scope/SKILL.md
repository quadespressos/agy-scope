---
name: agy-scope
description: Monitor live context window size, KV cache-TTL health, runaway loops, and 90s EOF chunking using transcript.jsonl telemetry.
---

# AGY Scope

Use this skill when the user asks about context usage, cache hit rates, quota burn, slow turns, or preparing a clean session handoff.

## Tools (`agy-scope` MCP)
1. `open_agy_scope(conversation_id?, transcript_path?)` — Opens the interactive AGY Scope side-pane panel with live context runway, KV-cache warmth countdown (40s / 5m / 19m), burn-rate pace, subagent rollup, and 1-click clean handoffs.
2. `get_context_health(conversation_id?, transcript_path?)` — Reads `transcript.jsonl` (zero SQLite lock contention) to report:
   - `total_context_tokens` (`input_tokens + cache_read_tokens`), `compaction_ceiling` (128K Flash / 512K Gemini 4 / 200K Claude & GPT), `native_context_limit`
   - `cache_hit_pct` (last turn) & `session_cache_hit_pct` (cumulative) & `zero_cache_streak`
   - `inter_turn_gap_seconds` (warns when >= learned threshold, default 40s, at >= 30K context)
   - `latest_tps` / `avg_tps`, `latest_ttft_s` / `avg_ttft_s`, `burn_tokens_per_min`, `burn_anomaly_multiplier`, `context_breakdown`, `quota_pools`, `subagents` / `swarm` rollup, and `repeated_tool_streak`
3. `prepare_clean_handoff(...)` — Generates a compact Markdown handoff summary before model-aware forced compaction (128K Flash / 512K Gemini 4 / 200K Claude & GPT).
4. `get_learned_insights()` — Returns per-model learned KV-cache TTL thresholds, average cache hit %, and uncached token burn from `agy_scope_stats.db`.
5. `reset_killed_subagents_ledger()` — Clears the persisted killed-subagent IDs ledger.
6. `inspect_storage_bloat()` — Read-only disk footprint audit of `brain/`, `browser_recordings/`, and `conversations/`.
7. CLI Statusline: `python3 scripts/transcript_metrics.py --statusline --style pill|bar|compact` (from the plugin root, e.g. `~/.gemini/config/plugins/agy-scope/` or `~/.gemini/antigravity-insiders/plugins/...`).

## Guardrails Enforced Automatically
- **Rule-Bloat Audit (`SessionStart`):** Warns when `GEMINI.md` / `AGENTS.md` / `.agents/rules/*.md` exceed `3,000` chars (or `24,000` chars critical truncation risk).
- **Model-Scaled Context Warnings (60% / 80% / 115%+):** Prompts `/compact` or `prepare_clean_handoff` before model-aware forced compression (128K Flash, 512K Gemini 4 Carbon/Argon/Neon/Hydrogen, 200K Claude/GPT), and escalates on silent bloat (`>= max(300K, 115% ceiling)`).
- **Gemini 4 Implicit Caching & ADK Context Engineering Alignment:** Reflects Google's 4,096-token implicit cache minimum, 95% cached-read discount, and 2,050-token multi-turn delta rule (turns adding <2,050 tokens re-process the trailing 2,050 tokens at standard input rate).
- **60s/90s `unexpected EOF` Chunking (`rules/AGENTS.md` & `PostToolUse`):** When context >= `min(140K, 70% ceiling)`, chunk large file creations (> 150 lines or > 16 KB) into smaller `write_file` + `edit_file` steps to avoid 90s `unexpected EOF` retry loops.
- **Whole-File Read & Noisy Command Guards (`PostToolUse`):** Warns on `read_file`/`view_file` without `StartLine`/`EndLine` (for non-media files > 200 lines or > 16 KB) or > 400-line slices, and on unfiltered `pytest`/`vitest`/`jest`/`tsc`/`npm test`/`git log` commands.
- **Plan-Mode & Model-Switch Cache Guards:** Alerts on `enter_plan_mode`/`exit_plan_mode` at >= 30K context (`PostToolUse` / `PreToolUse`), and on mid-session model/effort/`-tiered` swaps at >= 15K context.
- **Compaction & Context-Spike Guards:** Alerts on `>= 10K` single-turn context spikes, retained `[Attachment: image/...]` markers post-compaction, and reminds to verify `always_on` rules after compaction.
- **Runaway Loop & Revived Subagent Guard:** Flags >= 25 steps per user turn, 4x repeated identical tool calls, and hard-blocks (`decision: deny`) subagents/workers killed via `manage_subagents` (`kill` / `kill_all`) or `swarm` (`action="kill"`) that auto-resume on restart.
- **Background Commands (`rules/AGENTS.md`):** Set `IsDaemon: true` on `run_command` for long-running servers/watchers to avoid 30-minute idle wakeup cache misses.
