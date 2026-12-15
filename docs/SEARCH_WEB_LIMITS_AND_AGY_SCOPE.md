# `search_web` Limits, Mechanics, and AGY Scope Integration

**Date:** 2026-12-12  
**Context:** Live `HTTP 429: RESOURCE_EXHAUSTED` failures on `search_web` while main model quota (`Gemini 4` at 79.2%, `Claude` at 100%) remained healthy.

---

## 1. How `search_web` Works Under the Hood

In Antigravity, `search_web` is **not** a local scraper or a raw web-index client. It is a server-side call routed through the Antigravity Language Server (`search_web.go`) to CloudCode / Gemini's **Grounding with Google Search** backend (`google_search` tool):

1. **Query execution:** The Language Server sends the search query to the Gemini / CloudCode grounding backend.
2. **Search + synthesis:** The backend executes one or more Google Search queries, processes the retrieved snippets, and returns a **synthesized summary with redirect/citation links** (not raw HTML or verbatim page text).
3. **Context impact:**
   - The backend's internal search/synthesis tokens are **not** charged to your conversation's context window.
   - Only the **tool call arguments** and the **returned summary** enter your active conversation context.
   - However, when `search_web` fails or triggers a retry loop, **every retry re-sends the entire conversation prefix** (fresh/cached input + thinking + output tokens for that turn), which is where the real token burn comes from.

---

## 2. Total Limits & Why It Exhausts Separately from Chat Tokens

There are **two completely separate quota/rate-limit layers** at play:

### A. Your Model Quota Pools (Tracked by AGY Scope)
Observed via `GetUserStatus` / `qa_get_live_diagnostics`:
- **Gemini 4 pool:** ~`393.3M` Hydrogen-Medium weighted tokens (currently **79.23% remaining** during the `search_web` 429 outage).
- **Claude pool:** ~`5.00M` Sonnet-Medium weighted tokens per 5h window (currently **100% remaining**).

### B. Grounding with Google Search & Utility Rate Limits (Not Currently Tracked by AGY Scope)
Per the official Gemini API documentation (`gemini-api-guides/google-search.md` and `rate-limits.md`):
- **Default Paid Tier daily limit:** **1,500 requests per day (RPD)** per project (`generate_content_search_request_paid`) for Gemini 3 and newer models (requestable higher in Google AI Studio).
- **Monthly free allowance & overage:** **5,000 free search requests/month** shared across Gemini 3+ models, then **$14 per 1,000 search requests**.
- **Per-query billing/counting:** If a single prompt/call triggers multiple search queries, **each query** counts toward the limit.
- **Per-minute / concurrency burst limits (RPM / CloudCode shared backend):** Even before hitting a daily cap, parallel subagent/swarm bursts (e.g., 5–10 agents firing `search_web` concurrently) + background utility calls (note that `conversation_title.go` also hit `HTTP 429 RESOURCE_EXHAUSTED` at `23:27:41`) trip the backend's rate limiter and return:
  ```
  transport error (ResourceExhausted, HTTP 429): Resource has been exhausted (e.g. check quota).: RESOURCE_EXHAUSTED (code 429)
  ```

---

## 3. Observed 24-Hour Impact

From `antigravity-qa` 24h telemetry (`qa_get_usage_summary` at `2026-12-13T04:28Z`):
- **Total `search_web` calls:** `157`
- **Errors:** `112` (**71.3% error rate**)
- **Successful calls:** `45`
- **Wasted tokens on failed `search_web` turns:** **209,697 tokens** (**$0.67** API-equivalent cost)
- **Top retry loops:**
  - `dc4fa712`: `15x` consecutive `search_web` errors (`26,820` wasted tokens / `$0.10`)
  - `126db0eb`: `12x` consecutive errors (`32,644` wasted tokens / `$0.12`)
  - `e5d3f1ef`: `11x` consecutive errors (`19,409` wasted tokens / `$0.10`)
  - `a597e4fd`: `11x` consecutive errors (`19,061` wasted tokens / `$0.08`)

**Why existing AGY Scope loop detection missed this:**  
`transcript_metrics.py` triggers `Identical tool-call loop detected` only when the **exact same tool + arguments** repeat `>= 4x`. When an agent hits a `429` on `search_web`, it usually **tweaks the search query** on the next attempt—bypassing `repeated_tool_streak` while continuing to burn tokens on `HTTP 429`.

---

## 4. Should We Incorporate This into AGY Scope?

**Yes — high-ROI, low-complexity addition.** AGY Scope already tracks `quota_pools` (Gemini 4 / Claude), `error_retry` latency, and `repeated_tool_streak`, but it is blind to **tool-level 429 exhaustion** and **varied-argument retry loops**.

### Recommended Additions to AGY Scope
1. **Per-Tool Error & `429` Streak Detector (`PostToolUse` hook + `transcript_metrics.py`):**
   - Track consecutive errors **by tool name** (regardless of argument changes), specifically flagging `HTTP 429` / `RESOURCE_EXHAUSTED` on `search_web` (and other rate-limited tools).
   - After **2–3 consecutive `429` errors** on `search_web`, inject a `PostToolUse` warning:
     > `search_web quota/rate limit exhausted (HTTP 429). Stop retrying search_web in this turn; switch to local tools, wait for cooldown, or reduce parallel search fan-out.`
2. **Tool Call / Error / Wasted-Token Rollup (`get_context_health` & Side Pane UI):**
   - Surface `search_web` call count, error count, error %, and wasted tokens for the active session (and across subagents/swarm), matching the visibility `antigravity-qa` provides at the 24h level.
3. **Separate "Search Grounding" Status Indicator in Quota Panel:**
   - When `search_web` 429s are detected in the active session or LS log tail, show a `Search Grounding: Rate Limited (429)` badge next to the `Gemini 4` / `Claude` pool bars so users immediately understand why `search_web` is failing even when `Gemini 4` shows `79%` remaining.
4. **Swarm / Fan-out Guardrail:**
   - Warn in `fanout_detectors.py` when multiple parallel subagents issue `search_web` simultaneously (high risk of tripping per-minute grounding rate limits).

---

## 5. Reverse-Engineered Empirical Capacity (2026-12-13 Update)

Full scan of **14,987** `search_web` calls across **1,697** conversation transcripts (`/home/dev/.gemini/antigravity-insiders/brain/*/.system_generated/logs/transcript.jsonl`, 100.0% call-to-outcome match rate) shows your actual Antigravity `search_web` capacity is **~2,500 calls per reset window** — **not** a low RPM cap and **not** a 24-hour daily cap of 1,500.

### Observed Exhaustion Ceilings (~2,500 Backend Calls)
Non-429 `no summary returned from GenerateContent` errors still hit `GenerateContent` on the backend and count toward the quota. Summing `OK + ERR` before the first `HTTP 429` gives an almost identical ceiling across both December lockouts:

| Lockout Window (EST) | `OK` Calls | `ERR` (`no summary`) | Total Backend Calls | Outcome |
| :--- | :---: | :---: | :---: | :--- |
| **2026-12-12** `19:09:31` → `22:25:12` | `2,360` | `132` | **`2,492`** | `HTTP 429` |
| **2026-12-13** `10:50:31` → `13:21:46` | `2,461` | `28` | **`2,489`** (`2,495` w/ 6 in-flight `OK`) | `HTTP 429` |

### Burst & Rolling Peaks (Without `429`)
- **10 seconds:** `59` `OK` calls (`2026-12-12 15:02:54`)
- **60 seconds:** `168` `OK` calls (`2026-12-12 15:02:54`)
- **5 minutes:** `561` `OK` calls (`2026-12-13 12:58:14`)
- **1 hour:** `2,159` `OK` calls (`2026-12-12 21:31:24`)
- **5 hours:** `2,467` `OK` calls (`2026-12-13 10:50:31`)
- **24 hours:** `5,509` `OK` calls (`2026-12-12 13:21` → `2026-12-13 13:21`; `3,918` `OK` on `2026-12-12` alone)

### Reset / Lockout Behavior
- Once exhausted, `search_web` **hard-locks** (even isolated probe calls return `429`) rather than trickling back via a pure sliding window:
  - **2026-12-12:** First `429` at `22:25:12 EST`; still `429` at `00:23:05 EST` (5h 14m after `19:09:31`); recovered by the next attempt at `01:32:03 EST` (**3h 07m** after exhaustion / `06:00 UTC` = `01:00 EST` boundary).
  - **2026-12-01:** First `429` at `21:19:52 EST` (`391` `OK` calls that day); recovered by `23:52:36 EST` (**2h 33m** later).
- **Practical takeaway:** Budget **~2,450–2,500 `search_web` calls per ~3–5h window** (counting `no summary` errors), and expect a **~2.5–3 hour** hard lockout once `429` begins.
- **Plan-tier caveat:** The `~2,500`-call ceiling above was measured on an **Ultra (5x)** account (`~393.3M` weighted Gemini 4 token pool). Users on lower or different tiers (**Free / Pro / Team**) likely have **proportionally smaller** `search_web` grounding caps per window (and even on this account, `2026-12-01` hit `429` after `391` `OK` calls). Do not hardcode `2,500` as a universal cap across all plans without plan-tier context.

### Additional Reverse-Engineered Findings
- **Underlying Model & Binary Mechanics (`language_server` `1.0.20261213110032`):**
  - `third_party/jetski/cortex/core/tools/searchweb/search_web.go` contains `"failed to resolve search_web model"` — `search_web` resolves a dedicated utility/grounding Gemini model and calls `daily-cloudcode-pa.googleapis.com/v1internal:generateContent` with Google Search grounding.
  - Historical `HTTP 503: No capacity available for model gemini-3.5-flash-lite` errors on `search_web` (`375` total across transcripts; `53` on `2026-12-01`) identify `gemini-3.5-flash-lite` as the backend model. That also explains why `2026-12-01` hit `429` at `391` `OK` calls after a 34-minute idle gap (upstream `gemini-3.5-flash-lite` capacity/quota event, not a local 391-call cap).
  - `qa_hooks.jsonl` shows `search_web` `429`s fail in **`145–252ms`** with **zero client-side retry/backoff**.
- **Shared CloudCode Utility/Grounding Quota & Cross-Tool Isolation (`language_server.log` + transcripts):**
  - During the `2026-12-13` `search_web` lockout (`search_web.go:119`), `conversation_title.go:219` (auto-titling) and `v1internal:writeTrajectoryAcls` failed with the exact same `HTTP 429 RESOURCE_EXHAUSTED`, while main chat (`streamGenerateContent?alt=sse` with `Gemini 4` at `69.03%` and `Claude` at `100%`) succeeded.
  - Across all three lockout windows (`2026-12-01`, `2026-12-12/13`, `2026-12-13`), **zero** `429`s occurred on `PLANNER_RESPONSE`, `invoke_subagent`, `run_command`, `read_file`, or any other tool (`100%` isolated to `search_web`).
- **Reset Timing Mechanics:**
  - **Not** a fixed UTC boundary: Lockout 1 (`2026-12-01`) recovered by `04:52:36Z` (before `05:00Z`), whereas Lockout 2 (`2026-12-12/13`) was still `429` at `05:23:05Z` (past `04:00Z` and `05:00Z`).
  - Fits a **~2.0–2.5h hard cooldown** or **3–5h rolling window** (`2,492` calls in 5h before Lockout 2; `2,489` in 3h & 5h before Lockout 3), with only `1`–`6` in-flight `OK` calls slipping through during the 1–7s onset boundary.
- **Query Complexity Drives Silent Quota Burn (`no summary returned from GenerateContent`):**
  - `320` `search_web` calls returned `no summary returned from GenerateContent` (still hitting `GenerateContent` and consuming quota; `132` on Dec 12 + `2,360` `OK` = `2,492`; `28` on Dec 13 + `2,461` `OK` = `2,489`).
  - **`OR` count** drives a **10.2x** spike in `no summary` errors: `1.03%` (`0 ORs`) → `4.94%` (`5+ ORs`) → **`10.53%` (`10+ ORs`)**.
  - **Query length** drives a **25x** spike: `0.23%` (`<=40` chars) → `2.03%` (`81–120` chars) → **`6.12%` (`>160` chars`)**.
  - **`domain` filter** adds `1.5x` (`3.09%` vs `2.04%`); **parallel batch size** (`2`–`8+`) has no effect (`~1.9%–2.5%` flat).
  - **Optimization:** Keeping `search_web` queries `<=80` chars with `0–2 ORs` cuts wasted `no summary` quota burn from `6–10%` down to `<1%`.
- **Historical Token Waste from `429` Loops:**
  - Across all **1,703** transcripts (`14,991` `search_web` calls), **47 conversations** hit `search_web` `429`s, producing **122 pure-429 turns** that burned **6,893,621 tokens** (`851,881` uncached input + `5,958,521` cache_read + `83,219` output).
