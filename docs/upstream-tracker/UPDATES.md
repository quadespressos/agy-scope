# Upstream Updates & `agy-scope` Optimization Queue

Run `python3 scripts/sync_upstream_docs.py` anytime to check for new Google Antigravity docs, changelogs, Gemini API model/pricing changes, GitHub releases, and engineering blog posts.

---

## 2026-12-10 — Upstream Sync (`2026-12-10T21:34:38Z`)

- Docs added: **186** | Docs removed: **159** | New changelog releases: **13** | New blog posts: **25** | GitHub updates: **6**

### Prioritized `agy-scope` Optimization & Review Queue

- [ ] **`[CRITICAL]`** [\[blog\_google\_ai\] Search Live adds new visual responses for your voice conversations.](https://blog.google/products-and-platforms/products/search/search-live-visual-responses-gemini-4-live/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [\[blog\_google\_ai\] Try your Google AI Ultra plan in eligible coding agents](https://blog.google/innovation-and-ai/technology/developers-tools/google-ai-ultra-eligible-coding-agents/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] # \[Feature Request\] Habit-Driven Sparse Skill Activation & Lifecycle Hooks for Antigravity](https://discuss.ai.google.dev/t/feature-request-habit-driven-sparse-skill-activation-lifecycle-hooks-for-antigravity/212131) — review `hooks.json`, `scripts/hook_runner.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] Feature Request: Claimable / Bankable Quota Resets with an Expiration Date](https://discuss.ai.google.dev/t/feature-request-claimable-bankable-quota-resets-with-an-expiration-date/212144) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] Gemini Enterprise pay-as-you-go plan is giving 429 RESOURCE\_EXHAUSTED (LLM\_OVERLOADED)](https://discuss.ai.google.dev/t/gemini-enterprise-pay-as-you-go-plan-is-giving-429-resource-exhausted-llm-overloaded/212153) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] Gemini Lineup Feedback & Feature Request](https://discuss.ai.google.dev/t/gemini-lineup-feedback-feature-request/212142) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] Google AI Pro (5 TB) via Jio shows as "Google AI Pro · Trial" in Antigravity IDE — Paid Pro models locked](https://discuss.ai.google.dev/t/google-ai-pro-5-tb-via-jio-shows-as-google-ai-pro-trial-in-antigravity-ide-paid-pro-models-locked/212135) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [\[discuss\_google\_ai\] One-Click "Continue with Google" Authorization & User-Billed Quota for Third-Party Gemini API Apps](https://discuss.ai.google.dev/t/one-click-continue-with-google-authorization-user-billed-quota-for-third-party-gemini-api-apps/212139) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Antigravity App v2.39.0: Conversation forking, personal Gemini API keys, redesigned sidebar, and consolidated permissions](https://antigravity.google/releases?tab=hub&version=2.39.0) — review `hooks.json`, `scripts/hook_runner.py`, `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`, `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-10: Gemini 4 Carbon (\`gemini-4-carbon\`) generally available (GA)](https://ai.google.dev/gemini-api/docs/changelog#11-10-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-11: Gemini Decision 1 and the Decisions API](https://ai.google.dev/gemini-api/docs/changelog#11-11-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-12: Gemini 4 Hydrogen (\`gemini-4-hydrogen\`) generally available (GA)](https://ai.google.dev/gemini-api/docs/changelog#11-12-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-17: Voice editing in Gemini 3.5 Transcribe](https://ai.google.dev/gemini-api/docs/changelog#11-17-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-18: Gemini 4 Neon (\`gemini-4-neon\`) generally available (GA); Multimodal file processing and slicing](https://ai.google.dev/gemini-api/docs/changelog#11-18-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [Gemini API 2026-11-19: Genie 4 (\`genie-4\`) generally available (GA); Tool retrieval (Preview)](https://ai.google.dev/gemini-api/docs/changelog#11-19-2026) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`, `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-01: Gemini 4 Argon deprecation; Gemini 2.5 Pro deprecation and automatic routing; Gemini 2.5 Flash deprecation and automatic routing; Gemini 4 C](https://ai.google.dev/gemini-api/docs/changelog#12-01-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-02: Gemini 4 Live (\`gemini-4-live\`); Gemini 4 Live Translate (\`gemini-4-live-translate\`)](https://ai.google.dev/gemini-api/docs/changelog#12-02-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-03: Mid-conversation system instructions (Public Preview)](https://ai.google.dev/gemini-api/docs/changelog#12-03-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-04: Durable implicit caching (SSD) for Gemini 4 models](https://ai.google.dev/gemini-api/docs/changelog#12-04-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-08: Managed Agents Dashboard in Google AI Studio; Gemini Nano Banana 3 (\`gemini-nano-banana-3\`) generally available (GA); Lyria RealTime depreca](https://ai.google.dev/gemini-api/docs/changelog#12-08-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py`
- [ ] **`[CRITICAL]`** [Gemini API 2026-12-10: Gemini Transcribe 1 (\`gemini-transcribe-1\`); Gemini Transcribe Live 1 (\`gemini-transcribe-live-1\`); Gemini Omni 1.1 Flash deprecation](https://ai.google.dev/gemini-api/docs/changelog#12-10-2026) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [New doc (antigravity\_llms): AI credits command (/credits)](https://antigravity.google/docs/cli/commands/credits/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`
- [ ] **`[CRITICAL]`** [New doc (antigravity\_llms): Antigravity SDK](https://antigravity.google/product/antigravity-sdk/) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [New doc (antigravity\_llms): Build plugins](https://antigravity.google/docs/build-plugins/) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [New doc (antigravity\_llms): CLI AI credits](https://antigravity.google/docs/cli/credits/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py`, `rules/AGENTS.md`, `skills/agy-scope/SKILL.md`

### New Antigravity Changelog Releases

- **Antigravity App [v2.39.0](https://antigravity.google/releases?tab=hub&version=2.39.0)** (December 8, 2026) — Conversation forking, personal Gemini API keys, redesigned sidebar, and consolidated permissions
  - Enabled conversation forking for local desktop conversations. Open Fork Conversation on any completed turn, or select Fork from the conversation header or left sidebar menu, to choose Fork in Current Folder or Fork in New Git Worktree (for Git repositories), with a Forked from banner to return to or
  - Enabled personal Gemini API keys in Settings under Models \> API Keys on personal Google Accounts, letting you route local conversations and commit message generation directly through the Gemini Developer API after relaunching the app.
  - Consolidated the Default and Request Review permission presets into a single default Request Review preset alongside Auto and Turbo, running commands inside the terminal sandbox when available and asking before sensitive operations (or before every command when the sandbox is unavailable).
  - Enabled Agent Plugins 1.1.0 support in the desktop app, including portable hooks.json hooks and 1.1.0 MCP server definitions.
- **Gemini API [2026-12-10](https://ai.google.dev/gemini-api/docs/changelog#12-10-2026)** (December 10, 2026) — Gemini Transcribe 1 (\`gemini-transcribe-1\`); Gemini Transcribe Live 1 (\`gemini-transcribe-live-1\`); Gemini Omni 1.1 Flas
  - \*\*Gemini Transcribe 1 (\`gemini-transcribe-1\`)\*\*: Released \[Gemini Transcribe 1\](/docs/models/gemini-transcribe-1) on the \[Interactions API\](/docs/transcribe) and \[\`generateContent\`\](/docs/transcribe?generate-content=true) API as a drop-in upgrade from \`gemini-3.5-transcribe\`. Supports up to 8 hours
  - \*\*Gemini Transcribe Live 1 (\`gemini-transcribe-live-1\`)\*\*: Released \[Gemini Transcribe Live 1\](/docs/models/gemini-transcribe-live-1) on the \[Gemini Live API\](/docs/live-api/live-transcribe) as a drop-in upgrade from \`gemini-3.5-transcribe-live\`. Delivers lower turn-taking latency, improved 8 kHz (\`
  - \*\*Gemini Omni 1.1 Flash deprecation\*\*: \`gemini-omni-1.1-flash\` is \[deprecated\](/docs/deprecations#gemini-omni-flash-deprecated-models) and is no longer available to select in Google AI Studio. Effective December 10, 2026, API requests to \`gemini-omni-1.1-flash\` route to \[\`gemini-omni-1.2-flash\`\](/do
- **Gemini API [2026-12-08](https://ai.google.dev/gemini-api/docs/changelog#12-08-2026)** (December 8, 2026) — Managed Agents Dashboard in Google AI Studio; Gemini Nano Banana 3 (\`gemini-nano-banana-3\`) generally available (GA); Ly
  - \*\*Managed Agents Dashboard in Google AI Studio\*\*: Launched the \[Managed Agents Dashboard\](https://aistudio.google.com/agent-dashboard) (\*\*Observe \> Agents\*\*) to observe, configure, trigger, and debug API-deployed Gemini Managed Agents per Google Cloud project. Inspect multi-turn \*\*Interactions\*\* (in
  - \*\*Gemini Nano Banana 3 (\`gemini-nano-banana-3\`) generally available (GA)\*\*: Released \[Gemini Nano Banana 3\](/docs/models/gemini-nano-banana-3) (\`gemini-nano-banana-3\`) on the \[paid tier\](/docs/billing) (no Free tier) for image generation and editing with the \[Interactions API\](/docs/interactions-ove
  - \*\*Lyria RealTime deprecation\*\*: \[\`lyria-realtime-exp\`\](/docs/models/lyria-realtime-exp) is \[deprecated\](/docs/deprecations#lyria-preview-models) and will shut down on December 15, 2026. Starting on that date, Lyria RealTime will no longer be available in the Gemini API or Google AI Studio. API reque
- **Gemini API [2026-12-04](https://ai.google.dev/gemini-api/docs/changelog#12-04-2026)** (December 4, 2026) — Durable implicit caching (SSD) for Gemini 4 models
  - \*\*Durable implicit caching (SSD) for Gemini 4 models\*\*: Gemini 4 models can now store evicted implicit cache prefixes in encrypted durable storage (SSD) for up to 12 hours to increase cache hit rates, at no extra storage fee. Projects with an approved zero data retention (ZDR) exception remain on in
- **Gemini API [2026-12-03](https://ai.google.dev/gemini-api/docs/changelog#12-03-2026)** (December 3, 2026) — Mid-conversation system instructions (Public Preview)
  - \*\*Mid-conversation system instructions (Public Preview)\*\*: The Interactions API now supports \`system\_input\` steps (\`v1beta\`). Send new system instructions or update function tools (\`added\_tools\` and \`removed\_tools\`) mid-conversation without invalidating the prompt cache. Mid-conversation system inst
- **Gemini API [2026-12-02](https://ai.google.dev/gemini-api/docs/changelog#12-02-2026)** (December 2, 2026) — Gemini 4 Live (\`gemini-4-live\`); Gemini 4 Live Translate (\`gemini-4-live-translate\`)
  - \*\*Gemini 4 Live (\`gemini-4-live\`)\*\*: Released \[Gemini 4 Live\](/docs/models/gemini-4-live) (\`gemini-4-live\`) on the \[Gemini Live API\](/docs/live-api). It unifies fast default dialogue and deeper background reasoning on one endpoint. Omit \`thinking\_level\` (or set \`MINIMAL\`) for over 3x faster Time to
  - \*\*Gemini 4 Live Translate (\`gemini-4-live-translate\`)\*\*: Released \[Gemini 4 Live Translate\](/docs/models/gemini-4-live-translate) (\`gemini-4-live-translate\`) on the \[Gemini Live API\](/docs/live-api) for real-time speech-to-speech translation across more than 70 languages (4,900+ language pairs). Ini
- **Gemini API [2026-12-01](https://ai.google.dev/gemini-api/docs/changelog#12-01-2026)** (December 1, 2026) — Gemini 4 Argon deprecation; Gemini 2.5 Pro deprecation and automatic routing; Gemini 2.5 Flash deprecation and automatic
  - \*\*Gemini 4 Argon deprecation\*\*: \[\`gemini-4-argon\`\](/docs/models/gemini-4-argon) is \[deprecated\](/docs/deprecations#gemini-4-models). Effective December 15, 2026, Gemini 4 Argon will no longer be available to select in Google AI Studio. All API requests to \`gemini-4-argon\` will automatically route to
  - \*\*Gemini 2.5 Pro deprecation and automatic routing\*\*: \[\`gemini-2.5-pro\`\](/docs/models/gemini-2.5-pro) is \[deprecated\](/docs/deprecations#gemini-2.5-pro-models). Effective December 1, 2026, API requests to \`gemini-2.5-pro\` automatically route to \[\`gemini-3.8-flash\`\](/docs/models/gemini-3.8-flash) at
  - \*\*Gemini 2.5 Flash deprecation and automatic routing\*\*: \[\`gemini-2.5-flash\`\](/docs/models/gemini-2.5-flash) is \[deprecated\](/docs/deprecations#gemini-2.5-flash-models). Effective December 1, 2026, API requests to \`gemini-2.5-flash\` automatically route to \[\`gemini-3.5-flash-lite\`\](/docs/models/gemini
  - \*\*Gemini 4 Carbon and Gemini 4 Argon standard pricing\*\*: The introductory pricing period for \[Gemini 4 Carbon\](/docs/models/gemini-4-carbon) (\`gemini-4-carbon\`) and \[Gemini 4 Argon\](/docs/models/gemini-4-argon) (\`gemini-4-argon\`) ended on November 30, 2026. Standard paid-tier rates are now $4.00 per
- **Gemini API [2026-11-19](https://ai.google.dev/gemini-api/docs/changelog#11-19-2026)** (November 19, 2026) — Genie 4 (\`genie-4\`) generally available (GA); Tool retrieval (Preview)
  - \*\*Genie 4 (\`genie-4\`) generally available (GA)\*\*: Released \[Genie 4\](/docs/models/genie-4) (\`genie-4\`) on the \[Interactions API\](/docs/genie) (\`v1beta\`) for real-time interactive world generation, streaming steerable 24 fps 16:9 video with synchronized 48 kHz stereo audio over WebRTC and WebSockets.
  - \*\*Tool retrieval (Preview)\*\*: The Interactions API can now search your tool library and load function schemas on demand, so large tool sets no longer have to be sent in full on every request. Mark tools with \`defer\_loading: true\` and add a \`{"type": "tool\_search"}\` tool to let Gemini retrieve schema
- **Gemini API [2026-11-18](https://ai.google.dev/gemini-api/docs/changelog#11-18-2026)** (November 18, 2026) — Gemini 4 Neon (\`gemini-4-neon\`) generally available (GA); Multimodal file processing and slicing
  - \*\*Gemini 4 Neon (\`gemini-4-neon\`) generally available (GA)\*\*: Released \[Gemini 4 Neon\](/docs/models/gemini-4-neon) (\`gemini-4-neon\`), bringing frontier-level intelligence with fast end-to-end task completion across complex software engineering, knowledge work, and science workflows. Available on the
  - \*\*Multimodal file processing and slicing\*\*: You can now pass Microsoft Office and OpenDocument files (Word, PowerPoint, and Excel) directly to the Gemini API, and slice documents, spreadsheets, videos, and audio in user prompts and \[function responses\](/docs/function-calling#file-inspection-options)
- **Gemini API [2026-11-17](https://ai.google.dev/gemini-api/docs/changelog#11-17-2026)** (November 17, 2026) — Voice editing in Gemini 3.5 Transcribe
  - \*\*Voice editing in Gemini 3.5 Transcribe\*\*: \[\`gemini-3.5-transcribe\`\](/docs/models/gemini-3.5-transcribe) and \`gemini-3.5-transcribe-live\` now support voice-driven editing, rewriting, and formatting of dictated speech or pre-existing text (\`source\_text\`). See the \[Audio transcription\](/docs/transcri
- **Gemini API [2026-11-12](https://ai.google.dev/gemini-api/docs/changelog#11-12-2026)** (November 12, 2026) — Gemini 4 Hydrogen (\`gemini-4-hydrogen\`) generally available (GA)
  - \*\*Gemini 4 Hydrogen (\`gemini-4-hydrogen\`) generally available (GA)\*\*: Released \[Gemini 4 Hydrogen\](/docs/models/gemini-4-hydrogen) (\`gemini-4-hydrogen\`), bringing cutting-edge intelligence to everyone, with speed and efficiency for everyday coding and agentic workflows. Available on the free tier an
- **Gemini API [2026-11-11](https://ai.google.dev/gemini-api/docs/changelog#11-11-2026)** (November 11, 2026) — Gemini Decision 1 and the Decisions API
  - \*\*Gemini Decision 1 and the Decisions API\*\*: Released \[Gemini Decision 1\](/docs/models/gemini-decision-1) (\`gemini-decision-1\`) and the \[Decisions API\](/docs/decisions-api) for fast, calibrated binary, categorical, and rubric decisions across text, images, audio, video, and PDFs with zero output tok

### GitHub Repo Updates

- **[google-antigravity/antigravity-cli](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.28)**: release 1.5.28 (2026-12-10) | commit `65aa749fb1` (2026-12-10): Update CHANGELOG.md for 1.5.28
- **[google-antigravity/antigravity-sdk-python](https://github.com/google-antigravity/antigravity-sdk-python)**: no release tag | commit `97c5c53d07` (2026-11-18): No public description
- **[google-gemini/gemini-skills](https://github.com/google-gemini/gemini-skills)**: no release tag | commit `a57b3f3be7` (2026-12-10): Merge pull request #108 from google-gemini/feat/gemini-transcribe-1
- **[googleapis/python-genai](https://github.com/googleapis/python-genai/releases/tag/v3.9.0)**: release v3.9.0 (2026-12-09) | commit `4ad3c0e30c` (2026-12-09): chore(main): release 3.9.0 (#3487)
- **[google-gemini/gemini-api-cli](https://github.com/google-gemini/gemini-api-cli/releases/tag/v0.7.0)**: release v0.7.0 (2026-12-09) | commit `631d18257f` (2026-12-10): docs(skill): restore embedded gemini-api-cli SKILL.md after SDK regeneration
- **[googleapis/js-genai](https://github.com/googleapis/js-genai/releases/tag/v3.9.0)**: release v3.9.0 (2026-12-09) | commit `1bf7b19a8f` (2026-12-09): chore(main): release 3.9.0 (#2269)

### Documentation Index Changes

- **ADDED** `REFERENCE` [Homepage](https://antigravity.google/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Download for macOS](https://antigravity.google/download/?os=mac) (antigravity_llms / Core pages)
- **ADDED** `HIGH` [Download for Windows](https://antigravity.google/download/?os=windows) (antigravity_llms / Core pages)
- **ADDED** `HIGH` [Download for Linux](https://antigravity.google/download/?os=linux) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Download for Googlebook](https://antigravity.google/download/?os=googlebook) (antigravity_llms / Core pages)
- **ADDED** `CRITICAL` [Pricing](https://antigravity.google/pricing/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Changelog](https://antigravity.google/docs/changelog/) (antigravity_llms / Documentation / Changelog)
- **ADDED** `REFERENCE` [Support](https://antigravity.google/support/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Privacy](https://antigravity.google/privacy/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Terms](https://antigravity.google/terms/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Releases](https://antigravity.google/releases/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Newsletter](https://antigravity.google/newsletter/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Press](https://antigravity.google/press/) (antigravity_llms / Core pages)
- **ADDED** `HIGH` [Product directory](https://antigravity.google/product/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Use cases directory](https://antigravity.google/use-cases/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Organization interest form](https://antigravity.google/interest-form/) (antigravity_llms / Core pages)
- **ADDED** `REFERENCE` [Antigravity App](https://antigravity.google/product/antigravity-2/) (antigravity_llms / Products)
- **ADDED** `REFERENCE` [IDE extensions](https://antigravity.google/docs/ide/extensions/) (antigravity_llms / Documentation / Antigravity for IDEs)
- **ADDED** `HIGH` [Antigravity CLI](https://antigravity.google/product/antigravity-cli/) (antigravity_llms / Products)
- **ADDED** `REFERENCE` [Antigravity IDE](https://antigravity.google/product/antigravity-ide/) (antigravity_llms / Products)
- **ADDED** `CRITICAL` [Antigravity SDK](https://antigravity.google/product/antigravity-sdk/) (antigravity_llms / Products)
- **ADDED** `HIGH` [Enterprise](https://antigravity.google/use-cases/enterprise/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Frontend](https://antigravity.google/use-cases/frontend/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Fullstack](https://antigravity.google/use-cases/fullstack/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Science](https://antigravity.google/use-cases/science/) (antigravity_llms / Use cases)
- **ADDED** `HIGH` [Marketer](https://antigravity.google/use-cases/marketer/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Product Management](https://antigravity.google/use-cases/product-management/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Business Operations](https://antigravity.google/use-cases/business-operations/) (antigravity_llms / Use cases)
- **ADDED** `REFERENCE` [Learning index](https://antigravity.google/api/learning-index.json) (antigravity_llms / Machine-readable APIs)
- **ADDED** `HIGH` [Releases](https://antigravity.google/api/releases.json) (antigravity_llms / Machine-readable APIs)
- **REMOVED** [Homepage](https://antigravity.google) (antigravity_llms / Core pages)
- **REMOVED** [Download for macOS](https://antigravity.google/download) (antigravity_llms / Core pages)
- **REMOVED** [Download for Linux](https://antigravity.google/download?os=linux) (antigravity_llms / Core pages)
- **REMOVED** [Pricing](https://antigravity.google/pricing) (antigravity_llms / Core pages)
- **REMOVED** [Changelog](https://antigravity.google/docs/changelog) (antigravity_llms / Documentation / Changelog)
- **REMOVED** [Support](https://antigravity.google/support) (antigravity_llms / Core pages)
- **REMOVED** [Privacy](https://antigravity.google/privacy) (antigravity_llms / Core pages)
- **REMOVED** [Terms](https://antigravity.google/terms) (antigravity_llms / Core pages)
- **REMOVED** [Releases](https://antigravity.google/releases) (antigravity_llms / Core pages)
- **REMOVED** [Newsletter](https://antigravity.google/newsletter) (antigravity_llms / Core pages)
- **REMOVED** [Press](https://antigravity.google/press) (antigravity_llms / Core pages)
- **REMOVED** [Product directory](https://antigravity.google/product) (antigravity_llms / Core pages)
- **REMOVED** [Use cases directory](https://antigravity.google/use-cases) (antigravity_llms / Core pages)
- **REMOVED** [Organization interest form](https://antigravity.google/interest-form) (antigravity_llms / Core pages)
- **REMOVED** [Antigravity App](https://antigravity.google/product/antigravity-2) (antigravity_llms / Products)
- **REMOVED** [IDE extensions](https://antigravity.google/docs/ide/extensions) (antigravity_llms / Documentation / Antigravity for IDEs)
- **REMOVED** [Antigravity CLI](https://antigravity.google/product/antigravity-cli) (antigravity_llms / Products)
- **REMOVED** [Antigravity IDE](https://antigravity.google/product/antigravity-ide) (antigravity_llms / Products)
- **REMOVED** [Antigravity SDK](https://antigravity.google/product/antigravity-sdk) (antigravity_llms / Products)
- **REMOVED** [Enterprise](https://antigravity.google/use-cases/enterprise) (antigravity_llms / Use cases)
- **REMOVED** [Frontend](https://antigravity.google/use-cases/frontend) (antigravity_llms / Use cases)
- **REMOVED** [Fullstack](https://antigravity.google/use-cases/fullstack) (antigravity_llms / Use cases)
- **REMOVED** [Science](https://antigravity.google/use-cases/science) (antigravity_llms / Use cases)
- **REMOVED** [Marketer](https://antigravity.google/use-cases/marketer) (antigravity_llms / Use cases)
- **REMOVED** [Choose your Antigravity](https://antigravity.google/docs/overview) (antigravity_llms / Documentation / Get started)
- **REMOVED** [Get started](https://antigravity.google/docs/getting-started) (antigravity_llms / Documentation / Get started)
- **REMOVED** [Authenticate](https://antigravity.google/docs/install) (antigravity_llms / Documentation / Get started)
- **REMOVED** [Choose a model](https://antigravity.google/docs/models) (antigravity_llms / Documentation / Get started)
- **REMOVED** [Build with Google](https://antigravity.google/docs/build-with-google) (antigravity_llms / Documentation / Get started)
- **REMOVED** [Commands and keyboard shortcuts cheat sheet](https://antigravity.google/docs/cheatsheet) (antigravity_llms / Documentation / Get started)

### New Engineering & Product Blog Posts

- `REFERENCE` (2026-12-08) **[Nano Banana 3 in Google Antigravity](https://antigravity.google/blog/nano-banana-3)** _(antigravity_blog)_
- `CRITICAL` (2026-12-10) **[Search Live adds new visual responses for your voice conversations.](https://blog.google/products-and-platforms/products/search/search-live-visual-responses-gemini-4-live/)** _(blog_google_ai)_
- `CRITICAL` (2026-12-09) **[Try your Google AI Ultra plan in eligible coding agents](https://blog.google/innovation-and-ai/technology/developers-tools/google-ai-ultra-eligible-coding-agents/)** _(blog_google_ai)_
- `REFERENCE` (2026-12-08) **[See what worked in 2026 before you plan 2027, with Ask Advisor in Google Analytics.](https://blog.google/products/marketingplatform/analytics/end-of-year-analytics/)** _(blog_google_ai)_
- `REFERENCE` (2026-12-07) **[Join Google and Kaggle’s new AI Evaluation Intensive](https://blog.google/innovation-and-ai/technology/developers-tools/kaggle-ai-evaluation-intensive-course-january-2027/)** _(blog_google_ai)_
- `HIGH` (2026-12-10) **[Accurate, robust transcription for real-world audio](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-transcribe-1/)** _(blog_google_dev)_
- `CRITICAL` (2026-12-09) **[Try your Google AI Ultra plan in eligible coding agents](https://blog.google/innovation-and-ai/technology/developers-tools/google-ai-ultra-eligible-coding-agents/)** _(blog_google_dev)_
- `HIGH` (n/a) **[Declare AI agent workloads once and run them from your laptop to Kubernetes with AX](https://developers.googleblog.com/run-ai-agents-on-kubernetes-with-ax/)** _(developers_googleblog)_
- `REFERENCE` (n/a) **[Announcing ADK for Kotlin 2.0: Graph-Based Workflows and Production-Ready Agents for the JVM](https://developers.googleblog.com/announcing-adk-for-kotlin-20-graph-based-workflows-and-production-ready-agents-for-the-jvm/)** _(developers_googleblog)_
- `REFERENCE` (n/a) **[Securing machine-to-machine access to Gemini Enterprise agents](https://developers.googleblog.com/securing-machine-to-machine-access-to-gemini-enterprise-agents/)** _(developers_googleblog)_
- `REFERENCE` (2026-12-10) **[Google AI Pro Subscriber: Antigravity Suspended After Following Gemini's Official Setup Advice](https://discuss.ai.google.dev/t/google-ai-pro-subscriber-antigravity-suspended-after-following-geminis-official-setup-advice/212154)** _(discuss_google_ai)_
- `CRITICAL` (2026-12-10) **[Gemini Enterprise pay-as-you-go plan is giving 429 RESOURCE\_EXHAUSTED (LLM\_OVERLOADED)](https://discuss.ai.google.dev/t/gemini-enterprise-pay-as-you-go-plan-is-giving-429-resource-exhausted-llm-overloaded/212153)** _(discuss_google_ai)_
- `HIGH` (2026-12-10) **[HTTP 403 Forbidden (ÜberProxy Error Code 69) — Antigravity routing external users to .sandbox.googleapis.com](https://discuss.ai.google.dev/t/http-403-forbidden-uberproxy-error-code-69-antigravity-routing-external-users-to-sandbox-googleapis-com/212146)** _(discuss_google_ai)_
- `CRITICAL` (2026-12-10) **[Feature Request: Claimable / Bankable Quota Resets with an Expiration Date](https://discuss.ai.google.dev/t/feature-request-claimable-bankable-quota-resets-with-an-expiration-date/212144)** _(discuss_google_ai)_
- `CRITICAL` (2026-12-10) **[Gemini Lineup Feedback & Feature Request](https://discuss.ai.google.dev/t/gemini-lineup-feedback-feature-request/212142)** _(discuss_google_ai)_

---

## 2026-12-07 — Initial Baseline Sync (`2026-12-07T19:13:50Z`)

- Docs added: **508** | Docs removed: **0** | New changelog releases: **40** | New blog posts: **88** | GitHub updates: **6**

### Prioritized `agy-scope` Optimization & Review Queue

- [ ] **`[CRITICAL]`** [[antigravity_blog] Bringing MCP Apps to Antigravity](https://antigravity.google/blog/mcp-apps-in-antigravity) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Custom agents in Google plugins](https://antigravity.google/blog/custom-agents-in-google-plugins) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Expanding the Antigravity plugin ecosystem](https://antigravity.google/blog/plugin-ecosystem-momentum) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Gemini 4 Argon in Google Antigravity](https://antigravity.google/blog/gemini-4-argon-in-google-antigravity) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Gemini 4 Carbon and /swarm](https://antigravity.google/blog/gemini-4-carbon-in-google-antigravity) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Gemini 4 Hydrogen and Orchestrator](https://antigravity.google/blog/gemini-4-hydrogen-in-google-antigravity) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`, `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Gemini 4 Neon in Google Antigravity](https://antigravity.google/blog/gemini-4-neon-in-google-antigravity) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] How Gemini 4 Argon upleveled agents on Antigravity: Trillion-edge graphs and custom TPU kernels](https://antigravity.google/blog/gemini-4-argon-trillion-edge-graphs-and-tpu-kernels) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Modernizing 40-year-old scientific code with Gemini 4 Argon](https://antigravity.google/blog/modernizing-40-year-old-scientific-code-with-gemini-4-argon) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[antigravity_blog] Plugin Marketplace in Antigravity](https://antigravity.google/blog/plugin-marketplace-in-antigravity) — review `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py`, `scripts/pane_state.py`, `ui/viewer.html`
- [ ] **`[CRITICAL]`** [[blog_google_ai] Google Search gets a major upgrade with Gemini 4 Hydrogen](https://blog.google/products-and-platforms/products/search/gemini-4-hydrogen-search-upgrade/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Claim your Google Cloud Credits in Google AI Studio](https://blog.google/innovation-and-ai/technology/developers-tools/google-cloud-credits-gdp-ai-studio/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Gemini 4 Argon is now available for developers.](https://blog.google/innovation-and-ai/technology/developers-tools/build-with-gemini-4-argon/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Gemini 4 Carbon is now available for developers.](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-4-carbon-developers/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Gemini 4 Hydrogen: everyday coding and agentic workflows for developers](https://blog.google/innovation-and-ai/technology/developers-tools/build-with-gemini-4-hydrogen/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Gemini Omni 1.2 Flash: Fast and cost-effective with longer clips](https://blog.google/innovation-and-ai/technology/developers-tools/introducing-gemini-omni-1-2-flash/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] How agents are reshaping software engineering](https://blog.google/innovation-and-ai/technology/developers-tools/google-antigravity-varun-mohan/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Introducing Gemini 4 Live and Gemini 4 Live Translate](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-live-gemini-4-live-translate/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Introducing Tool Retrieval in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-api-tool-retrieval/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] Introducing mid-conversation instructions in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-api-mid-conversation-updates/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[blog_google_dev] See what 14 builders are making with Gemini 4 models](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-builders-projects/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[deepmind_blog] Developing Gemini 4 Argon responsibly and safely](https://deepmind.google/blog/developing-gemini-4-argon-responsibly-and-safely/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[deepmind_blog] Gemini 4 Argon for Robotics](https://deepmind.google/blog/gemini-4-argon-for-robotics/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[deepmind_blog] Gemini 4 Carbon is now available](https://deepmind.google/blog/gemini-4-carbon-is-now-available/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`
- [ ] **`[CRITICAL]`** [[deepmind_blog] Gemini 4 Carbon: Our next frontier model](https://deepmind.google/blog/gemini-4-carbon-our-next-frontier-model/) — review `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py`

### New Antigravity Changelog Releases

- **Antigravity App [v2.38.0](https://antigravity.google/releases?tab=hub&version=2.38.0)** (December 3, 2026) — Continuing automations, account privacy toggle, and context quota indicator
  - Enabled scheduled automations on your computer to continue in the same conversation across runs instead of starting a new one each time. Choose Same conversation each run or New conversation each run in the Runs in dropdown when creating or editing an automation.
  - Added a Hide name and email toggle in Settings under Account to mask your display name, email address, and profile photo across Antigravity when screen-sharing or streaming.
  - Added a toggle for the message box context and quota indicator in Settings under Appearance and Advanced Settings. The toggle is available by default on personal plans and stays off until you enable it.
  - Enabled the updated permissions interface in Antigravity for Gemini Enterprise organizations configured with an administrator permission preset, capped at the administrator's configured preset ceiling.
- **Antigravity App [v2.37.0](https://antigravity.google/releases?tab=hub&version=2.37.0)** (November 30, 2026) — Model selector upgrade prompts and drag-in links and conversations
  - Updated the model selector to group models that are not included in your current plan under an upgrade prompt and show your current plan with an upgrade button in its footer. This appears only on plans that have an upgrade available.
  - Updated the View Usage panel in the model selector to highlight any quota with 20% or less remaining, and to show an upgrade option when a quota is running low on plans that have an upgrade available.
  - Updated dragged links in the message box to show their titles the same way pasted links do, and added support for dragging a conversation from the sidebar into the message box to mention it.
  - Stopped suggesting plugins on the home screen or offering to add them from chat when an organization administrator disables the Marketplace, and updated plugin suggestions in chat to explain why they are unavailable.
- **Antigravity App [v2.36.0](https://antigravity.google/releases?tab=hub&version=2.36.0)** (November 27, 2026) — Floating composer in maximized panels, Auto mode edits, and voice context
  - Added a floating composer pill at the bottom of maximized side panels with a live status bar showing agent progress, unread replies, and saved drafts; expand it to send follow-ups or start dictation without leaving the maximized view.
  - Expanded Auto mode to automatically approve safe file edits in other version-controlled repositories and non-replacing file additions outside your current project without prompting for confirmation.
  - Carried spoken context from live voice calls that end before handoff into the local conversation so the agent remembers what you discussed.
  - Added discovery for custom skills stored in `~/.agents/skills`, with skills in `~/.gemini` taking precedence if two skills share the same name.
- **Antigravity App [v2.35.2](https://antigravity.google/releases?tab=hub&version=2.35.2)** (November 25, 2026) — Switch models while a turn is running
  - Fixed an issue where the model selector was locked while a turn was running, preventing you from switching models before sending a /btw side question or follow-up message. The selector now stays interactive with a tooltip noting when the change takes effect.
- **Antigravity App [v2.35.1](https://antigravity.google/releases?tab=hub&version=2.35.1)** (November 24, 2026) — Resume conversations after restart, auto-opening plugin panels, and compressed diagnostic uploads
  - Added automatic resumption on startup for active conversations interrupted by an app restart or update.
  - Updated plugin panel links in live agent replies to open their view automatically in the side panel.
  - Fixed an issue where background diagnostic uploads were sent uncompressed and without a batch size limit, using more upload bandwidth than necessary and causing oversized batches to fail.
- **Antigravity App [v2.35.0](https://antigravity.google/releases?tab=hub&version=2.35.0)** (November 23, 2026) — Unlimited conversation history, Conversation Management API, and HTML artifact search
  - Antigravity now keeps your local conversation history unlimited by default instead of pruning older conversations after 500.
  - Agents, scripts, plugins, and automations can now use the built-in Conversation Management API and conversations skill to create, list, inspect, rename, pin, star, archive, tag, group, and delete local Antigravity conversations.
  - The message box now places the Environment selector ahead of Project and Branch, putting SSH Host directly in the environment menu and scoping project lists with cloning submenus when remote agents are enabled.
  - Auto permission mode now approves file reads outside your current project automatically while keeping sensitive configuration directories protected.
- **Antigravity App [v2.34.0](https://antigravity.google/releases?tab=hub&version=2.34.0)** (November 20, 2026) — Gemini 4 Neon, MCP Apps, and more
  - Gemini 4 Neon and Orchestrator (Neon) are now available for eligible paid consumer plans, and Gemini 4 Neon is available with Gemini API keys and Application Default Credentials. Enterprise and Application Default Credentials accounts also now support the Orchestrator.
  - You can now choose whether Enter or Ctrl+Enter (Cmd+Enter on macOS) sends messages under Settings > General > Input Box.
  - You can now start a side question directly from selected output in the integrated terminal using Cmd+E (Ctrl+E on Windows and Linux) or the selection popup.
  - You can now drag conversation tabs from the side panel directly into the message box to reference them in a prompt.
- **Antigravity App [v2.33.0](https://antigravity.google/releases?tab=hub&version=2.33.0)** (November 17, 2026) — Connect over SSH and GitHub pull request integration
  - You can now connect the Antigravity App to a remote 64-bit Linux machine over SSH from the sidebar, the project menu (SSH Host...), or the command palette (Connect to SSH Host...). Antigravity installs its remote server automatically over OpenSSH using your ~/.ssh/config so projects, Git worktrees, agents, and terminals run on the host and keep working even after you close the window.
  - GitHub pull request links in chat and URL artifact cards now render as live status pills with hover cards, alongside a new Pull Requests section in the Overview panel and an optional conversation sidebar indicator.
  - Finished /btw side-question answers now include an Insert into main conversation action, and you can start a side question from selected subagent text or promote a subagent tab to Full View when running /btw.
  - Business and enterprise accounts can now use /swarm and open UI plugin panels from the side panel, Overview, New Tab, and title bar when allowed by organization admin settings.
- **Antigravity CLI [v1.5.16](https://antigravity.google/releases?tab=cli&version=1.5.16)** (November 24, 2026) — Live step checklist, `-r` resume alias, `~/.agents/skills` discovery, and Auto mode updates.
  - Added `-r` and `--resume` command-line flag aliases for `--conversation` so you can resume a specific conversation by ID with `agy -r <id>` or `agy --resume <id>`.
  - Added a live step checklist under the status line above the prompt during multi-step interactive turns: when the agent tracks its steps with `update_steps`, the status line shows `N/M steps` (plus any skipped or failed count) and an open checklist of up to seven steps (`⋮ N earlier` and `⋮ N more` on longer lists) that hides automatically once all steps finish.
  - Added discovery of user-global skills in `~/.agents/skills`, so cross-tool Agent Skills appear in `/skills`, `/` autocomplete, and agent turns, with skills in `~/.gemini` taking precedence on name collisions.
  - Improved elapsed timers while the agent is working: the status line above the prompt now times thinking (`Thinking... 12s`) and each running tool (`Running command... 18s`) separately, resetting between phases and tools, and `Thought for <duration>` headers in the transcript now count only thinking time instead of including tool runs and response streaming.
- **Antigravity CLI [v1.5.15](https://antigravity.google/releases?tab=cli&version=1.5.15)** (November 23, 2026) — Auto-compaction threshold controls, Remote Control UI refinements, and ACP session fixes.
  - Added an auto-compaction threshold row under the capacity header in `/context`, and updated `AGY_CLI_AUTO_COMPACT_OVERRIDE` to support all eligible models: pass a token count (`700000`), a `K` or `M` shorthand (`800K`, `0.5M`), or a percentage (`80%`) up to the model's context window to set when conversations compact, and see the active override in `/context` and `/model`.
  - Improved text contrast in the `tokyo night` color scheme so expanded thoughts, tool output, and dimmed hints stand apart from agent responses while staying easy to read.
  - Improved the project picker on the home screen and new-conversation panes of the Remote Control browser view: it now shows a flat, scrollable list of projects sorted by recency instead of a three-item `Recent` group and nested submenus, and when remote environments are available, places the `This Computer` / `Remote` picker ahead of the project picker to filter projects by environment, remember your last-used project in each one, and open local GitHub projects remotely from `Clone from This Computer`.
  - Improved the queued-messages card in the Remote Control browser view when the agent's main turn has finished but background work is still holding the queue: instead of `Sends after agent finishes working`, the header now shows `Waiting on ...` with the active subagent count and up to two non-daemon background task or timer titles, while daemon tasks such as dev servers don't hold the queue and `Send Now` still sends right away.
- **Antigravity CLI [v1.5.14](https://antigravity.google/releases?tab=cli&version=1.5.14)** (November 21, 2026) — Live thinking stream, swarm board overview, remote plan mode, and Orchestrator model controls
  - Added `/thinking` (`/thinking [on|off]`, saved as `"showThinking"` in `settings.json` and off by default) to stream the model's full thinking live in the transcript while it thinks and keep finished thoughts expanded without pressing `Ctrl+O`.
  - Added a live `Overview` section to `/swarm board` on terminals at least 28 rows tall, showing the swarm's goal, overall task progress (`Overview · N of M tasks done` and any blocked count), and up to six workstream threads with status indicators for which workers are working, in review, waiting on a peer, failed, or done.
  - Added `plan` mode to `--remote-agent` sessions, so a remote agent can research and write a plan for your review before editing files or running commands: switch to it with `Shift+Tab`, start in it with `--mode plan`, or choose `plan` under `Agent Mode` on the `Remote Agent` tab of `/config`.
  - Added an `Agent Mode` setting (`default`, `accept-edits`, and `plan`) to the `Remote Agent` tab of `/config` in `--remote-agent` sessions: choosing a mode saves it as your default for new remote sessions and updates the current conversation, while `Shift+Tab` switches modes for the session without changing your saved default and `--mode` overrides a resumed conversation's saved mode.
- **Antigravity CLI [v1.5.13](https://antigravity.google/releases?tab=cli&version=1.5.13)** (November 19, 2026) — Gemini 4 Neon support, column-aware table selection, faster multi-step tasks, and ACP fixes.
  - Added Gemini 4 Neon (Low, Medium, High, and XHigh) to `/model` and `--model` when you sign in with Application Default Credentials (`AGY_ADC_AUTH`), and added support for Gemini 4 Neon through an enterprise model gateway.
  - Improved mouse selection in Markdown tables in the `full screen (altscreen)` rendering mode and the artifact viewer: a drag that starts in a table now follows its columns, so you copy only the text of the column you drag in, or whole cells separated by tabs when you drag across columns, instead of the borders and the text of neighboring columns.
  - Improved how the agent works through multi-step tasks: it now runs independent searches, file reads, and edits together in one step and chains related shell commands into a single command, so tasks take fewer turns.
  - Fixed custom models in `settings.json` ignoring `modelFeatures` flags set to `false`, such as `supportsThinking` and `supportsToolCalls`, so the CLI no longer requests thinking or tool calls from a model you've marked as not supporting them.

### GitHub Repo Updates

- **[google-antigravity/antigravity-sdk-python](https://github.com/google-antigravity/antigravity-sdk-python)**: no release tag | commit `97c5c53d07` (2026-11-18): No public description
- **[google-antigravity/antigravity-cli](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.25)**: release `1.5.25` (2026-12-05) | commit `c639628ea9` (2026-12-05): Update CHANGELOG.md for 1.5.25
- **[google-gemini/gemini-api-cli](https://github.com/google-gemini/gemini-api-cli/releases/tag/v0.6.0)**: release `v0.6.0` (2026-12-04) | commit `0191ee33e6` (2026-12-07): docs: document index fields on StepStart, StepDelta, and StepStop
- **[google-gemini/gemini-skills](https://github.com/google-gemini/gemini-skills)**: no release tag | commit `4f9ba8fd77` (2026-12-07): Merge pull request #102 from google-gemini/feat/genie-4-live-world
- **[googleapis/python-genai](https://github.com/googleapis/python-genai/releases/tag/v3.7.0)**: release `v3.7.0` (2026-12-02) | commit `8b2a15a861` (2026-12-07): feat: Add `ImageConfig.background`, `ImageConfig.task` and `Part.image_metadata`
- **[googleapis/js-genai](https://github.com/googleapis/js-genai/releases/tag/v3.7.0)**: release `v3.7.0` (2026-12-03) | commit `6637766b46` (2026-12-07): feat: Add `ImageConfig.background`, `ImageConfig.task` and `Part.image_metadata`

### New Engineering & Product Blog Posts

- `CRITICAL` (2026-12-03) **[Introducing mid-conversation instructions in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-api-mid-conversation-updates/)** _(blog_google_dev)_
- `CRITICAL` (2026-12-02) **[Introducing Gemini 4 Live and Gemini 4 Live Translate](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-live-gemini-4-live-translate/)** _(blog_google_dev)_
- `CRITICAL` (2026-12-02) **[See what 14 builders are making with Gemini 4 models](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-builders-projects/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-30) **[How agents are reshaping software engineering](https://blog.google/innovation-and-ai/technology/developers-tools/google-antigravity-varun-mohan/)** _(blog_google_dev)_
- `REFERENCE` (2026-11-23) **[Introducing file slicing controls in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/file-slicing-controls/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-19) **[Introducing Tool Retrieval in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-api-tool-retrieval/)** _(blog_google_dev)_
- `REFERENCE` (2026-11-19) **[Genie 4 is now available on the Gemini API.](https://blog.google/innovation-and-ai/technology/developers-tools/genie-4-in-gemini-api/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-13) **[Claim your Google Cloud Credits in Google AI Studio](https://blog.google/innovation-and-ai/technology/developers-tools/google-cloud-credits-gdp-ai-studio/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-12) **[Gemini 4 Hydrogen: everyday coding and agentic workflows for developers](https://blog.google/innovation-and-ai/technology/developers-tools/build-with-gemini-4-hydrogen/)** _(blog_google_dev)_
- `REFERENCE` (2026-11-11) **[Gemini Decisions API: Fast, calibrated multimodal decisions](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-decisions-api/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-10) **[Gemini 4 Carbon is now available for developers.](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-4-carbon-developers/)** _(blog_google_dev)_
- `REFERENCE` (2026-11-09) **[Developers can now build with Google Maps Platform in AI Studio.](https://blog.google/innovation-and-ai/technology/developers-tools/build-google-maps-platform-ai-studio/)** _(blog_google_dev)_
- `CRITICAL` (2026-11-05) **[Gemini Omni 1.2 Flash: Fast and cost-effective with longer clips](https://blog.google/innovation-and-ai/technology/developers-tools/introducing-gemini-omni-1-2-flash/)** _(blog_google_dev)_
- `CRITICAL` (2026-10-13) **[Gemini 4 Argon is now available for developers.](https://blog.google/innovation-and-ai/technology/developers-tools/build-with-gemini-4-argon/)** _(blog_google_dev)_
- `REFERENCE` (2026-09-15) **[Build real-time voice applications with Gemini 3.8 Live and 3.5 Transcribe](https://blog.google/innovation-and-ai/technology/developers-tools/build-real-time-voice-applications-gemini-audio/)** _(blog_google_dev)_
