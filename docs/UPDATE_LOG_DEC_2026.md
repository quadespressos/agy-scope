# AGY Scope — December 2026 Update Log (Dec 12–15, 2026)

**Repository:** `/home/dev/agy-scope`  
**Window Covered:** December 12–15, 2026  
**Baseline Commit:** `1dd90430` (2026-12-11) → `bdcf28eb` (2026-12-12, `HEAD`) + Dec 12–15 working-tree wave (17 modified files, 7 new files prior to this log)  
**Test Suite Status:** **389 / 389 passing** across 39 `unittest` modules before the swarm hardening wave; **510 tests** across 46 modules after it (see §5)

---

## 1. Chronological Changelog (Dec 12–15, 2026)

### 2026-12-12 — Inference Engine Insights, MCP Telemetry Caching & Pricing Sync (`bdcf28eb`, committed)

**Commit:** `bdcf28eb4ca397b87dfee602e3ab3bdd5145bbf5` (`2026-12-12 20:51:51 -0500`)  
**Summary:** Added inference-engine latency/performance insights, MCP telemetry caching, and upstream pricing synchronization (13 files changed, +814 / -89).

- **Modified:**
  - `.gitignore`
  - `scripts/hook_runner.py`
  - `scripts/latency_breakdown.py` (+57 lines — inference-engine latency breakdown metrics)
  - `scripts/mcp_server.py` (MCP telemetry caching)
  - `scripts/pricing_and_cost.py` (+73 lines — pricing & deprecation sync)
  - `scripts/sync_upstream_docs.py`
  - `scripts/titlebar_companion.mjs`
  - `scripts/transcript_metrics.py` (+322 lines — inference engine insights & cache/turn telemetry)
  - `tests/fixtures/golden_analyze.json`
  - `tests/test_patterns_and_scan.py`
  - `tests/test_pricing_deprecations.py`
  - `ui/viewer.html` (+109 lines — inference engine insight UI)
- **Added:**
  - `tests/test_inference_engine_insights.py` (4 tests)

---

### 2026-12-12 / 2026-12-13 — `search_web` Grounding Rate-Limit (`HTTP 429`) Telemetry & Fan-Out Guard (working tree)

**Context:** Live `HTTP 429: RESOURCE_EXHAUSTED` failures on `search_web` while main model pools (`Gemini 4` / `Claude`) remained healthy. Reverse-engineered ~2,500-call grounding window and varied-query retry loops bypassing `repeated_tool_streak`.

- **Added:**
  - `docs/SEARCH_WEB_LIMITS_AND_AGY_SCOPE.md` — Deep dive on CloudCode `search_web` grounding mechanics (`gemini-3.5-flash-lite` backend, 1,500 RPD default Paid Tier vs. ~2,500-call Ultra window, query complexity `OR`/length silent quota burn, and AGY Scope integration plan).
  - `tests/test_search_grounding_limits.py` (3 tests) — Verifies varied-query `search_web` 429 detection despite `repeated_tool_streak == 1`, `PostToolUse` `search_web_429` warning queueing, and `fanout_detectors.search_fanout()` parallel 429 burst alerts.
- **Modified:**
  - `scripts/transcript_metrics.py` — Tracks `search_grounding` (`calls`, `errors`, `rate_limited_429`, `consecutive_429`, `status: "rate_limited"`) and emits `"Search grounding rate limited"` alerts independent of identical-argument streaks.
  - `scripts/hook_runner.py` — `handle_post_tool_use` queues `search_web_429` warnings immediately on `HTTP 429` / `RESOURCE_EXHAUSTED`.
  - `scripts/fanout_detectors.py` — Added `search_fanout()` detector for parallel subagent `search_web` 429 bursts.
  - `ui/viewer.html` — Surfaces a separate `Search Grounding` rate-limited status indicator alongside 5h model quota bars.

---

### 2026-12-14 — Upstream Tracker Sync & Dec 14 Platform Upgrades (working tree)

**Upstream Sync:** `2026-12-14T16:16:45Z` (11 docs added, 10 changelog releases including Hub `v2.40.0` and CLI `v1.5.23`–`v1.5.30`, 16 blog posts, 5 GitHub updates).  
**Forum & Release Drivers:**
- Gemini API 2026-12-11 changelog: Gemini 4 `1.25x` cache-write pricing effective `2027-01-12` and `gemini-omni-1.1-flash` → `gemini-omni-1.2-flash` deprecation.
- Antigravity `v2.40.0` Plan/Execute cache discard (`#213936`) and `run_workflow` / sharded `swarm` fan-out (`CLI v1.5.26`–`v1.5.30`).

- **Added:**
  - `tests/test_dec14_upstream_upgrades.py` (7 tests) — Covers date-gated Gemini 4 `1.25x` cache-write multiplier, `estimate_turn_cache_roi()`, `compute_weighted_burn_tokens(..., cache_write=...)`, `gemini-omni-1.1-flash` deprecation lookup, `plan_execute_handoff` cache-discard tracking + `gemini-4-argon` deprecation alerts, `run_workflow` + sharded `swarm(tasks=[...])` launch counting, and `subagent_ledger` read cache.
- **Modified:**
  - `docs/upstream-tracker/CATALOG.md`, `docs/upstream-tracker/UPDATES.md`, `docs/upstream-tracker/state.json` — Refreshed upstream catalog and prioritized review queue.
  - `scripts/pricing_and_cost.py` — Added date-gated `cache_write_multiplier()` (1.0x before `2027-01-12`, 1.25x on/after for Gemini 4; 1.25x for Claude), `estimate_turn_cache_roi()` (`gross_read_savings_usd`, `cache_write_surcharge_usd`, `net_cache_savings_usd`), and `gemini-omni-1.1-flash` deprecation mapping.
  - `scripts/quota_collector.py` — Updated `compute_weighted_burn_tokens()` to factor in date-gated `cache_write` tokens.
  - `scripts/transcript_metrics.py` — Tracks `cache_discard_count`, `rebilled_uncached_tokens`, `latest_cache_discard` (including `cause: "plan_execute_handoff"`), and `model_deprecation` alerts.
  - `scripts/fanout_detectors.py` & `hooks.json` — Added `run_workflow` to `PreToolUse`/`PostToolUse` hook matchers and updated `_launches_in()` to count `run_workflow` and sharded `swarm` `tasks` arrays.
  - `scripts/subagent_ledger.py` — Added read caching for `killed.json` lookups.
  - `scripts/sidecar_server.py` — Wrapped `/api/tool` execution in a 4-worker `ThreadPoolExecutor` with a 15s timeout (`HTTP 504` on timeout) to prevent hung tool calls from wedging the sidecar UI.
  - `tests/fixtures/golden_analyze.json`, `tests/test_agy_scope.py`, `tests/test_quota_collector.py` — Updated golden schema and regression tests.

---

### 2026-12-15 — Forum Deep Dive & Targeted Diagnostics, Cache/Media Guards, and Quota Anomaly Telemetry (working tree)

**Research Deliverable:**
- **Added:** `docs/ANTIGRAVITY_FORUM_DEEP_DIVE_DEC_2026.md` — Comprehensive audit of `discuss.ai.google.dev` Category 64 (916 weekly / 3,653 monthly topics; 124+ topics on Dec 14–15 through `#214194`) plus Hub `v2.40.1` / `v2.41.0` and CLI `v1.5.31` releases.

#### A. Doctor & Storage Write-Amplification Diagnostics
**Forum Threads Addressed:**
- [`#214156`](https://discuss.ai.google.dev/t/critical-regression-in-v2-41-0-v2-40-1-ssd-write-amplification-hotfix-was-reverted-hours-later-main-process-audio-crash-still-unfixed/214156), [`#213749`](https://discuss.ai.google.dev/t/bug-severe-ssd-write-amplification-background-task-logs-task-log-truncated-via-o-trunc-and-rewritten-in-full-every-second-agy-1-5-30-language-server-2-40-0/213749), [`#213525`](https://discuss.ai.google.dev/t/antigravity-ssd-tearout-issue/213525), [`#213959`](https://discuss.ai.google.dev/t/macos-antigravity-repeatedly-requests-the-same-pending-update-with-1-gb-of-writes-every-hour-until-restart/213959) — `v2.40.0` / `v2.41.0` `O_TRUNC` full-file rewrite SSD write amplification on `.system_generated/tasks/task-*.log` and macOS Squirrel `ShipIt/pending/Antigravity.zip` hourly rewrite loop.
- [`#212725`](https://discuss.ai.google.dev/t/turbo-mode-is-enabled-but-the-agent-still-prompts-for-permission-to-run-update-focus/212725), [`#213049`](https://discuss.ai.google.dev/t/most-tool-calls-including-update-focus-still-prompt-for-manual-approval-in-turbo-mode/213049) — Third-party wildcard `PreToolUse` hooks (`orca-status`, `wt-agent-hooks`) causing Turbo Mode to prompt on `update_focus`.
- [`#211389`](https://discuss.ai.google.dev/t/bug-windows-v2-39-0-injected-local-mitm-proxy-proxy-cert-pem-cn-antigravity-ca-breaks-gh-exe-go-and-windows-curl-exe-schannel-with-x509-certificate-signed-by-unknown-authority/211389), [`#211247`](https://discuss.ai.google.dev/t/bug-regression-v2-38-0-v2-39-0-injected-local-proxy-proxy-cert-pem-still-returns-403-on-websocket-upgrades-even-with-sandbox-disabled-request-review-turbo-breaks-google-colab-cli/211247), [`#212405`](https://discuss.ai.google.dev/t/bug-feature-request-built-in-https-proxy-breaks-go-clis-e-g-gh-on-macos-even-in-turbo-mode/212405), [`#210814`](https://discuss.ai.google.dev/t/windows-terminal-sandbox-proxy-http-proxy-https-proxy-is-still-injected-in-turbo-mode-and-blocks-localhost-docker-dev-ports/210814) — Injected local MITM proxy (`127.0.0.1` + `NODE_EXTRA_CA_CERTS` / `proxy_cert_*.pem`) breaking `gh`, Go, `curl.exe`, and WebSockets.
- [`#213986`](https://discuss.ai.google.dev/t/windows-run-command-fails-with-shell-injection-detected-when-windows-user-profile-path-contains/213986) — Windows `USERPROFILE` containing `!` triggering `"Shell Injection Detected"`.
- [`#213995`](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-macos-spurious-mid-session-reauthentication-prompt-clears-on-cmd-q-restart-and-language-server-log-is-truncated-on-restart/213995) — macOS `language_server.log` truncation (`{ flags: 'w' }`) on restart after `fork()` livelock / Keychain timeouts.

- **Modified:**
  - `scripts/doctor.py` (+219 lines) — Added `_check_turbo_hook_conflicts()` (excluding `agy-scope`'s own hooks, recommending `PostToolUse` or `{"decision":"allow"}`), `_check_ssd_write_amp()`, `_check_runtime_env()` (MITM proxy + Windows `USERPROFILE` `!` check), and `snapshot_language_server_log()` (timestamped backups to `log_snapshots/` or custom `backup_dir`), all wired into `run_doctor()`.
  - `scripts/storage_and_bloat.py` (+114 lines) — Added `write_amp_warnings` (`task_log_write_amp` for `task-*.log >= 5 MiB` and `squirrel_pending_update` for `com.google.antigravity.ShipIt/pending/Antigravity.zip`).
- **Added:**
  - `tests/test_dec15_doctor_diagnostics.py` (6 tests).

#### B. KV-Cache Wipe, Cold-Resume & Multimodal Inline Media Bloat Guards
**Forum Threads Addressed:**
- [`#214056`](https://discuss.ai.google.dev/t/design-bug-antigravity-2-40-0-using-different-models-for-orchestrator-and-executor-pick-a-faster-cheaper-model-is-counterproductive-wipes-kv-cache-costs-more-credits-degrades-quality-and-is-forced-on-carbon-medium/214056), [`#213936`](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-prompt-cache-discarded-on-plan-execute-handoff-and-same-model-turns-plus-late-compaction-4-44m-re-billed-uncached-tokens-in-31-min/213936) — Split Orchestrator/Executor model handoffs (`enter_plan_mode` / `exit_plan_mode`) wiping KV cache (`cache_read_tokens = 0`) and cold-resuming >200K threads after >=300s idle gaps.
- [`#212853`](https://discuss.ai.google.dev/t/bandwidth-bug-multimodal-sessions-re-upload-inline-video-image-blobs-on-every-turn-48-gib-week-600-1-up-down-ratio/212853), [`#214057`](https://discuss.ai.google.dev/t/antigravity-re-sends-every-image-and-video-on-every-turn-47-to-59-s-on-working-with-10-mb-of-media-in-the-history/214057) — Inline Base64 image/video blobs re-uploaded every turn causing `47–59s` stalls and ~48 GiB/week upload bloat.

- **Modified:**
  - `scripts/transcript_metrics.py` — Added:
    1. **Plan/Execute split-model KV-cache wipe detection:** Sets `latest_model_switch.plan_execute_split_wipe`, `rebilled_tokens`, `plan_mode_tool`, `cache_miss_attribution.cause = "plan_execute_split_model"`, `why_changed.kind = "plan_execute_split_wipe"`, and alerts recommending keeping the same model across Plan/Execute.
    2. **Cold-resume large-thread guard:** Alerts when resuming a `>= 200K`-token thread after a `>= 300s` idle gap (both live idle and completed-turn gaps), recommending `/compact` before hitting 300K–500K re-billing.
    3. **Inline media bloat guard:** Tracks `inline_media_count` and `inline_media_bytes` across `inline_data` / `inlineData` payloads and alerts at `>= 4 MiB` with `/compact` guidance citing 47–59s re-upload stalls.
  - `scripts/hook_runner.py` — Surfaces split-model KV-cache wipes, cold-resume large-thread warnings, and inline media bloat alerts in `handle_pre_invocation` (including early invocations).
- **Added:**
  - `tests/test_dec15_cache_media_guards.py` (8 tests).

#### C. Quota Compression Ratio & Idle-Drain Anomaly Telemetry
**Forum Threads Addressed:**
- [`#210009`](https://discuss.ai.google.dev/t/paid-us-ultra-20x-199-99-mo-stuck-on-1-3-weekly-pool-forum-points-to-google-one-google-one-says-cannot-sync-case-6-7893000041894/210009), [`#206677`](https://discuss.ai.google.dev/t/quota-issue-weekly-limit-exhausted-too-fast-on-google-ai-pro-5-hour-reset-unusable/206677), [`#210771`](https://discuss.ai.google.dev/t/formal-complaint-severe-and-abrupt-quota-reduction-in-google-antigravity-for-gemini-pro-subscribers/210771) — Weekly-to-5h pool ratio compressed to `<= 5.0x` (e.g., `~4.0x` on Pro / bugged Ultra accounts vs. `15x–20x` baseline).
- [`#211332`](https://discuss.ai.google.dev/t/unannounced-unacceptable-change-anti-gravity-quotas-now-shared-across-google-one-family-group/211332), [`#201463`](https://discuss.ai.google.dev/t/idle-quota-drain/201463), [`#214119`](https://discuss.ai.google.dev/t/ai-quota-antigravity-usage-shared-across-google-family-after-switching-from-jio-18-month-offer-to-a-ai-pro-plan/214119) — Quota drops with `0` local turns (e.g., Google One Family Group shared-pool drain or remote session consumption).

- **Modified:**
  - `scripts/quota_collector.py` (+479 lines) — Added `compute_quota_anomalies()` computing `weekly_to_5h_ratio`, `pool_compression_alert` (triggered when ratio `<= 5.0x`), `pool_compression_detail`, `idle_drain_detected` (triggered on `>= 2%` drop with `local_turns_since_prev == 0`), `idle_drain_detail`, and per-pool `by_pool` breakdowns; integrated into `compute_weekly_quota_summary()`.
  - `ui/viewer.html` (+656 lines) — Added dual 5h (`quotaBand5h`) and 7d (`quotaBand7d` / `quotaWeeklyPills`) quota bands plus `quotaRatioPill` and `quotaAnomaliesRow` rendering `Pool Compressed` and `Idle Drain Detected` badges.
- **Added:**
  - `tests/test_dec15_quota_telemetry.py` (6 tests).

---

## 2. Test Verification Ledger

**Full Suite Result:** **389 tests passing** across **39** test modules (`0` failures, `0` errors).

### New Test Modules Added in Dec 12–15 Wave (34 tests across 6 new files)

| Test File | Tests | Scope |
|---|---:|---|
| `tests/test_inference_engine_insights.py` *(committed `bdcf28eb`)* | 4 | Inference engine latency & telemetry insights |
| `tests/test_search_grounding_limits.py` | 3 | Varied-query `search_web` 429 detection, `PostToolUse` warning, parallel search fan-out |
| `tests/test_dec14_upstream_upgrades.py` | 7 | Date-gated Gemini 4 `1.25x` cache write, cache ROI, `omni-1.1` deprecation, `plan_execute_handoff`, `run_workflow`/sharded `swarm`, `subagent_ledger` cache |
| `tests/test_dec15_doctor_diagnostics.py` | 6 | Turbo `PreToolUse` hook conflicts, SSD `O_TRUNC`/Squirrel write-amp checks, MITM proxy & `USERPROFILE` `!` checks, `language_server.log` snapshots |
| `tests/test_dec15_cache_media_guards.py` | 8 | Plan/Execute split-model KV-cache wipe, cold-resume `>=200K`/`>=300s` guard, `>=4 MiB` inline media bloat guard, `PreInvocation` hook surfacing |
| `tests/test_dec15_quota_telemetry.py` | 6 | Weekly-to-5h `<=5.0x` pool compression alert, zero-local-turn idle drain detection, weekly summary integration, `viewer.html` UI hooks |

### Complete Test Suite Breakdown (39 Modules, 389 Tests)

| Module | Count | Module | Count |
|---|---:|---|---:|
| `test_active_session.py` | 4 | `test_latency_breakdown.py` | 4 |
| `test_agy_scope.py` | 58 | `test_learned_guides_and_why_changed.py` | 4 |
| `test_core_alerts.py` | 21 | `test_loop_and_fork_fixes.py` | 10 |
| `test_cross_repo_improvements.py` | 13 | `test_p0_fixes.py` | 9 |
| `test_dec14_upstream_upgrades.py` | 7 | `test_p0_p1_audit_fixes.py` | 13 |
| `test_dec15_cache_media_guards.py` | 8 | `test_p1_upgrades.py` | 5 |
| `test_dec15_doctor_diagnostics.py` | 6 | `test_pane_state.py` | 4 |
| `test_dec15_quota_telemetry.py` | 6 | `test_patterns_and_scan.py` | 19 |
| `test_degraded.py` | 5 | `test_pricing_deprecations.py` | 10 |
| `test_diagnostics.py` | 3 | `test_quota_collector.py` | 3 |
| `test_durable_ssd_cache.py` | 5 | `test_releases_and_plugin110.py` | 7 |
| `test_fanout_detectors.py` | 10 | `test_search_grounding_limits.py` | 3 |
| `test_fix_hooks.py` | 37 | `test_server_stamp.py` | 2 |
| `test_fix_metrics.py` | 22 | `test_storage_and_bloat.py` | 2 |
| `test_fix_pkg.py` | 17 | `test_swarm_reliability_upgrades.py` | 8 |
| `test_fix_servers.py` | 20 | `test_ui_and_server_polish.py` | 4 |
| `test_golden_analyze.py` | 2 | `test_upstream_tracker.py` | 7 |
| `test_hardening.py` | 13 | `test_weekly_report.py` | 3 |
| `test_incremental_prefix_tail.py` | 4 | `test_worker_health.py` | 7 |
| `test_inference_engine_insights.py` | 4 | **TOTAL** | **389** |

---

## 3. Pending / Next-Step Checklist

- [ ] **Review & Commit Working Tree:** Stage and commit the 17 modified files and 8 new files (including `docs/UPDATE_LOG_DEC_2026.md`) once ready.
- [ ] **Re-run Secret & Hook Health Checks:** Run `scan_secrets` and `check_hooks_health` (since `hooks.json` was updated with `run_workflow`) before pushing.
- [ ] **Sync Installed Plugin Copy:** If running `agy-scope` from `~/.gemini/config/plugins/agy-scope`, sync/reinstall the updated plugin files and restart the MCP/sidecar server so the new `viewer.html`, `doctor.py`, and hook checks are active.
- [ ] **Push to GitHub (on explicit user approval):** Run `pre_release_gate` and push `main` to `origin` when requested.
- [ ] **Next Upstream Sync:** Re-run `python3 scripts/sync_upstream_docs.py` after Hub `v2.41.0` / CLI `v1.5.31` entries land in the upstream feed to track the `v2.41.0` SSD write-amp hotfix status (`#214156`).


---

## 4. Dec 15 Post-Implementation Audit Fixes & Live `doctor.py` Verification

### Audit Fixes Applied (Dec 15)
- **`ui/viewer.html` (`#backToParentBtn` & `#toggleAlertsBtn`)**:
  - Unified forked-session `"View Parent"` navigation into the single `addEventListener('click', ...)` handler via `dataset.forkedFrom` so the permanent listener no longer overrides `onclick` and resets `followLatest = true`.
  - Gated `#toggleAlertsBtn` on `moreCount > 0 || (showAllAlerts && alerts.length > collapsedVisible.length)` so it never renders `"Show 0 more alerts"`.
- **`scripts/hook_runner.py` & `hooks.json`**:
  - Added `search_web` to `POST_TOOL_USE_TOOLS` and the `hooks.json` `PostToolUse` matcher so `search_web_429` warnings are reachable in production.
- **`scripts/transcript_metrics.py`**:
  - Tightened `_DATA_URI_B64_RE` to `[A-Za-z0-9+/=]+` (dropped `\s`) so trailing prose is not counted into `inline_media_bytes`.
- **`scripts/doctor.py`**:
  - Redacted `userinfo@` in `local_proxies` before printing `HTTP_PROXY`/`HTTPS_PROXY` env vars.
- **`scripts/storage_and_bloat.py`**:
  - Added `zip_path.parent.is_symlink()` check and `follow_symlinks=False` on `zip_path.stat()`.
- **`scripts/quota_collector.py`**:
  - Excluded `bool` from `isinstance(..., (int, float))` in `_extract_pool_remaining_pct`.
- **`docs/ANTIGRAVITY_FORUM_DEEP_DIVE_DEC_2026.md`**:
  - Replaced absolute local `file://` link to `UPDATES.md` with relative `upstream-tracker/UPDATES.md`.

### Live `doctor.py` Verification on This Machine
- **Plugin Install**: `/home/dev/.gemini/config/plugins/agy-scope` is a symlink directly to `/home/dev/agy-scope` (all edits are live immediately).
- **22 checks total (`20 ok`, `2 warn`, `ok: true`)**:
  - `turbo_hook_conflicts` (`warn`): Detected `antigravity-qa` (`~/.gemini/config/plugins/antigravity-qa/hooks.json`, `matcher=.*`) on `PreToolUse`.
  - `ssd_write_amp` (`warn`): Detected 6 large `task-*.log` files on disk (`task-104.log` 24.61 MB, `task-6.log` 19.11 MB, `task-263.log` 16.54 MB, `task-17.log` 16.22 MB, +2 more).
  - `runtime_env` (`ok`): No injected local MITM proxy env vars or `!` in `USERPROFILE`.

---

## 5. 2026-12-15 — Swarm Hardening Wave (working tree)

**Summary:** Parallel audit of every module against real local transcripts (1,798 sessions; 18,839 real `run_command` calls), followed by targeted fixes. **Test suite: 389 → 510 tests** (46 modules) — 121 new regression tests in 7 new `tests/test_swarm_*.py` files.

### A. Telemetry Accuracy (`transcript_metrics.py`, `latency_breakdown.py`, `telemetry_learner.py`)
- **Subagent parent/child inversion:** a subagent's `[Message] sender=<parent>` was counted as a *child*, so 1,115 sessions reported subagents; only 144 actually have them. The spawning parent is now excluded via `brain/<parent>/.system_generated/subagents/<child>.json`.
- **Unbilled planner attempts:** blocked/errored `PLANNER_RESPONSE` nodes with no usage zeroed live context and counted as loop steps/spikes; they are now skipped (fast path, incremental totals and analyzer).
- **Latency breakdown >100%:** out-of-order steps (parallel tool calls, subagent results) double-counted wall time in 252 / 1,798 sessions; gaps are now clamped to a monotonic clock.
- **Missed capacity errors:** 413 generic-step HTTP 503 capacity errors were not counted; now included (and rolled up from subagents).
- Also: JSON-quoted tool args unwrapped (roles, handoff `files_touched`, `kill_all`), raw `U+0085`/`U+2028` no longer splits JSONL records, nanosecond timestamps parse on Python 3.10, model-table windows widen when the transcript proves them too small (an explicit `AGY_COMPACTION_CEILING` still wins), and `record_new_turns` keeps the analyzer's date-gated cost.
- **Telemetry tool-streak race:** `record_and_check_tool_streak` now takes `BEGIN IMMEDIATE` before reading, so parallel `PreToolUse` calls cannot lose increments.

### B. Hook False Positives & Delivery (`hook_runner.py`, `fanout_detectors.py`, `subagent_ledger.py`)
- **Command-position analysis** for the daemon/noisy guards (shell segments, heredoc bodies dropped, quotes masked, `npx`/`nohup`/`sudo` unwrapped): over 18,839 real commands, false daemon asks **36 → 0** and noisy asks **440 → 375** (e.g. `ps aux | grep "next dev"`, `pip install uvicorn`, `git commit -m "fix pytest"` no longer trigger).
- An approved `ask` no longer re-queues the same warning in `PostToolUse` and is still timed; `search_web` results that merely *mention* 429 no longer warn, and real 429 alerts survive the mid-turn filter.
- Wide `StartLine`/`EndLine` ranges on short files are allowed; warning-dedup failures emit instead of dropping popped warnings; killed-subagent ledger entries re-check TTL in long-lived processes; read paths never create the Antigravity home.
- Fan-out detectors ignore launches from separate user requests and kill-and-relaunch retries; finished stragglers go quiet.

### C. Servers (`mcp_server.py`, `sidecar_server.py`)
- **MCP protocol:** NaN/Infinity tool values and ids produced invalid JSON — all output is now strict JSON; invalid ids/methods return `-32600`, batches are answered as arrays, unknown resources use `-32002`, internal errors use `-32603` without killing the server, and stray `print()`s can no longer corrupt the stdio stream.
- Boolean args reject truthy strings (`"false"`), `days`/`user_note` are type-checked, handoff caching no longer serves a stale result for different `files_touched`, and concurrent storage scans/dashboard builds are coalesced (single-flight).
- **Sidecar concurrency:** 16 concurrent `/api/tool` requests went from **8 × 504 → 16 × 200 in 1.7 s**; calls beyond 16 in flight get `503` instead of an unbounded backlog, slots are released when a tool raises, `SIGTERM` exits cleanly, and responses add `Referrer-Policy: no-referrer`.

### D. Pricing & Quota (`pricing_and_cost.py`, `quota_collector.py`)
- **`gemini-omni-1.1-flash` mispriced** at the generic Flash rate (a fifth of Omni); all Omni versions now resolve to Omni pricing, and every built-in needle resolves to its own entry.
- Custom pricing: the most specific key wins regardless of file order; negative/NaN rates are rejected. Billing dates use the UTC day.
- Quota windows: rolling reset-time drift on idle pools is no longer a new window (weekly window counts, calibration, idle-drain detection); torn tail lines, long snapshot lines, a backwards clock and NaN/overflow runways are handled.

### E. Doctor, Storage, Diagnostics, Upstream Sync & Installers
- `doctor.py`: non-UTF-8 `hooks.json`/settings no longer crash; a crashing check becomes `warn`; new `--strict` (exit `0` pass / `1` FAIL / `2` warnings with `--strict`); hidden homes are reported; disabled plugins skipped in the Turbo hook check.
- `storage_and_bloat.py`: idle large task logs are not write-amp warnings; overlapping homes are deduped by inode; symlink loops are safe. `diagnostics.py`: issue titles are scrubbed and the URL budget applies to the encoded length.
- `sync_upstream_docs.py`: Atom `rel="alternate"` links, HTML entity unescaping, ANSI stripping, and an empty parse is an error that preserves prior docs.
- **`install.ps1` junction deletion:** `-Uninstall` on a junctioned developer checkout ran `Remove-Item -Recurse` and deleted the *linked repository's* contents; links are now removed without recursion and never git-pulled or rewritten. `install.sh` mirrors this; `--purge-data` requires `--uninstall` (any order) and also removes the diagnostics error log.
- **Benchmark wrote into the live home:** `benchmark_agy_scope.py` created `plugin_data/agy-scope/agy_scope_stats.db` in the real Antigravity home and read live quota/pricing; it (and `benchmark_ab.py`) now redirect `ANTIGRAVITY_HOME`/`PLUGIN_DATA` and disable WSL discovery and background refresh.

### F. Dashboard (`ui/viewer.html`, `titlebar_companion.mjs`)
- New static/node checks: inline scripts and the companion parse, every `getElementById` target exists with no duplicate ids, transcript-derived strings are `esc()`-escaped, `hidden` wins over CSS, reduced-motion is respected, polling backs off, icon buttons have accessible names, and formatting helpers tolerate null/NaN/hostile input.

### New Test Modules (121 tests)

| Test File | Tests | Scope |
|---|---:|---|
| `tests/test_swarm_transcript_metrics.py` | 22 | Unbilled planner nodes, parent/child, quoted args, `U+0085`, Py3.10 timestamps, ceiling widening |
| `tests/test_swarm_quota_pricing.py` | 24 | Custom/Omni pricing, UTC dates, reset drift, torn lines, latency >100%, generic 503s, benchmark isolation |
| `tests/test_swarm_servers.py` | 21 | MCP JSON-RPC codes, strict JSON, arg validation, caching/coalescing, sidecar backlog/SIGTERM |
| `tests/test_swarm_doctor_storage.py` | 21 | Doctor robustness & exit codes, storage dedupe, diagnostics scrubbing, upstream parsing, installers |
| `tests/test_swarm_hooks.py` | 19 | Daemon/noisy command parsing, ask/PostToolUse dedupe, 429 detection, ledger TTL, fan-out |
| `tests/test_swarm_ui.py` | 12 | Viewer/companion static + node checks |
| `tests/test_swarm_integration.py` | 2 | Parent-sender exclusion, parallel tool-streak increments |

### Docs
- `README.md`, `ROI_AND_BENCHMARK.md`, `skills/agy-scope/SKILL.md`, `rules/AGENTS.md` re-verified against code: learned-gap default corrected (`40s` → `120s`), Argon `1M` ceiling, EOF chunking/whole-file reads documented as `PreToolUse` denies, loopback Language Server quota polling disclosed, doctor `--strict`/exit codes, `--purge-data` scope, and 9 previously undocumented env vars added; non-reproducible benchmark numbers marked.
