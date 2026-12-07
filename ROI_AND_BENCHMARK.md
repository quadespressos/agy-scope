# AGY Scope — Value, ROI & Benchmark

## One-Sentence Summary
You get roughly **1.5x to 2.5x more work** out of the same plan because AGY Scope keeps your cheap cached reads active and stops the agent from wasting quota on runaway loops, failed retries, and overpriced models.

---

## Why Use AGY Scope?

AGY Scope (`agy-scope`) runs 100% locally against `transcript.jsonl` (zero API keys, zero SQLite WAL lock contention) to solve six practical problems:

1. **Protect Prompt-Cache Hit Rates (and Cut Quota Burn)**
   - Live KV-cache warmth countdown (`40s` learned gap guard, `5m`, and `19m` extended TTL cliffs).
   - Warns before cache-busting actions: mid-session model/tier switches (`>=15K` context), `enter_plan_mode`/`exit_plan_mode` (`>=30K`), and background commands missing `IsDaemon: true`.
   - Learns per-model cache-TTL thresholds, average cache hit %, and uncached burn in `agy_scope_stats.db` (`get_learned_insights`).

2. **Prevent Forced Compaction & Lost State**
   - Model-scaled context warnings (`60%` / `80%` / `115%+`) against model-aware compaction ceilings (`128K` Flash, `200K` Claude/GPT, `512K` Gemini 4).
   - 1-click **Clean Handoff** (`prepare_clean_handoff`) to export a compact Markdown summary before forced compression drops critical context.
   - Post-compaction checks for `>=10K` single-turn spikes, retained `[Attachment: image/...]` markers, and `always_on` rule reminders.

3. **Catch Context & Storage Bloat Early**
   - `SessionStart` rule-bloat audit when `GEMINI.md`, `AGENTS.md`, or `.agents/rules/*.md` exceed `3,000` chars (`24,000` chars critical truncation risk), plus MCP schema bloat warnings.
   - `PostToolUse` warnings on un-sliced `read_file`/`view_file` calls (`>200` lines or `>16 KB`) and noisy unfiltered test/log commands (`pytest`, `vitest`, `jest`, `tsc`, `npm test`, `git log`).
   - Read-only disk footprint audit of `brain/`, `browser_recordings/`, and `conversations/` (`inspect_storage_bloat`).

4. **Avoid 60s/90s `unexpected EOF` Retry Loops**
   - At high context (`>= min(140K, 70% ceiling)`), enforces/nudges chunking large file creations/edits (`>150` lines or `>16 KB`) into smaller `write_file` + `edit_file` steps.

5. **Stop Runaway Loops & Zombie Subagents**
   - Flags `>=25` steps in a single user turn and `4x` repeated identical tool calls.
   - Tracks subagents/workers killed via `manage_subagents` or `swarm` and hard-blocks (`deny`) them from auto-resuming on restart.

6. **Real-Time Cost & Performance Visibility**
   - Interactive side-pane (`open_agy_scope`) showing segmented context (`Cached`, `Uncached`, `Output`, User/Model/Tools/Subagents matrix), session/turn USD cost, cache savings, cold-cache penalties, `TPS`, burn rate (`tok/min` + anomaly multiplier), quota pools, and subagent/swarm rollups.
   - Embeddable CLI statusline (`scripts/transcript_metrics.py --statusline --style pill|bar|compact`).

---

## KPIs & Approximate Benchmark

> **Note:** There is no controlled A/B trial in the repository measuring a single universal "% cut" across all users. The figures below combine **local telemetry** (`get_learned_insights()`), **token-pricing math**, and **automated benchmark suite results**.

### 1. Input-Token & Quota-Pool Math
- On Gemini 4, cached input reads receive a **95% discount** (`0.05x` weight vs. `1.0x` for uncached input).
- **Observed local baseline (`4,612` recorded turns):**
  - `gemini-4-hydrogen-medium` (`3,394` turns): **87.4%** avg cache hit, `8,156` avg uncached input tokens/turn, `243` cache misses (`7.2%` of turns), `300s` learned TTL gap.
  - Across all `4,612` turns: **373 total cache misses** (`8.1%` of turns), plus **551 turns** flagged by `tiering_advisories` as over-tiered routine work (`268` xhigh, `187` carbon, `85` neon, `11` high).
- **Effective input cost:**
  - At **87.4%** cache hit: `0.874 × 0.05 + 0.126 × 1.0 = 0.17x` (**~83% cheaper** than uncached `1.0x`).
  - On a cold cache miss (`0%` hit): input cost jumps **~5.9x** (`1.0x / 0.17x`) for that turn.
  - Keeping cache hit rates at **~85–88%** (`0.17x–0.19x`) vs. an unguarded **50–65%** baseline (`0.38x–0.53x`) reduces **effective input token burn by ~50%–65%**.
- **Output tokens & total plan mileage:**
  - While cached reads do not discount *needed* output tokens, stopping `>=25`-step loops, `4x` tool loops, `unexpected EOF` retries, and over-tiered model calls cuts wasted output and total tokens.
  - Combining input-cache protection with loop, EOF, and model-tiering guards realistically stretches a plan **~1.5x to 2.5x** further.

### 2. Verified Engineering Benchmark (`scripts/benchmark_agy_scope.py --json`)
- **Anomaly detection:** `100%` recall (`9/9`) and `0%` false-positive rate (`4/4` healthy cases) across `13` test cases.
- **Telemetry learner accuracy:** `7/7` (`100%`) on learned cache-TTL buckets and cooldowns.
- **Scan throughput:** `51.07 MB/s` (`7.517 MB` / `15,000` nodes in `0.147s`; bounded analyze in `56.55 ms`).
- **MCP resilience:** `12/12` (`100%`).
- **Teamwork loop/thrash detection:** `2/2` (`100%`).
