# agy-scope

**Stop burning quota to silent cache evictions, tool bloat, and runaway loops.**

`agy-scope` is a 100% local, zero-API-key context window, KV prompt-cache TTL, and quota/cost profiler for **Google Antigravity (Desktop, IDE, and CLI)**. It reads `transcript.jsonl` directly—no proxies, no OAuth, no API keys, and no external Python packages. The hooks, MCP server and side-pane sidecar never contact the internet; their only RPC is a loopback (`127.0.0.1`) poll of the running Antigravity Language Server for quota pools (debounced, sub-second timeout). The only parts that reach the internet are the maintainer-only [upstream docs tracker](#upstream-docs--releases-tracker), which you never need to run, and the [update check](#staying-up-to-date), which runs only when you ask for it (`doctor.py --check-updates`) or opt in (`AGY_SCOPE_UPDATE_CHECK=1`).

---

## What It Helps With

- **Stretch your quota (protect prompt-cache hits):** Tracks your live KV-cache warmth (learned per-model idle-gap threshold — `120s` until enough local history exists — plus the `5m` RAM cliff, `19m` expiry, and Gemini 4's `12h` durable SSD cache) and warns before cache-busting actions like mid-session model switches, plan-mode toggles, or blocking background commands.
- **Prevent sudden compaction & lost context:** Shows live token usage against model-aware ceilings (`128K` Flash, `200K` Claude/GPT, `512K` Gemini 4, `1M` Argon) and lets you generate a 1-click **Clean Handoff** summary before forced compaction.
- **Stop runaway loops & zombie subagents:** Flags `>=25`-step loops, denies the 4th identical tool call in a row, and blocks killed subagents/swarm workers from auto-resuming after a restart.
- **Avoid 60s/90s `unexpected EOF` edit retries:** Blocks (`PreToolUse` deny) un-chunked file writes/edits (`>150` lines or `>16 KB`) once context reaches `min(140K, 70% of the ceiling)`, telling the agent to split them.
- **Spot bloat & track real cost:** Audits bloated rules (`AGENTS.md` / `GEMINI.md`), noisy MCP tool schemas, whole-file reads, disk storage (`brain/`, `browser_recordings/`), USD session cost, cache savings, and TPS (`tok/s`).

---

## How to Install

**Requirements:** Google Antigravity (Desktop, IDE, or CLI) and Python 3.10+. No `pip install` or API keys needed.

### macOS / Linux / WSL
```bash
git clone https://github.com/quadespressos/agy-scope.git ~/.gemini/config/plugins/agy-scope
# Then (optional) run the installer from the clone: verifies git + Python 3.10+ and runs doctor.
# Re-running it later updates the install with a fast-forward pull.
bash ~/.gemini/config/plugins/agy-scope/install.sh
```

### Windows (PowerShell)
```powershell
git clone https://github.com/quadespressos/agy-scope.git "$env:USERPROFILE\.gemini\config\plugins\agy-scope"
# Then run the installer from the clone: finds Python 3.10+ (python, python3 or the `py -3` launcher),
# rewrites the plugin's "python3" commands to match, and runs doctor. Re-run it later to update.
& "$env:USERPROFILE\.gemini\config\plugins\agy-scope\install.ps1"
```
On Windows the installer rewrites `python3` in `mcp_config.json`, `hooks.json`, `gemini-extension.json` and `sidecars/monitor/sidecar.json` of the installed copy. When updating, it only undoes that exact rewrite before pulling; if those files carry other local edits it stops and asks you to commit or stash them.

### Self-Check Diagnostic (`scripts/doctor.py`)
Verify your Python version, JSON configs, Antigravity home discovery, rule bloat, legacy plugin conflicts, and hook kill-switches:
```bash
python3 ~/.gemini/config/plugins/agy-scope/scripts/doctor.py [--json] [--strict] [--workspace PATH]
```
Exit codes: `0` = pass (warnings allowed), `1` = at least one FAIL, `2` = warnings only with `--strict`. The installers exit with doctor's code.

### Without Git (ZIP)
1. Click **Code → Download ZIP** (or download the latest Release ZIP).
2. Extract it so `plugin.json` sits directly inside:
   - macOS / Linux / WSL: `~/.gemini/config/plugins/agy-scope/plugin.json`
   - Windows: `%USERPROFILE%\.gemini\config\plugins\agy-scope\plugin.json`

### Finish Setup
1. Restart Antigravity.
2. Open **Customizations → Installed** and verify **AGY Scope** is enabled.

### Staying Up to Date
- **What's new:** see [CHANGELOG.md](./CHANGELOG.md). Every release is tagged `vX.Y.Z` on GitHub; use **Watch → Custom → Releases** on the repo to be notified.
- **Check now:** `python3 ~/.gemini/config/plugins/agy-scope/scripts/doctor.py --check-updates`. This runs `git ls-remote` for git installs, or the GitHub releases API for ZIP installs. It is the only doctor option that uses the network.
- **Get told automatically (opt-in):** set `AGY_SCOPE_UPDATE_CHECK=1`. At most once a week, SessionStart starts a detached background check. When a newer release exists, the dashboard shows a banner and the agent mentions it once at session start.
- **Offline reminder (default):** without the opt-in, a git install that hasn't contacted its remote in 30+ days gets a one-line "run install.sh to update" reminder. Nothing is fetched to produce it.
- Doctor always shows the installed version (`agy_scope_version`), and the installers print `vOLD -> vNEW` after an update.

### Update or Uninstall
- **Update:** `bash ~/.gemini/config/plugins/agy-scope/install.sh` (or `install.ps1` on Windows, or `git -C ~/.gemini/config/plugins/agy-scope pull`). A symlinked/junctioned developer checkout is never pulled or rewritten; the installer only runs doctor.
- **Uninstall:** `bash ~/.gemini/config/plugins/agy-scope/install.sh --uninstall` (or `install.ps1 -Uninstall` on Windows), then restart Antigravity. If the install is a symlink/junction, only the link is removed (the linked checkout is untouched). Uninstall keeps AGY Scope's local state files and lists them: in `$ANTIGRAVITY_HOME`, `~/.gemini/antigravity-insiders/` and `~/.gemini/antigravity/` that is the `agy_scope_*` files, the hook state files `inflight_tools.json` / `tool_timings.jsonl` / `pre_invocation_dedup.json`, and everything in `plugin_data/agy-scope/` (stats DB, UI prefs), plus the diagnostics log `~/.agy-scope/recent_errors.json`. Add `--purge-data` (`-PurgeData` on Windows; only valid with uninstall) to delete them too. A non-default `PLUGIN_DATA` location is not discovered by the installer.

---

## How to Use It

### 1. Automatic Guardrails (Zero Setup)
Once enabled, lifecycle hooks run automatically in every session:
- **On session start:** Audits rule/MCP tool bloat and opens the live side-pane dashboard on turn 1.
- **Before each turn:** Surfaces a compact one-line status banner (tokens, cache hit %, model) and warns on cache misses, idle gaps, context spikes, or runaway loops.
- **Around tool calls (`PreToolUse` / `PostToolUse`):** Denies un-chunked large edits at high context, unsliced whole-file reads, full overwrites of existing `>=80`-line files, identical-call loops and killed-subagent restarts; asks before non-daemon servers/watchers, unfiltered test/lint/log commands, plan-mode toggles at `>=30K` context, and research subagents/swarm workers that would inherit a heavy parent model.

### 2. Ask Antigravity Directly
You can ask the agent in plain English anytime:
- *"Open AGY Scope dashboard for this session"* — opens the interactive side-pane HUD (`open_agy_scope`)
- *"Check my current context health and cache hit rate"* — returns live metrics (`get_context_health`)
- *"Prepare a clean handoff summary before compaction"* — generates a compact Markdown handoff (`prepare_clean_handoff`)
- *"Show my learned cache insights"* — shows per-model TTL thresholds & cache hit averages (`get_learned_insights`)
- *"Break down where wall-clock time went this session"* — splits latency into model wait, tool execution, capacity retries, and user think time (`get_latency_breakdown`)
- *"Which models are hitting 503/capacity errors?"* — shows per-model error rates across recent local transcripts and recommends a healthy fallback (`get_model_error_rates`)
- *"Reset the killed-subagents ledger"* — clears persisted killed subagent IDs (`reset_killed_subagents_ledger(confirm=True)`)
- *"Audit Antigravity storage bloat"* — read-only disk usage breakdown (`inspect_storage_bloat`)
- *"Give me my weekly usage report"* — sessions, cache-hit rate, estimated spend and per-model breakdown over 1–90 days (`get_weekly_report(days=7)`)

### 3. CLI Statusline (Optional)
Print a compact statusline for your terminal prompt or tmux bar:
```bash
python3 ~/.gemini/config/plugins/agy-scope/scripts/transcript_metrics.py --statusline --style pill
```
Available styles: `pill`, `bar`, `compact`. Other flags: `--roi [--days N]` (personal cache/cost ROI report, default 7 days), `--storage` (disk bloat audit), `--json`, `--conversation-id`, `--transcript-path`.

---

## Cross-Platform Discovery & Configuration
Automatically discovers Antigravity data directories across Linux (`~/.gemini/antigravity[-insiders]`, `$XDG_CONFIG_HOME`), macOS (`~/Library/Application Support/Antigravity*`), Windows (`%APPDATA%`/`%LOCALAPPDATA%`), and WSL2 (`/mnt/c/Users/<user>/.gemini/antigravity*`).

### Environment Overrides & Hook Controls
- `ANTIGRAVITY_HOME` / `GEMINI_HOME`: Override Antigravity data root
- `AGY_CONTEXT_WARN_TOKENS` (default `120000`), `AGY_CONTEXT_EOF_TOKENS` (default `140000`), `AGY_CONTEXT_URGENT_TOKENS` (default `160000`): these defaults apply to a `200K` ceiling; other ceilings scale to `60%` / `min(EOF, 70%)` / `80%` (an explicit warn/urgent value still wins). `AGY_COMPACTION_CEILING` overrides the per-model ceiling (min `10000`)
- `AGY_CACHE_TTL_CLIFF_S` (default `300`; RAM KV-cache cliff in seconds), `AGY_DURABLE_SSD_TTL_S` (default `43200`; Gemini 4 Neon/Carbon/Hydrogen durable cache), `AGY_LOOP_MAX_STEPS` (default `25`)
- `AGY_HOOKS_DISABLED=1` or creating a `hooks_disabled` file in your Antigravity home (e.g., `~/.gemini/antigravity-insiders/hooks_disabled`): Kill-switch that disables all AGY Scope lifecycle hooks (`SessionStart`, `PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse`, `Stop`)
- `AGY_SCOPE_UPDATE_CHECK=1`: Opt in to a weekly background check for new AGY Scope releases (dashboard banner + one SessionStart mention). Off by default; see [Staying Up to Date](#staying-up-to-date)
- `AGY_SCOPE_AUTO_OPEN=0`: Disable the turn-1 `open_agy_scope` auto-open reminder on `SessionStart`
- `AGY_SCOPE_USER_ONLY=1`: Render `PreInvocation` alerts inline to the user (`metadata.user_markdown`) without adding `<agy-scope>` tokens to model context (Quiet / Consumer Mode)
- `AGY_SCOPE_AUTO_DAEMON=1`: Auto-inject `IsDaemon: true` via `PreToolUse` `overwrite` for long-running servers/watchers instead of prompting
- `AGY_SCOPE_APP_HTML=/path/to/viewer.html`: Override the MCP App / sidecar HTML path for live UI iteration without restarting
- `AGY_ALLOW_WHOLE_READ=1`: Allow unsliced whole-file reads (>200 lines / >16 KB) without `PreToolUse` / `PostToolUse` guardrails
- `AGY_ALLOW_NOISY_CMD=1`: Allow unfiltered test/lint/log commands without `PreToolUse` / `PostToolUse` guardrails
- `AGY_ALLOW_LOOP=1`: Disable the 4x identical tool-call loop breaker in `PreToolUse`
- `AGY_ALLOW_FULL_OVERWRITE=1`: Allow `write_file(Overwrite=true)` on existing files >= 80 lines in `PreToolUse`
- `PLUGIN_DATA`: Directory for `agy_scope_stats.db` (default `<home>/plugin_data/agy-scope/`); `AGY_SCOPE_TELEMETRY_DIR`: Scrubbed local error log directory (default `~/.agy-scope`)
- `ANTIGRAVITY_SIDECAR_WEB_PORT` (default `8765`), `AGY_SCOPE_SIDECAR_BIND_BACKOFF_S` (default `15`; delay before exiting when the port is taken, so a supervisor does not hot-loop)
- `AGY_SCOPE_NO_WSL_DISCOVERY=1`: Skip the WSL2 `/mnt/c/Users/*` home scan; `AGY_SCOPE_NO_BACKGROUND_REFRESH=1`: Never spawn the background model-error-rate refresh
- `AGY_TOKEN_SAVER_METRICS`: Path to an `antigravity-token-saver` `metrics.jsonl` to show in the dashboard (default: that plugin's install dir)
- `AGY_SCOPE_REPO`: Clone URL used by `install.sh` / `install.ps1`
- Custom pricing: place `agy_scope_pricing.json` in your Antigravity home (`{"model-substring": [input_per_1m, cached_per_1m, output_per_1m, "Label"]}` or `{"model-substring": {"input": .., "cached_read": .., "output": .., "label": ..}}`). The longest matching key wins; negative/NaN rates are ignored; edits are picked up within 30 s

## Verification & Benchmarks
```bash
python3 -m unittest discover -s tests -v
python3 scripts/benchmark_agy_scope.py --json
python3 scripts/benchmark_ab.py   # A/B ablation: real hooks with AGY_HOOKS_DISABLED=1 vs. enabled
```
The A/B benchmark runs synthetic scenarios through the real hook entrypoint in both arms; its "tokens saved" figures are per-scenario estimates, not measured usage.

See [ROI_AND_BENCHMARK.md](./ROI_AND_BENCHMARK.md) for detailed token/cache math and benchmark numbers.

## Opt-in / Safety Notes
- **Title-bar CDP companion** (`titlebar_companion.mjs`, `--setup-cdp`) is **off by default**. Set `AGY_SCOPE_TITLEBAR=1` to let `SessionStart` spawn it. It injects JS into the IDE renderer over a local CDP port; enable only if you accept that.
- `PreToolUse` is registered in `hooks.json` (grouped matcher/hooks); every `deny`/`ask` carries a non-empty `reason`.
- Killed-subagent ledger entries expire after 7 days; writes are file-locked. `reset_killed_subagents_ledger` requires `confirm=true` (call only on explicit user request).
- Pending warnings are deduplicated by a unique index and popped by row id (no lost warnings under parallel tool calls); SQLite writes use a 1.5 s busy timeout and the MCP server's read-only queries use 0.5 s, so a locked DB degrades instead of stalling a hook.
- **Side-pane sidecar security** (`scripts/sidecar_server.py`): binds to `127.0.0.1` only (port `8765` by default); rejects requests whose `Host` (and `Origin`, when sent) is not `127.0.0.1:<port>` / `localhost:<port>` (DNS-rebinding guard); data endpoints require the per-launch token in the `X-Sidecar-Token` header with `Content-Type: application/json` (no `?token=` query parameter). The token comes from `ANTIGRAVITY_SIDECAR_UI_TOKEN` or, if unset, a random 256-bit value generated at startup. `POST /api/tool` only runs an allowlist of dashboard tools, with a 256 KB body cap, a 15 s per-call timeout (`504`) and at most 16 calls in flight (`503` beyond that). Responses carry a strict CSP, `nosniff` and `no-referrer`, and are always strict JSON (NaN/Infinity become `null`). It only reads local transcript/stats data (its writes are UI prefs and the killed-subagent ledger reset).

## Upstream Docs & Releases Tracker
**Maintainer-only.** `scripts/sync_upstream_docs.py` is the only part of this repo that uses the network (it fetches public docs, RSS feeds and the GitHub API; set `GITHUB_TOKEN` to avoid rate limits). It is never run by the hooks, the MCP server or the sidecar, and end users never need it. Fetched text is escaped and only `http(s)` links are rendered into the generated Markdown.

Keep `agy-scope` aligned with new Google Antigravity docs, changelogs, Gemini API model/pricing specs, GitHub releases, and engineering blog posts:

```bash
python3 scripts/sync_upstream_docs.py          # Sync all sources -> docs/upstream-tracker/{CATALOG,UPDATES}.md
python3 scripts/sync_upstream_docs.py --check  # CI/cron check, writes nothing
```
`--check` exit codes: `0` = up to date and every source fetched, `2` = upstream changes detected, `3` = no changes detected but one or more sources failed to fetch (offline / rate-limited — the result is unreliable). A failed source never overwrites its previously recorded state.

See [docs/upstream-tracker/CATALOG.md](./docs/upstream-tracker/CATALOG.md) for the full indexed catalog and [docs/upstream-tracker/UPDATES.md](./docs/upstream-tracker/UPDATES.md) for the prioritized `agy-scope` optimization queue.

## License
MIT — see [LICENSE](./LICENSE).
