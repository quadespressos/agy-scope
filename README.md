# agy-scope

**Stop burning quota to silent cache evictions, tool bloat, and runaway loops.**

`agy-scope` is a 100% local, zero-API-key context window, KV prompt-cache TTL, and quota/cost profiler for **Google Antigravity (Desktop, IDE, and CLI)**. It reads `transcript.jsonl` directly—no proxies, no OAuth/RPC polling, and no external Python packages. The hooks, MCP server and side-pane sidecar never make network requests (the only exception is the maintainer-only [upstream docs tracker](#upstream-docs--releases-tracker), which you never need to run).

---

## What It Helps With

- **Stretch your quota (protect prompt-cache hits):** Tracks your live KV-cache warmth (`40s` learned gap, `5m`, and `19m` TTL cliffs) and warns before cache-busting actions like mid-session model switches, plan-mode toggles, or blocking background commands.
- **Prevent sudden compaction & lost context:** Shows live token usage against model-aware ceilings (`128K` Flash, `200K` Claude/GPT, `512K` Gemini 4) and lets you generate a 1-click **Clean Handoff** summary before forced compaction.
- **Stop runaway loops & zombie subagents:** Flags `>=25`-step loops, `4x` repeated tool calls, and blocks killed subagents/swarm workers from auto-resuming after a restart.
- **Avoid 60s/90s `unexpected EOF` edit retries:** Nudges the agent to chunk large file edits (`>150` lines or `>16 KB`) when context is high (`>=140K` or `>=70%` ceiling).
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
python3 ~/.gemini/config/plugins/agy-scope/scripts/doctor.py
```

### Without Git (ZIP)
1. Click **Code → Download ZIP** (or download the latest Release ZIP).
2. Extract it so `plugin.json` sits directly inside:
   - macOS / Linux / WSL: `~/.gemini/config/plugins/agy-scope/plugin.json`
   - Windows: `%USERPROFILE%\.gemini\config\plugins\agy-scope\plugin.json`

### Finish Setup
1. Restart Antigravity.
2. Open **Customizations → Installed** and verify **AGY Scope** is enabled.

### Update or Uninstall
- **Update:** `bash ~/.gemini/config/plugins/agy-scope/install.sh` (or `install.ps1` on Windows, or `git -C ~/.gemini/config/plugins/agy-scope pull`)
- **Uninstall:** `bash ~/.gemini/config/plugins/agy-scope/install.sh --uninstall` (or `install.ps1 -Uninstall` on Windows), then restart Antigravity. Uninstall keeps AGY Scope's local stats/state files (`agy_scope_*.db` / `agy_scope_*.json` in your Antigravity home, e.g. `~/.gemini/antigravity-insiders/`) and lists them; add `--purge-data` (`-PurgeData` on Windows) to delete them too.

---

## How to Use It

### 1. Automatic Guardrails (Zero Setup)
Once enabled, lifecycle hooks run automatically in every session:
- **On session start:** Audits rule/MCP tool bloat and opens the live side-pane dashboard on turn 1.
- **Before each turn:** Surfaces a compact one-line status banner (tokens, cache hit %, model) and warns on cache misses, idle gaps, context spikes, or runaway loops.
- **Around tool calls:** Guards against un-chunked large edits at high context, non-daemon background servers, and killed-subagent restarts.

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

### 3. CLI Statusline (Optional)
Print a compact statusline for your terminal prompt or tmux bar:
```bash
python3 ~/.gemini/config/plugins/agy-scope/scripts/transcript_metrics.py --statusline --style pill
```
Available styles: `pill`, `bar`, `compact`.

---

## Cross-Platform Discovery & Configuration
Automatically discovers Antigravity data directories across Linux (`~/.gemini/antigravity[-insiders]`, `$XDG_CONFIG_HOME`), macOS (`~/Library/Application Support/Antigravity*`), Windows (`%APPDATA%`/`%LOCALAPPDATA%`), and WSL2 (`/mnt/c/Users/<user>/.gemini/antigravity*`).

### Environment Overrides & Hook Controls
- `ANTIGRAVITY_HOME` / `GEMINI_HOME`: Override Antigravity data root
- `AGY_CONTEXT_WARN_TOKENS` (default `120000`), `AGY_CONTEXT_EOF_TOKENS` (default `140000`), `AGY_CONTEXT_URGENT_TOKENS` (default `160000`), `AGY_COMPACTION_CEILING` (override ceiling)
- `AGY_CACHE_TTL_CLIFF_S` (default `300`; cache-cliff warning threshold in seconds), `AGY_LOOP_MAX_STEPS` (default `25`)
- `AGY_HOOKS_DISABLED=1` or creating a `hooks_disabled` file in your Antigravity home (e.g., `~/.gemini/antigravity-insiders/hooks_disabled`): Kill-switch that disables all AGY Scope lifecycle hooks (`SessionStart`, `PreInvocation`, `PostInvocation`, `PreToolUse`, `PostToolUse`, `Stop`)
- `AGY_SCOPE_AUTO_OPEN=0`: Disable the turn-1 `open_agy_scope` auto-open reminder on `SessionStart`
- `AGY_SCOPE_USER_ONLY=1`: Render `PreInvocation` alerts inline to the user (`metadata.user_markdown`) without adding `<agy-scope>` tokens to model context (Quiet / Consumer Mode)
- `AGY_SCOPE_AUTO_DAEMON=1`: Auto-inject `IsDaemon: true` via `PreToolUse` `overwrite` for long-running servers/watchers instead of prompting
- `AGY_SCOPE_APP_HTML=/path/to/viewer.html`: Override the MCP App / sidecar HTML path for live UI iteration without restarting
- `AGY_ALLOW_WHOLE_READ=1`: Allow unsliced whole-file reads (>200 lines / >16 KB) without `PreToolUse` / `PostToolUse` guardrails
- `AGY_ALLOW_NOISY_CMD=1`: Allow unfiltered test/lint/log commands without `PreToolUse` / `PostToolUse` guardrails
- `AGY_ALLOW_LOOP=1`: Disable the 4x identical tool-call loop breaker in `PreToolUse`
- `AGY_ALLOW_FULL_OVERWRITE=1`: Allow `write_file(Overwrite=true)` on existing files >= 80 lines in `PreToolUse`
- Custom pricing: place `agy_scope_pricing.json` in your Antigravity home (`{"model-substring": [input_per_1m, cached_per_1m, output_per_1m, "Label"]}`)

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
- **Side-pane sidecar security** (`scripts/sidecar_server.py`): binds to `127.0.0.1` only; rejects requests whose `Host` (and `Origin`, when sent) is not `127.0.0.1:<port>` / `localhost:<port>` (DNS-rebinding guard); data endpoints require the per-launch token in the `X-Sidecar-Token` header with `Content-Type: application/json` (no `?token=` query parameter). The token comes from `ANTIGRAVITY_SIDECAR_UI_TOKEN` or, if unset, a random 256-bit value generated at startup. It only reads local transcript/stats data.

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
