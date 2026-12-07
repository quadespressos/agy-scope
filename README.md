# agy-scope

**Stop burning quota to silent cache evictions, tool bloat, and runaway loops.**

`agy-scope` is a 100% local, zero-API-key context window, KV prompt-cache TTL, and quota/cost profiler for **Google Antigravity (Desktop, IDE, and CLI)** — powered directly by `transcript.jsonl` telemetry (zero SQLite WAL lock contention, zero OAuth/RPC polling).

## Install

Clone directly into your Antigravity plugins directory and restart Antigravity:

```bash
git clone https://github.com/quadespressos/agy-scope.git ~/.gemini/config/plugins/agy-scope
```

## Features
- **Live Side-Pane Dashboard (`open_agy_scope`):**
  - Model-aware compaction ceiling (`128K` Flash, `200K` Claude/GPT, `512K` Gemini 4) & segmented context breakdown (`Cached`, `Uncached`, `Output`, plus 100-cell User/Model/Tools/Subagents matrix)
  - Live KV-cache warmth countdown (`40s` learned gap guard, `5m` cliff, `19m` extended TTL cliff)
  - Session & per-turn USD cost, cache savings, cold-cache penalty, TPS (`tok/s`), and burn-rate pace (`tok/min`, anomaly multiplier)
  - Subagent & swarm cost/token rollup + 1-click **Clean Handoff** & **JSON/Markdown export**
- **Preventive Lifecycle Hooks (`hooks.json`):**
  - `SessionStart`: Rule-bloat audit (`>3,000` / `>24,000` chars) + killed-subagent auto-resume stop
  - `PreInvocation`: `120K`/`160K`/`300K` context alerts, `zero_cache_streak`, `>=40s` gap warnings, `>=10K` single-turn spike alerts, model/effort/`-tiered` switch alerts, post-compaction image-hijack & `always_on` rule reminders, and `>=25`-step / `4x` loop detection
  - `PreToolUse` *(never returns `decision=allow`)*: `>=140K` edit chunking (`>150` lines or `>16KB` on `write_file`/`edit_file`/`replace_file_content`/`multi_replace_file_content`), `IsDaemon: true` nudges for dev servers/watchers, `enter_plan_mode`/`exit_plan_mode` cache-wipe prompt at `>=30K`, and hard `deny` for killed subagents
  - `PostToolUse[manage_subagents]`: Tracks `kill` and `kill_all` subagent IDs to prevent zombie restarts
- **Embeddable CLI Statusline:**
  ```bash
  python3 scripts/transcript_metrics.py --statusline --style pill
  ```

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
