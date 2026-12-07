# agy-scope

**Stop burning quota to silent cache evictions, tool bloat, and runaway loops.**

`agy-scope` is a 100% local, zero-API-key context window, KV prompt-cache TTL, and quota/cost profiler for **Google Antigravity (Desktop, IDE, and CLI)**. It reads `transcript.jsonl` directly—no proxies, no OAuth/RPC polling, and no external Python packages.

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
```

### Windows (PowerShell)
```powershell
git clone https://github.com/quadespressos/agy-scope.git "$env:USERPROFILE\.gemini\config\plugins\agy-scope"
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
- **Update:** `git -C ~/.gemini/config/plugins/agy-scope pull`
- **Uninstall:** Disable **AGY Scope** in **Customizations → Installed** and delete the `~/.gemini/config/plugins/agy-scope` folder.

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

### Environment Overrides
- `ANTIGRAVITY_HOME` / `GEMINI_HOME`: Override Antigravity data root
- `AGY_CONTEXT_WARN_TOKENS` (default `120000`), `AGY_CONTEXT_EOF_TOKENS` (default `140000`), `AGY_CONTEXT_URGENT_TOKENS` (default `160000`), `AGY_COMPACTION_CEILING` (override ceiling)
- `AGY_CACHE_GAP_SECONDS` (default `40`), `AGY_LOOP_MAX_STEPS` (default `25`)
- Custom pricing: place `agy_scope_pricing.json` in your Antigravity home (`{"model-substring": [input_per_1m, cached_per_1m, output_per_1m, "Label"]}`)

## Verification & Benchmarks
```bash
python3 -m unittest discover -s tests -v
python3 scripts/benchmark_agy_scope.py --json
```

See [ROI_AND_BENCHMARK.md](./ROI_AND_BENCHMARK.md) for detailed token/cache math and benchmark numbers.

## Opt-in / Safety Notes
- **Title-bar CDP companion** (`titlebar_companion.mjs`, `--setup-cdp`) is **off by default**. Set `AGY_SCOPE_TITLEBAR=1` to let `SessionStart` spawn it. It injects JS into the IDE renderer over a local CDP port; enable only if you accept that.
- `PreToolUse` is registered in `hooks.json` (grouped matcher/hooks); every `deny`/`ask` carries a non-empty `reason`.
- Killed-subagent ledger entries expire after 7 days; writes are file-locked. `reset_killed_subagents_ledger` requires `confirm=true` (call only on explicit user request).
- Pending warnings are deduplicated by a unique index and popped by row id (no lost warnings under parallel tool calls); SQLite timeout is 1 s.

## License
MIT — see [LICENSE](./LICENSE).
