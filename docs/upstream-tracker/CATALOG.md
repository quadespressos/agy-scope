# Google Antigravity & Gemini Upstream Tracker Catalog

_Last synced: `2026-12-10T21:34:38Z` via `python3 scripts/sync_upstream_docs.py`_

This catalog indexes every official Google Antigravity doc, Gemini API / AI Studio doc, changelog, GitHub repository, engineering blog RSS feed, and engineer channel used to keep `agy-scope` up to date.

## Overview

- **Antigravity docs indexed**: 177 (`https://antigravity.google/llms.txt`)
- **Gemini API / AI Studio docs indexed**: 358 (`https://ai.google.dev/gemini-api/docs/llms.txt`)
- **Antigravity changelog releases tracked**: 52 across 6 product surfaces
- **GitHub repositories tracked**: 6
- **Engineering blog RSS feeds tracked**: 6 (100 relevant posts indexed)

## 1. Official GitHub Repositories

| Repository | Surface | Latest Release | Latest Commit | Why Track for `agy-scope` |
| --- | --- | --- | --- | --- |
| [google-antigravity/antigravity-cli](https://github.com/google-antigravity/antigravity-cli) | Antigravity CLI | [1.5.28](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.28) (2026-12-10) | `65aa749fb1` (2026-12-10) Update CHANGELOG.md for 1.5.28 | CLI harness, slash commands, statusline, headless & ACP protocol changes |
| [google-antigravity/antigravity-sdk-python](https://github.com/google-antigravity/antigravity-sdk-python) | Antigravity SDK | — | `97c5c53d07` (2026-11-18) No public description | Programmatic agent leasing, tool registration, and orchestration APIs |
| [google-gemini/gemini-skills](https://github.com/google-gemini/gemini-skills) | Gemini Skills & Plugin | — | `a57b3f3be7` (2026-12-10) Merge pull request #108 from google-gemini/feat/gemini-trans | Official Google plugin/skill patterns, hooks, and subagent conventions |
| [google-gemini/gemini-api-cli](https://github.com/google-gemini/gemini-api-cli) | Gemini API CLI | [v0.7.0](https://github.com/google-gemini/gemini-api-cli/releases/tag/v0.7.0) (2026-12-09) | `631d18257f` (2026-12-10) docs(skill): restore embedded gemini-api-cli SKILL.md after | Stateless Gemini CLI updates and Interactions API defaults |
| [googleapis/python-genai](https://github.com/googleapis/python-genai) | Google GenAI Python SDK | [v3.9.0](https://github.com/googleapis/python-genai/releases/tag/v3.9.0) (2026-12-09) | `4ad3c0e30c` (2026-12-09) chore(main): release 3.9.0 (#3487) | Model IDs, Interactions API, context caching, and token usage schema |
| [googleapis/js-genai](https://github.com/googleapis/js-genai) | Google GenAI JS/TS SDK | [v3.9.0](https://github.com/googleapis/js-genai/releases/tag/v3.9.0) (2026-12-09) | `1bf7b19a8f` (2026-12-09) chore(main): release 3.9.0 (#2269) | Model IDs, Live API, and Interactions API client updates |

## 2. Engineering Blogs & Engineer Watchlist

### Automated RSS Feeds

| Feed | URL | Indexed Relevant Posts |
| --- | --- | --- |
| Google Antigravity Blog | https://antigravity.google/blog/rss.xml | 30 |
| Google Blog — AI | https://blog.google/innovation-and-ai/technology/ai/rss/ | 12 |
| Google Blog — Developers & Tools | https://blog.google/innovation-and-ai/technology/developers-tools/rss/ | 15 |
| Google Developers Blog | https://developers.googleblog.com/rss/ | 13 |
| Google DeepMind Blog | https://deepmind.google/blog/rss.xml | 15 |
| Google AI Developers Forum | https://discuss.ai.google.dev/latest.rss | 15 |

### Key Engineers & Official Channels (Manual / Social Watch)

| Person / Channel | Role | Where They Post | Focus Areas |
| --- | --- | --- | --- |
| Varun Mohan | Director of Software Engineering, Google DeepMind (Antigravity Lead) | X (@_mohans), blog.google, antigravity.google/blog | Antigravity architecture, /swarm, Orchestrator, ToS/harness policy, releases |
| Logan Kilpatrick | Group Product Manager, Google AI Studio & Gemini API | X (@OfficialLoganK), aistudio.google.com, developers.googleblog.com | Gemini 4 launches, pricing/rate limits, context caching, Interactions API |
| Google Antigravity Official | Product & Engineering Team | https://antigravity.google/blog, https://antigravity.google/releases, https://antigravity.google/newsletter | Release notes, plugin/MCP App updates, hooks, CLI & App changelog |
| Google AI for Developers | Developer Relations & SDK Engineering | https://aistudio.google.com/docs, https://developers.googleblog.com, YouTube (@GoogleDevelopers) | Model specs, deprecations, coding agent setup, MCP docs server |

## 3. Latest Antigravity Changelog Releases

| Product | Version | Date | Priority | Headline | `agy-scope` Targets |
| --- | --- | --- | --- | --- | --- |
| Antigravity App | [v2.39.0](https://antigravity.google/releases?tab=hub&version=2.39.0) | December 8, 2026 | `CRITICAL` | Conversation forking, personal Gemini API keys, redesigned sidebar, and consolidated permi | `hooks.json`, `scripts/hook_runner.py`, `plugin.json` |
| Antigravity App | [v2.38.0](https://antigravity.google/releases?tab=hub&version=2.38.0) | December 3, 2026 | `CRITICAL` | Continuing automations, account privacy toggle, and context quota indicator | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| Antigravity App | [v2.37.0](https://antigravity.google/releases?tab=hub&version=2.37.0) | November 30, 2026 | `CRITICAL` | Model selector upgrade prompts and drag-in links and conversations | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| Antigravity CLI | [v1.5.16](https://antigravity.google/releases?tab=cli&version=1.5.16) | November 24, 2026 | `CRITICAL` | Live step checklist, \`-r\` resume alias, \`~/.agents/skills\` discovery, and Auto mode update | `hooks.json`, `scripts/hook_runner.py`, `plugin.json` |
| Antigravity CLI | [v1.5.15](https://antigravity.google/releases?tab=cli&version=1.5.15) | November 23, 2026 | `CRITICAL` | Auto-compaction threshold controls, Remote Control UI refinements, and ACP session fixes. | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| Antigravity CLI | [v1.5.14](https://antigravity.google/releases?tab=cli&version=1.5.14) | November 21, 2026 | `CRITICAL` | Live thinking stream, swarm board overview, remote plan mode, and Orchestrator model contr | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| IDE extensions | [v1.14.0](https://antigravity.google/docs/ide/extensions/vscode) | November 30, 2026 | `CRITICAL` | Download Logs for Support, chat link detection, Ctrl+Enter send option, subagent grouping, | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| IDE extensions | [v1.13.0](https://antigravity.google/docs/ide/extensions/vscode) | November 16, 2026 | `CRITICAL` | Keybinding scheme selector, standardized shortcuts, voice dictation, file attachments, and | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| IDE extensions | [v1.12.0](https://antigravity.google/docs/ide/extensions/vscode) | November 9, 2026 | `REFERENCE` | Background update checks, instant startup, remote sign-in port forwarding, and Windows rec | — |
| Antigravity SDK | [v0.1.24](https://antigravity.google/download#antigravity-sdk) | November 16, 2026 | `CRITICAL` | Default model gemini-4-hydrogen, LiteRT vision and prefix caching, and cancellation cleanu | `hooks.json`, `scripts/hook_runner.py`, `scripts/pricing_and_cost.py` |
| Antigravity SDK | [v0.1.23](https://antigravity.google/download#antigravity-sdk) | October 26, 2026 | `CRITICAL` | Programmatic workflow tool calls, multi-turn workflow agents, LiteRT conversation caching, | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| Antigravity SDK | [v0.1.22](https://antigravity.google/download#antigravity-sdk) | October 12, 2026 | `CRITICAL` | Dynamic workflow orchestration, in-memory skill definitions, and configurable per-step out | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| Antigravity IDE | [v2.10.0](https://antigravity.google/releases?tab=ide&version=2.10.0) | December 4, 2026 | `CRITICAL` | Download Logs for Support, chat link detection, Ctrl+Enter send option, subagent grouping, | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| Antigravity IDE | [v2.9.0](https://antigravity.google/releases?tab=ide&version=2.9.0) | November 25, 2026 | `CRITICAL` | Keybinding scheme selector, standardized shortcuts, voice dictation, file attachments, and | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| Antigravity IDE | [v2.8.0](https://antigravity.google/releases?tab=ide&version=2.8.0) | November 19, 2026 | `REFERENCE` | Background update checks, instant startup, remote sign-in port forwarding, and Windows rec | — |
| Gemini API | [2026-12-10](https://ai.google.dev/gemini-api/docs/changelog#12-10-2026) | December 10, 2026 | `CRITICAL` | Gemini Transcribe 1 (\`gemini-transcribe-1\`); Gemini Transcribe Live 1 (\`gemini-transcribe- | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| Gemini API | [2026-12-08](https://ai.google.dev/gemini-api/docs/changelog#12-08-2026) | December 8, 2026 | `CRITICAL` | Managed Agents Dashboard in Google AI Studio; Gemini Nano Banana 3 (\`gemini-nano-banana-3\` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| Gemini API | [2026-12-04](https://ai.google.dev/gemini-api/docs/changelog#12-04-2026) | December 4, 2026 | `CRITICAL` | Durable implicit caching (SSD) for Gemini 4 models | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

## 4. Recent Relevant Engineering & Product Blog Posts

| Date | Feed | Priority | Title | `agy-scope` Targets |
| --- | --- | --- | --- | --- |
| 2026-12-10 | Google Blog — AI | `CRITICAL` | [Search Live adds new visual responses for your voice conversations.](https://blog.google/products-and-platforms/products/search/search-live-visual-responses-gemini-4-live/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [Gemini Enterprise pay-as-you-go plan is giving 429 RESOURCE\_EXHAUSTED (LLM\_OVERLOADED)](https://discuss.ai.google.dev/t/gemini-enterprise-pay-as-you-go-plan-is-giving-429-resource-exhausted-llm-overloaded/212153) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [Feature Request: Claimable / Bankable Quota Resets with an Expiration Date](https://discuss.ai.google.dev/t/feature-request-claimable-bankable-quota-resets-with-an-expiration-date/212144) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [Gemini Lineup Feedback & Feature Request](https://discuss.ai.google.dev/t/gemini-lineup-feedback-feature-request/212142) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [One-Click "Continue with Google" Authorization & User-Billed Quota for Third-Party Gemini API Apps](https://discuss.ai.google.dev/t/one-click-continue-with-google-authorization-user-billed-quota-for-third-party-gemini-api-apps/212139) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [Google AI Pro (5 TB) via Jio shows as "Google AI Pro · Trial" in Antigravity IDE — Paid Pro models locked](https://discuss.ai.google.dev/t/google-ai-pro-5-tb-via-jio-shows-as-google-ai-pro-trial-in-antigravity-ide-paid-pro-models-locked/212135) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-10 | Google AI Developers Forum | `CRITICAL` | [# \[Feature Request\] Habit-Driven Sparse Skill Activation & Lifecycle Hooks for Antigravity](https://discuss.ai.google.dev/t/feature-request-habit-driven-sparse-skill-activation-lifecycle-hooks-for-antigravity/212131) | `hooks.json`, `scripts/hook_runner.py` |
| 2026-12-10 | Google Blog — Developers & Tools | `HIGH` | [Accurate, robust transcription for real-world audio](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-transcribe-1/) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `HIGH` | [HTTP 403 Forbidden (ÜberProxy Error Code 69) — Antigravity routing external users to .sandbox.googleapis.com](https://discuss.ai.google.dev/t/http-403-forbidden-uberproxy-error-code-69-antigravity-routing-external-users-to-sandbox-googleapis-com/212146) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `HIGH` | [Eligibility check failed on Antigravity CLI 1.5.28 despite active Google AI Pro (Türkiye)](https://discuss.ai.google.dev/t/eligibility-check-failed-on-antigravity-cli-1-5-28-despite-active-google-ai-pro-turkiye/212138) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `HIGH` | [Account suspended for "Terms of Service violation" after a day of headless agy -p use. Can anyone see what I did wrong?](https://discuss.ai.google.dev/t/account-suspended-for-terms-of-service-violation-after-a-day-of-headless-agy-p-use-can-anyone-see-what-i-did-wrong/212134) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `HIGH` | [Antigravity CLI 1.5.28 — Eligibility check failed despite successful Google account verification](https://discuss.ai.google.dev/t/antigravity-cli-1-5-28-eligibility-check-failed-despite-successful-google-account-verification/212132) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `HIGH` | [\[Bug\] Antigravity ACP 1.5.2: Multi-select questions sent as session/request\_permission, so clients can only return one answer (please use elicitation/create)](https://discuss.ai.google.dev/t/bug-antigravity-acp-1-5-2-multi-select-questions-sent-as-session-request-permission-so-clients-can-only-return-one-answer-please-use-elicitation-create/212130) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-12-10 | Google AI Developers Forum | `REFERENCE` | [Google AI Pro Subscriber: Antigravity Suspended After Following Gemini's Official Setup Advice](https://discuss.ai.google.dev/t/google-ai-pro-subscriber-antigravity-suspended-after-following-geminis-official-setup-advice/212154) | — |
| 2026-12-10 | Google AI Developers Forum | `REFERENCE` | [Subject: Persistent 403 UNSUPPORTED\_LOCATION (1008) despite being physically located in the United States](https://discuss.ai.google.dev/t/subject-persistent-403-unsupported-location-1008-despite-being-physically-located-in-the-united-states/212118) | — |
| 2026-12-10 | Google AI Developers Forum | `REFERENCE` | [\[Backend Desync\] Appeal portal shows "Antigravity access is active", but both Web and Windows Desktop return ToS disabled error](https://discuss.ai.google.dev/t/backend-desync-appeal-portal-shows-antigravity-access-is-active-but-both-web-and-windows-desktop-return-tos-disabled-error/212113) | — |
| 2026-12-10 | Google AI Developers Forum | `REFERENCE` | [HTTP 400 FAILED\_PRECONDITION ("User location is not supported") on new Google AI Ultra account after QR verification showed wrong location](https://discuss.ai.google.dev/t/http-400-failed-precondition-user-location-is-not-supported-on-new-google-ai-ultra-account-after-qr-verification-showed-wrong-location/212112) | — |
| 2026-12-09 | Google Blog — AI | `CRITICAL` | [Try your Google AI Ultra plan in eligible coding agents](https://blog.google/innovation-and-ai/technology/developers-tools/google-ai-ultra-eligible-coding-agents/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-08 | Google Antigravity Blog | `REFERENCE` | [Nano Banana 3 in Google Antigravity](https://antigravity.google/blog/nano-banana-3) | — |
| 2026-12-08 | Google Blog — AI | `REFERENCE` | [See what worked in 2026 before you plan 2027, with Ask Advisor in Google Analytics.](https://blog.google/products/marketingplatform/analytics/end-of-year-analytics/) | — |
| 2026-12-07 | Google Blog — AI | `REFERENCE` | [Join Google and Kaggle’s new AI Evaluation Intensive](https://blog.google/innovation-and-ai/technology/developers-tools/kaggle-ai-evaluation-intensive-course-january-2027/) | — |
| 2026-12-03 | Google Blog — AI | `CRITICAL` | [Introducing mid-conversation instructions in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/gemini-api-mid-conversation-updates/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-03 | Google Antigravity Blog | `HIGH` | [Autonomous codebase optimization with Antigravity and Gemini](https://antigravity.google/blog/autonomous-codebase-optimization-with-teamwork) | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py` |
| 2026-12-03 | Google Blog — AI | `REFERENCE` | [3 Gemini holiday trends — and prompts to try](https://blog.google/innovation-and-ai/products/gemini-app/holiday-trends-tips-prompts-2026/) | — |
| 2026-12-02 | Google Blog — Developers & Tools | `CRITICAL` | [Introducing Gemini 4 Live and Gemini 4 Live Translate](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-live-gemini-4-live-translate/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-02 | Google Blog — Developers & Tools | `CRITICAL` | [See what 14 builders are making with Gemini 4 models](https://blog.google/innovation-and-ai/models-and-research/gemini-models/gemini-4-builders-projects/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-12-01 | Google DeepMind Blog | `HIGH` | [Accurate scientific data curation and citation verification with Google Antigravity](https://deepmind.google/blog/scientific-data-curation-citation-verification-with-google-antigravity/) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-11-30 | Google Blog — AI | `CRITICAL` | [How agents are reshaping software engineering](https://blog.google/innovation-and-ai/technology/developers-tools/google-antigravity-varun-mohan/) | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py` |
| 2026-11-24 | Google Antigravity Blog | `CRITICAL` | [Bringing MCP Apps to Antigravity](https://antigravity.google/blog/mcp-apps-in-antigravity) | `plugin.json`, `mcp_config.json` |
| 2026-11-24 | Google DeepMind Blog | `HIGH` | [From spectrum to structure: Identifying molecules with Mass Spec Skills for Google Antigravity](https://deepmind.google/blog/interpreting-mass-spectra-with-google-antigravity/) | `scripts/home_paths.py`, `scripts/storage_and_bloat.py` |
| 2026-11-24 | Google Antigravity Blog | `REFERENCE` | [Leveling up game development for a good cause](https://antigravity.google/blog/leveling-up-game-development-for-a-good-cause) | — |
| 2026-11-24 | Google Blog — AI | `REFERENCE` | [How Gemini is changing the game for Golden State's organization and fans.](https://blog.google/products-and-platforms/products/gemini/gemini-golden-state/) | — |
| 2026-11-23 | Google Antigravity Blog | `CRITICAL` | [Expanding the Antigravity plugin ecosystem](https://antigravity.google/blog/plugin-ecosystem-momentum) | `plugin.json`, `mcp_config.json` |
| 2026-11-23 | Google Blog — AI | `REFERENCE` | [A more tailored Google Search that’s uniquely yours](https://blog.google/products-and-platforms/products/search/google-search-personal-intelligence-apps/) | — |
| 2026-11-23 | Google Blog — Developers & Tools | `REFERENCE` | [Introducing file slicing controls in the Gemini API](https://blog.google/innovation-and-ai/technology/developers-tools/file-slicing-controls/) | — |

## 5. Google Antigravity Docs (llms.txt) (177 pages)

Source: https://antigravity.google/llms.txt

### Core pages (16)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Homepage](https://antigravity.google/) | `REFERENCE` | — |
| [Download for macOS](https://antigravity.google/download/?os=mac) | `REFERENCE` | — |
| [Download for Windows](https://antigravity.google/download/?os=windows) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Download for Linux](https://antigravity.google/download/?os=linux) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Download for Googlebook](https://antigravity.google/download/?os=googlebook) | `REFERENCE` | — |
| [Pricing](https://antigravity.google/pricing/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Support](https://antigravity.google/support/) | `REFERENCE` | — |
| [Privacy](https://antigravity.google/privacy/) | `REFERENCE` | — |
| [Terms](https://antigravity.google/terms/) | `REFERENCE` | — |
| [Releases](https://antigravity.google/releases/) | `REFERENCE` | — |
| [Newsletter](https://antigravity.google/newsletter/) | `REFERENCE` | — |
| [Press](https://antigravity.google/press/) | `REFERENCE` | — |
| [Product directory](https://antigravity.google/product/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Use cases directory](https://antigravity.google/use-cases/) | `REFERENCE` | — |
| [Organization interest form](https://antigravity.google/interest-form/) | `REFERENCE` | — |
| [LLMs resource index](https://antigravity.google/llms.txt) | `REFERENCE` | — |

### Documentation / Changelog (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Changelog](https://antigravity.google/docs/changelog/) | `REFERENCE` | — |

### Products (4)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Antigravity App](https://antigravity.google/product/antigravity-2/) | `REFERENCE` | — |
| [Antigravity CLI](https://antigravity.google/product/antigravity-cli/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Antigravity IDE](https://antigravity.google/product/antigravity-ide/) | `REFERENCE` | — |
| [Antigravity SDK](https://antigravity.google/product/antigravity-sdk/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |

### Documentation / Antigravity for IDEs (17)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [IDE extensions](https://antigravity.google/docs/ide/extensions/) | `REFERENCE` | — |
| [Visual Studio Code](https://antigravity.google/docs/ide/extensions/vscode/) | `REFERENCE` | — |
| [Visual Studio](https://antigravity.google/docs/ide/extensions/visual-studio/) | `REFERENCE` | — |
| [Eclipse](https://antigravity.google/docs/ide/extensions/eclipse/) | `REFERENCE` | — |
| [IntelliJ-based IDEs](https://antigravity.google/docs/ide/extensions/jetbrains/) | `REFERENCE` | — |
| [Android Studio](https://antigravity.google/docs/ide/extensions/android-studio/) | `REFERENCE` | — |
| [Zed](https://antigravity.google/docs/ide/extensions/zed/) | `REFERENCE` | — |
| [Xcode](https://antigravity.google/docs/ide/extensions/xcode/) | `REFERENCE` | — |
| [Other editors (ACP)](https://antigravity.google/docs/ide/extensions/acp/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Tab](https://antigravity.google/docs/ide/tab/) | `REFERENCE` | — |
| [Side panel](https://antigravity.google/docs/ide/agent-side-panel/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Review changes in the editor](https://antigravity.google/docs/ide/review-changes-editor/) | `REFERENCE` | — |
| [Browser recordings](https://antigravity.google/docs/ide/browser-recordings/) | `REFERENCE` | — |
| [Overview](https://antigravity.google/docs/ide/browser/) | `REFERENCE` | — |
| [Allowlist and denylist](https://antigravity.google/docs/ide/allowlist-denylist/) | `REFERENCE` | — |
| [Chrome profile](https://antigravity.google/docs/ide/separate-chrome-profile/) | `REFERENCE` | — |
| [Workflows](https://antigravity.google/docs/ide/workflows/) | `REFERENCE` | — |

### Use cases (7)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Enterprise](https://antigravity.google/use-cases/enterprise/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Frontend](https://antigravity.google/use-cases/frontend/) | `REFERENCE` | — |
| [Fullstack](https://antigravity.google/use-cases/fullstack/) | `REFERENCE` | — |
| [Science](https://antigravity.google/use-cases/science/) | `REFERENCE` | — |
| [Marketer](https://antigravity.google/use-cases/marketer/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Product Management](https://antigravity.google/use-cases/product-management/) | `REFERENCE` | — |
| [Business Operations](https://antigravity.google/use-cases/business-operations/) | `REFERENCE` | — |

### Machine-readable APIs (6)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Learning index](https://antigravity.google/api/learning-index.json) | `REFERENCE` | — |
| [Releases](https://antigravity.google/api/releases.json) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Localized docs index](https://antigravity.google/api/i18n/de/docs-index.json) | `REFERENCE` | — |
| [Blog RSS feed](https://antigravity.google/blog/rss.xml) | `REFERENCE` | — |
| [Doc Markdown](https://antigravity.google/docs/getting-started.md) | `REFERENCE` | — |
| [API catalog](https://antigravity.google/.well-known/api-catalog) | `REFERENCE` | — |

### Documentation / Get started (6)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Choose your Antigravity](https://antigravity.google/docs/overview/) | `REFERENCE` | — |
| [Get started](https://antigravity.google/docs/getting-started/) | `REFERENCE` | — |
| [Authenticate](https://antigravity.google/docs/install/) | `REFERENCE` | — |
| [Choose a model](https://antigravity.google/docs/models/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Build with Google](https://antigravity.google/docs/build-with-google/) | `REFERENCE` | — |
| [Commands and keyboard shortcuts cheat sheet](https://antigravity.google/docs/cheatsheet/) | `REFERENCE` | — |

### Documentation / Antigravity App (51)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Feature overview](https://antigravity.google/docs/features/) | `REFERENCE` | — |
| [Mentions and quoting](https://antigravity.google/docs/at-mentions/) | `REFERENCE` | — |
| [Voice mode](https://antigravity.google/docs/voice-mode/) | `REFERENCE` | — |
| [Browser use](https://antigravity.google/docs/browser/) | `REFERENCE` | — |
| [Projects](https://antigravity.google/docs/projects/) | `REFERENCE` | — |
| [Fork conversations](https://antigravity.google/docs/fork/) | `REFERENCE` | — |
| [Search and command palette](https://antigravity.google/docs/search/) | `REFERENCE` | — |
| [Side panel and Overview panel](https://antigravity.google/docs/side-panel/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Remote Agents](https://antigravity.google/docs/remote-agents/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Remote Control](https://antigravity.google/docs/remote-control/) | `REFERENCE` | — |
| [Connect over SSH](https://antigravity.google/docs/ssh/) | `REFERENCE` | — |
| [Settings](https://antigravity.google/docs/settings/) | `REFERENCE` | — |
| [Agent settings](https://antigravity.google/docs/agent-settings/) | `REFERENCE` | — |
| [Artifact review](https://antigravity.google/docs/artifact-review/) | `REFERENCE` | — |
| [Customization discovery](https://antigravity.google/docs/customization-discovery/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [MCP](https://antigravity.google/docs/mcp/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [MCP Apps](https://antigravity.google/docs/mcp-apps/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Agent skills](https://antigravity.google/docs/skills/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Rules](https://antigravity.google/docs/rules/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Slash commands overview](https://antigravity.google/docs/slash-commands/) | `REFERENCE` | — |
| [Marketplace](https://antigravity.google/docs/marketplace/) | `REFERENCE` | — |
| [Plugins](https://antigravity.google/docs/plugins/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Hooks](https://antigravity.google/docs/hooks/) | `CRITICAL` | `hooks.json`, `scripts/hook_runner.py` |
| [Sidecars](https://antigravity.google/docs/sidecars/) | `REFERENCE` | — |
| [Permissions](https://antigravity.google/docs/permissions/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Terminal sandbox](https://antigravity.google/docs/sandbox/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Review changes](https://antigravity.google/docs/review-changes/) | `REFERENCE` | — |
| [Jupyter notebooks](https://antigravity.google/docs/jupyter-notebooks/) | `REFERENCE` | — |
| [Custom subagents](https://antigravity.google/docs/subagents/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Customizations command (/agy-customizations)](https://antigravity.google/docs/commands/agy-customizations/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Antigravity guide command (/antigravity-guide)](https://antigravity.google/docs/commands/antigravity-guide/) | `REFERENCE` | — |
| [Automation command (/automation)](https://antigravity.google/docs/commands/automation/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Boost deep reasoning (/boost)](https://antigravity.google/docs/boost/) | `REFERENCE` | — |
| [Browser command (/browser)](https://antigravity.google/docs/commands/browser/) | `REFERENCE` | — |
| [Side question command (/btw)](https://antigravity.google/docs/commands/btw/) | `REFERENCE` | — |
| [Compact command (/compact)](https://antigravity.google/docs/commands/compact/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Generative UI command (/generative\_ui)](https://antigravity.google/docs/commands/generative-ui/) | `REFERENCE` | — |
| [Goal command (/goal)](https://antigravity.google/docs/commands/goal/) | `REFERENCE` | — |
| [Grill me command (/grill-me)](https://antigravity.google/docs/commands/grill-me/) | `REFERENCE` | — |
| [Learn command (/learn)](https://antigravity.google/docs/commands/learn/) | `REFERENCE` | — |
| [MCP Apps development command (/mcp-app-development)](https://antigravity.google/docs/commands/mcp-app-development/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Plan (/plan)](https://antigravity.google/docs/plan/) | `REFERENCE` | — |
| [Dynamic Workflows (/run-workflow)](https://antigravity.google/docs/dynamic-workflows/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Schedule command (/schedule)](https://antigravity.google/docs/commands/schedule/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Swarm (/swarm)](https://antigravity.google/docs/swarm/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Teamwork agent teams (/teamwork)](https://antigravity.google/docs/teamwork/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Artifacts](https://antigravity.google/docs/artifacts/) | `REFERENCE` | — |
| [Plan](https://antigravity.google/docs/implementation-plan/) | `REFERENCE` | — |
| [Walkthrough](https://antigravity.google/docs/walkthrough/) | `REFERENCE` | — |
| [Screenshots](https://antigravity.google/docs/screenshots/) | `REFERENCE` | — |
| [Build plugins](https://antigravity.google/docs/build-plugins/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |

### Documentation / Antigravity CLI (28)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [CLI settings and tips](https://antigravity.google/docs/cli/using/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Migration](https://antigravity.google/docs/cli/gcli-migration/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Prompting and interaction](https://antigravity.google/docs/cli/prompting/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Headless mode](https://antigravity.google/docs/cli/headless/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Agent Client Protocol (ACP)](https://antigravity.google/docs/cli/acp/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Reviewing artifacts](https://antigravity.google/docs/cli/artifacts/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Managing conversations](https://antigravity.google/docs/cli/conversations/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Choose an execution mode](https://antigravity.google/docs/cli/modes/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Vim editor mode](https://antigravity.google/docs/cli/vim-editor-mode/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [CLI AI credits](https://antigravity.google/docs/cli/credits/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Status line customization](https://antigravity.google/docs/cli/statusline/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Terminal title customization](https://antigravity.google/docs/cli/title/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Agents command (/agents)](https://antigravity.google/docs/cli/commands/agents/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Changelog command (/changelog)](https://antigravity.google/docs/cli/commands/changelog/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Code search command (/codesearch)](https://antigravity.google/docs/cli/commands/codesearch/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Context command (/context)](https://antigravity.google/docs/cli/commands/context/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [AI credits command (/credits)](https://antigravity.google/docs/cli/commands/credits/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Diff command (/diff)](https://antigravity.google/docs/cli/commands/diff/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Effort command (/effort)](https://antigravity.google/docs/cli/commands/effort/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Permissions command (/permissions)](https://antigravity.google/docs/cli/commands/permissions/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Resume command (/resume)](https://antigravity.google/docs/cli/commands/resume/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Status line command (/statusline)](https://antigravity.google/docs/cli/commands/statusline/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Window title command (/title)](https://antigravity.google/docs/cli/commands/title/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Model quotas (/usage)](https://antigravity.google/docs/cli/commands/usage/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Voice mode and dictation (/voice)](https://antigravity.google/docs/cli/commands/voice/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [CLI best practices](https://antigravity.google/docs/cli/best-practices/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [CLI troubleshooting](https://antigravity.google/docs/cli/troubleshooting/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [CLI commands](https://antigravity.google/docs/cli/reference/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |

### Documentation / Learn (13)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Learn overview](https://antigravity.google/docs/learn/) | `REFERENCE` | — |
| [Prompting and instructions](https://antigravity.google/docs/learn/prompting/) | `REFERENCE` | — |
| [Context windows and tokens](https://antigravity.google/docs/learn/context-and-tokens/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [How AI agents work](https://antigravity.google/docs/learn/how-agents-work/) | `REFERENCE` | — |
| [Verification and guardrails](https://antigravity.google/docs/learn/verification-and-guardrails/) | `REFERENCE` | — |
| [Choosing a surface](https://antigravity.google/docs/learn/choosing-a-surface/) | `REFERENCE` | — |
| [Extending Antigravity](https://antigravity.google/docs/learn/extending-antigravity/) | `REFERENCE` | — |
| [Choosing an agent pattern](https://antigravity.google/docs/learn/choosing-an-agent-pattern/) | `REFERENCE` | — |
| [Working remotely](https://antigravity.google/docs/learn/working-remotely/) | `REFERENCE` | — |
| [Permissions and unattended runs](https://antigravity.google/docs/learn/permissions-and-unattended-runs/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Build a playable 3D browser world](https://antigravity.google/docs/learn/build-3d-browser-world/) | `REFERENCE` | — |
| [Build a live bouncing-ball odds game](https://antigravity.google/docs/learn/build-live-bouncing-ball-odds-game/) | `REFERENCE` | — |
| [Build a 3D pop-out poster studio](https://antigravity.google/docs/learn/build-3d-pop-out-poster-studio/) | `REFERENCE` | — |

### Documentation / Antigravity SDK (18)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Antigravity SDK overview](https://antigravity.google/docs/sdk/overview/) | `REFERENCE` | — |
| [Quickstart](https://antigravity.google/docs/sdk/quickstart/) | `REFERENCE` | — |
| [Authentication](https://antigravity.google/docs/sdk/authentication/) | `REFERENCE` | — |
| [Models and configuration](https://antigravity.google/docs/sdk/models/) | `REFERENCE` | — |
| [Local models](https://antigravity.google/docs/sdk/local-models/) | `REFERENCE` | — |
| [Personas and instructions](https://antigravity.google/docs/sdk/personas/) | `REFERENCE` | — |
| [Streaming and multimodal](https://antigravity.google/docs/sdk/streaming/) | `REFERENCE` | — |
| [Structured output](https://antigravity.google/docs/sdk/structured-output/) | `REFERENCE` | — |
| [Sessions and context](https://antigravity.google/docs/sdk/sessions/) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Tools and skills](https://antigravity.google/docs/sdk/tools/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [MCP](https://antigravity.google/docs/sdk/mcp/) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Subagents](https://antigravity.google/docs/sdk/subagents/) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Workflows](https://antigravity.google/docs/sdk/workflows/) | `REFERENCE` | — |
| [Lifecycle hooks and triggers](https://antigravity.google/docs/sdk/lifecycle/) | `CRITICAL` | `hooks.json`, `scripts/hook_runner.py` |
| [Policies and sandboxing](https://antigravity.google/docs/sdk/policies/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Observability, evals, and errors](https://antigravity.google/docs/sdk/observability/) | `REFERENCE` | — |
| [API reference](https://antigravity.google/docs/sdk/reference/) | `REFERENCE` | — |
| [Examples](https://antigravity.google/docs/sdk/examples/) | `REFERENCE` | — |

### Documentation / Migration (5)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Migrate from Claude Code](https://antigravity.google/docs/migration/claude-code/) | `REFERENCE` | — |
| [Migrate from Codex](https://antigravity.google/docs/migration/codex/) | `REFERENCE` | — |
| [Migrate from Cursor](https://antigravity.google/docs/migration/cursor/) | `REFERENCE` | — |
| [Firebase Studio migration](https://antigravity.google/docs/firebase-studio-migration/) | `REFERENCE` | — |
| [Workflows to skills migration](https://antigravity.google/docs/migration/workflows-to-skills/) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |

### Documentation / Enterprise (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Enterprise](https://antigravity.google/docs/enterprise/) | `REFERENCE` | — |

### Documentation / Workspace (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Google Workspace accounts](https://antigravity.google/docs/workspace/) | `REFERENCE` | — |

### Documentation / Pay as you go (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Pay as you go](https://antigravity.google/docs/pay-as-you-go/) | `REFERENCE` | — |

### Documentation / Plans (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Plans](https://antigravity.google/docs/plans/) | `REFERENCE` | — |

### Documentation / FAQ (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [FAQ](https://antigravity.google/docs/faq/) | `REFERENCE` | — |


## 6. Gemini API & AI Studio Docs (llms.txt) (358 pages)

Source: https://ai.google.dev/gemini-api/docs/llms.txt

### Get started (7)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Coding agent setup](https://aistudio.google.com/docs/coding-agents.md) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [API CLI](https://aistudio.google.com/docs/cli.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Overview](https://aistudio.google.com/docs.md) | `REFERENCE` | — |
| [Get started](https://aistudio.google.com/docs/get-started.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [API keys](https://aistudio.google.com/docs/api-key.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Pricing](https://aistudio.google.com/docs/pricing.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Agent setup prompt](https://aistudio.google.com/docs/agent-setup-prompt.md) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |

### Agent setup & developer tooling (2)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Gemini API plugin](https://github.com/google-gemini/gemini-skills) | `CRITICAL` | `hooks.json`, `scripts/hook_runner.py`, `plugin.json` |
| [Gemini Docs MCP server](https://gemini-api-docs-mcp.dev) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |

### Models (99)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [All models](https://aistudio.google.com/docs/models.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Choosing a model](https://aistudio.google.com/docs/choosing-a-model.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Neon](https://aistudio.google.com/docs/whats-new-gemini-4-neon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Carbon](https://aistudio.google.com/docs/whats-new-gemini-4-carbon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Hydrogen](https://aistudio.google.com/docs/whats-new-gemini-4-hydrogen.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Latest Gemini models](https://aistudio.google.com/docs/latest-model.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [What's new in Gemini 4 Argon](https://aistudio.google.com/docs/whats-new-gemini-4-argon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [What's new in Gemini 3.8](https://aistudio.google.com/docs/whats-new-gemini-3.8.md) | `REFERENCE` | — |
| [What's new in Gemini 3.6 and 3.5 Flash-Lite](https://aistudio.google.com/docs/whats-new-gemini-3.6.md) | `REFERENCE` | — |
| [What's new in Gemini 3.7](https://aistudio.google.com/docs/whats-new-gemini-3.7.md) | `REFERENCE` | — |
| [What's new in Gemini 3.5](https://aistudio.google.com/docs/whats-new-gemini-3.5.md) | `REFERENCE` | — |
| [Gemini 4 Live](https://aistudio.google.com/docs/models/gemini-4-live.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Live Translate](https://aistudio.google.com/docs/models/gemini-4-live-translate.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Neon specs](https://aistudio.google.com/docs/models/gemini-4-neon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Hydrogen specs](https://aistudio.google.com/docs/models/gemini-4-hydrogen.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Carbon specs](https://aistudio.google.com/docs/models/gemini-4-carbon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 4 Argon](https://aistudio.google.com/docs/models/gemini-4-argon.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Nano Banana 3](https://aistudio.google.com/docs/models/gemini-nano-banana-3.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Nano Banana 2.1](https://aistudio.google.com/docs/models/gemini-nano-banana-2.1.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash image (Nano Banana 2)](https://aistudio.google.com/docs/models/gemini-3.1-flash-image.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Pro preview](https://aistudio.google.com/docs/models/gemini-3.1-pro-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3 Pro preview](https://aistudio.google.com/docs/models/gemini-3-pro-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3 Pro image (Nano Banana Pro)](https://aistudio.google.com/docs/models/gemini-3-pro-image.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.8 Flash](https://aistudio.google.com/docs/models/gemini-3.8-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.8 Flash TTS](https://aistudio.google.com/docs/models/gemini-3.8-flash-tts.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.8 Flash-Lite TTS](https://aistudio.google.com/docs/models/gemini-3.8-flash-lite-tts.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.8 Live](https://aistudio.google.com/docs/models/gemini-3.8-live.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.8 Live Extended Thinking](https://aistudio.google.com/docs/models/gemini-3.8-live-extended-thinking.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.7 Flash](https://aistudio.google.com/docs/models/gemini-3.7-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.6 Flash](https://aistudio.google.com/docs/models/gemini-3.6-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.5 Flash](https://aistudio.google.com/docs/models/gemini-3.5-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.5 Flash-Lite](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Omni Flash](https://aistudio.google.com/docs/models/gemini-omni-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Genie 4](https://aistudio.google.com/docs/models/genie-4.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.5 Transcribe](https://aistudio.google.com/docs/models/gemini-3.5-transcribe.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash Lite image (Nano Banana 2 Lite)](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite-image.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.5 Live translate](https://aistudio.google.com/docs/models/gemini-3.5-live-translate-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3 Flash preview](https://aistudio.google.com/docs/models/gemini-3-flash-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash TTS (text-to-speech) preview](https://aistudio.google.com/docs/models/gemini-3.1-flash-tts-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Veo 3.1 Lite preview](https://aistudio.google.com/docs/models/veo-3.1-lite-generate-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash live preview](https://aistudio.google.com/docs/models/gemini-3.1-flash-live-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash-Lite](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 3.1 Flash-Lite preview](https://aistudio.google.com/docs/models/gemini-3.1-flash-lite-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash](https://aistudio.google.com/docs/models/gemini-2.5-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash preview](https://aistudio.google.com/docs/models/gemini-2.5-flash-preview-09-2025.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash image (Nano Banana)](https://aistudio.google.com/docs/models/gemini-2.5-flash-image.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash live preview](https://aistudio.google.com/docs/models/gemini-2.5-flash-native-audio-preview-12-2025.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash text-to-speech](https://aistudio.google.com/docs/models/gemini-2.5-flash-preview-tts.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash-Lite](https://aistudio.google.com/docs/models/gemini-2.5-flash-lite.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Flash-Lite preview](https://aistudio.google.com/docs/models/gemini-2.5-flash-lite-preview-09-2025.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Pro](https://aistudio.google.com/docs/models/gemini-2.5-pro.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 Pro text-to-speech](https://aistudio.google.com/docs/models/gemini-2.5-pro-preview-tts.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.5 computer use model](https://aistudio.google.com/docs/models/gemini-2.5-computer-use-preview-10-2025.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.0 Flash](https://aistudio.google.com/docs/models/gemini-2.0-flash.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini 2.0 Flash-Lite](https://aistudio.google.com/docs/models/gemini-2.0-flash-lite.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Imagen 4](https://aistudio.google.com/docs/models/imagen.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Veo 3.1](https://aistudio.google.com/docs/models/veo-3.1-generate-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Veo 2.0](https://aistudio.google.com/docs/models/veo-2.0-generate-001.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Embedding model](https://aistudio.google.com/docs/models/gemini-embedding-001.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Embedding 2 model](https://aistudio.google.com/docs/models/gemini-embedding-2.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Embedding 2 preview model](https://aistudio.google.com/docs/models/gemini-embedding-2-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Decision 1](https://aistudio.google.com/docs/models/gemini-decision-1.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Robotics ER 2](https://aistudio.google.com/docs/models/gemini-robotics-er-2-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Robotics ER 2 streaming](https://aistudio.google.com/docs/models/gemini-robotics-er-2-streaming-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Robotics-ER 1.5](https://aistudio.google.com/docs/models/gemini-robotics-er-1.5-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Robotics-ER 1.6](https://aistudio.google.com/docs/models/gemini-robotics-er-1.6-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Deep Research Pro preview](https://aistudio.google.com/docs/models/deep-research-pro-preview-12-2025.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Deep Research preview](https://aistudio.google.com/docs/models/deep-research-preview-04-2026.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Deep Research Max preview](https://aistudio.google.com/docs/models/deep-research-max-preview-04-2026.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Antigravity preview 05-2026](https://aistudio.google.com/docs/models/antigravity-preview-05-2026.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Antigravity preview 09-2026](https://aistudio.google.com/docs/models/antigravity-preview-09-2026.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Lyria RealTime experimental](https://aistudio.google.com/docs/models/lyria-realtime-exp.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Lyria 3.5](https://aistudio.google.com/docs/models/lyria-3.5.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Lyria 3 Clip preview](https://aistudio.google.com/docs/models/lyria-3-clip-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Lyria 3 Pro preview](https://aistudio.google.com/docs/models/lyria-3-pro-preview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Decisions](https://aistudio.google.com/docs/decisions-api.md) | `REFERENCE` | — |
| [Nano Banana](https://aistudio.google.com/docs/image-generation.md) | `REFERENCE` | — |
| [Live](https://aistudio.google.com/docs/live-api.md) | `REFERENCE` | — |
| [Live translate](https://aistudio.google.com/docs/live-api/live-translate.md) | `REFERENCE` | — |
| [Text-to-speech — Overview](https://aistudio.google.com/docs/speech-generation.md) | `REFERENCE` | — |
| [Text-to-speech — Voice design](https://aistudio.google.com/docs/voice-design.md) | `REFERENCE` | — |
| [Text-to-speech — Voice replication](https://aistudio.google.com/docs/voice-replication.md) | `REFERENCE` | — |
| [Text-to-speech — Voice remixing](https://aistudio.google.com/docs/voice-remixing.md) | `REFERENCE` | — |
| [Transcribe](https://aistudio.google.com/docs/transcribe.md) | `REFERENCE` | — |
| [Embeddings](https://aistudio.google.com/docs/embeddings.md) | `REFERENCE` | — |
| [Lyria 3.5 — Lyria 3.5 & Lyria Clip](https://aistudio.google.com/docs/music-generation.md) | `REFERENCE` | — |
| [Lyria 3.5 — Lyria RealTime](https://aistudio.google.com/docs/realtime-music-generation.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Lyria 3.5 — Lyria prompt guide](https://aistudio.google.com/docs/lyria-prompt-guide.md) | `REFERENCE` | — |
| [Genie 4 — Overview](https://aistudio.google.com/docs/genie.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Genie 4 — Prompt guide](https://aistudio.google.com/docs/genie-prompting.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Omni Flash](https://aistudio.google.com/docs/omni.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Robotics — Overview](https://aistudio.google.com/docs/robotics-overview.md) | `REFERENCE` | — |
| [Robotics — Spatial reasoning](https://aistudio.google.com/docs/robotics-spatial.md) | `REFERENCE` | — |
| [Robotics — Agentic vision](https://aistudio.google.com/docs/robotics-agentic.md) | `REFERENCE` | — |
| [Robotics — Task orchestration](https://aistudio.google.com/docs/robotics-orchestration.md) | `REFERENCE` | — |
| [Robotics — With streaming](https://aistudio.google.com/docs/robotics-streaming.md) | `REFERENCE` | — |
| [Robotics — Video understanding](https://aistudio.google.com/docs/robotics-video-progress.md) | `REFERENCE` | — |
| [Veo](https://aistudio.google.com/docs/veo.md) | `REFERENCE` | — |
| [Imagen](https://aistudio.google.com/docs/imagen.md) | `REFERENCE` | — |

### Core capabilities (12)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Text](https://aistudio.google.com/docs/text-generation.md) | `REFERENCE` | — |
| [Image — Image understanding](https://aistudio.google.com/docs/image-understanding.md) | `REFERENCE` | — |
| [Video — Video overview](https://aistudio.google.com/docs/video.md) | `REFERENCE` | — |
| [Video — Video understanding](https://aistudio.google.com/docs/video-understanding.md) | `REFERENCE` | — |
| [Documents](https://aistudio.google.com/docs/document-processing.md) | `REFERENCE` | — |
| [Speech and audio — Audio understanding](https://aistudio.google.com/docs/audio.md) | `REFERENCE` | — |
| [Thinking — Thinking](https://aistudio.google.com/docs/thinking.md) | `REFERENCE` | — |
| [Thinking — Thought signatures](https://aistudio.google.com/docs/thought-signatures.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Structured outputs](https://aistudio.google.com/docs/structured-output.md) | `REFERENCE` | — |
| [Function calling](https://aistudio.google.com/docs/function-calling.md) | `REFERENCE` | — |
| [Long context](https://aistudio.google.com/docs/long-context.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Long decode](https://aistudio.google.com/docs/long-decode.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### Agents (8)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Overview](https://aistudio.google.com/docs/agents.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Quickstart](https://aistudio.google.com/docs/managed-agents-quickstart.md) | `REFERENCE` | — |
| [Antigravity agent](https://aistudio.google.com/docs/antigravity-agent.md) | `REFERENCE` | — |
| [Building managed agents](https://aistudio.google.com/docs/custom-agents.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Environments](https://aistudio.google.com/docs/agent-environment.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Credentials](https://aistudio.google.com/docs/agent-credentials.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Hooks](https://aistudio.google.com/docs/agent-hooks.md) | `CRITICAL` | `hooks.json`, `scripts/hook_runner.py`, `scripts/home_paths.py` |
| [Deep Research agent](https://aistudio.google.com/docs/deep-research.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### Tools (9)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Overview](https://aistudio.google.com/docs/tools.md) | `REFERENCE` | — |
| [Google Search](https://aistudio.google.com/docs/google-search.md) | `REFERENCE` | — |
| [Google Maps](https://aistudio.google.com/docs/maps-grounding.md) | `REFERENCE` | — |
| [Code execution](https://aistudio.google.com/docs/code-execution.md) | `REFERENCE` | — |
| [URL context](https://aistudio.google.com/docs/url-context.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Computer use](https://aistudio.google.com/docs/computer-use.md) | `REFERENCE` | — |
| [File search](https://aistudio.google.com/docs/file-search.md) | `REFERENCE` | — |
| [Tool retrieval](https://aistudio.google.com/docs/tool-retrieval.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Combine tools and function calling](https://aistudio.google.com/docs/tool-combination.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### Live API (9)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Get started — Using GenAI SDK](https://aistudio.google.com/docs/live-api/get-started-sdk.md) | `REFERENCE` | — |
| [Get started — Using WebSockets](https://aistudio.google.com/docs/live-api/get-started-websocket.md) | `REFERENCE` | — |
| [Capabilities](https://aistudio.google.com/docs/live-api/capabilities.md) | `REFERENCE` | — |
| [Thinking](https://aistudio.google.com/docs/live-api/thinking.md) | `REFERENCE` | — |
| [Live transcription](https://aistudio.google.com/docs/live-api/live-transcribe.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Tool use](https://aistudio.google.com/docs/live-api/tools.md) | `REFERENCE` | — |
| [Session management](https://aistudio.google.com/docs/live-api/session-management.md) | `REFERENCE` | — |
| [Ephemeral tokens](https://aistudio.google.com/docs/live-api/ephemeral-tokens.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Best practices](https://aistudio.google.com/docs/live-api/best-practices.md) | `REFERENCE` | — |

### Optimization (6)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Overview](https://aistudio.google.com/docs/optimization.md) | `REFERENCE` | — |
| [Batch API](https://aistudio.google.com/docs/batch-api.md) | `REFERENCE` | — |
| [Webhooks](https://aistudio.google.com/docs/webhooks.md) | `REFERENCE` | — |
| [Flex inference](https://aistudio.google.com/docs/flex-inference.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Priority inference](https://aistudio.google.com/docs/priority-inference.md) | `REFERENCE` | — |
| [Context caching](https://aistudio.google.com/docs/caching.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### Guides (19)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Interactions API](https://aistudio.google.com/docs/interactions-overview.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Streaming](https://aistudio.google.com/docs/streaming.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Background execution](https://aistudio.google.com/docs/background-execution.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Mid-conversation system instructions](https://aistudio.google.com/docs/mid-conversation-instructions.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [File input — Input methods](https://aistudio.google.com/docs/file-input-methods.md) | `REFERENCE` | — |
| [File input — Files API](https://aistudio.google.com/docs/files.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [OpenAI compatibility](https://aistudio.google.com/docs/openai.md) | `REFERENCE` | — |
| [Media resolution](https://aistudio.google.com/docs/media-resolution.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Token counting](https://aistudio.google.com/docs/tokens.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Prompt engineering](https://aistudio.google.com/docs/prompting-strategies.md) | `REFERENCE` | — |
| [Logs — Get started with logs](https://aistudio.google.com/docs/logs-datasets.md) | `REFERENCE` | — |
| [Logs — Data logs and sharing](https://aistudio.google.com/docs/logs-policy.md) | `REFERENCE` | — |
| [Safety — Safety settings](https://aistudio.google.com/docs/safety-settings.md) | `REFERENCE` | — |
| [Safety — Safety guidance](https://aistudio.google.com/docs/safety-guidance.md) | `REFERENCE` | — |
| [Frameworks — LangChain & LangGraph](https://aistudio.google.com/docs/langgraph-example.md) | `REFERENCE` | — |
| [Frameworks — CrewAI](https://aistudio.google.com/docs/crewai-example.md) | `REFERENCE` | — |
| [Frameworks — LlamaIndex](https://aistudio.google.com/docs/llama-index.md) | `REFERENCE` | — |
| [Frameworks — Vercel AI SDK](https://aistudio.google.com/docs/vercel-ai-sdk-example.md) | `REFERENCE` | — |
| [Frameworks — Temporal](https://aistudio.google.com/docs/temporal-example.md) | `REFERENCE` | — |

### Google AI Studio (13)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Overview](https://aistudio.google.com/docs/ai-studio.md) | `REFERENCE` | — |
| [Playground quickstart](https://aistudio.google.com/docs/ai-studio-quickstart.md) | `REFERENCE` | — |
| [Agents in AI Studio](https://aistudio.google.com/docs/aistudio-agents.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Build apps — Overview](https://aistudio.google.com/docs/aistudio-build-mode.md) | `REFERENCE` | — |
| [Build apps — Full-stack web apps](https://aistudio.google.com/docs/aistudio-fullstack.md) | `REFERENCE` | — |
| [Build apps — Android apps](https://aistudio.google.com/docs/aistudio-android.md) | `REFERENCE` | — |
| [Build apps — Publish your app](https://aistudio.google.com/docs/aistudio-deploying.md) | `REFERENCE` | — |
| [Build apps — Custom domains](https://aistudio.google.com/docs/aistudio-custom-domains.md) | `REFERENCE` | — |
| [Plans and access — Google AI plans](https://aistudio.google.com/docs/google-ai-plans.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Plans and access — Google AI Ultra in coding agents](https://aistudio.google.com/docs/google-ai-plan-in-other-apps.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Plans and access — Google Workspace access](https://aistudio.google.com/docs/workspace.md) | `REFERENCE` | — |
| [Troubleshoot AI Studio](https://aistudio.google.com/docs/troubleshoot-ai-studio.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Try out LearnLM](https://aistudio.google.com/docs/learnlm.md) | `REFERENCE` | — |

### Resources (14)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Release notes](https://aistudio.google.com/docs/changelog.md) | `REFERENCE` | — |
| [Deprecations](https://aistudio.google.com/docs/deprecations.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Libraries](https://aistudio.google.com/docs/libraries.md) | `REFERENCE` | — |
| [Migration — To GenAI SDK](https://aistudio.google.com/docs/migrate.md) | `REFERENCE` | — |
| [Migration — To Interactions API](https://aistudio.google.com/docs/migrate-to-interactions.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Migration — Interactions breaking changes (May 2026)](https://aistudio.google.com/docs/interactions-breaking-changes-may-2026.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Rate limits](https://aistudio.google.com/docs/rate-limits.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Billing info](https://aistudio.google.com/docs/billing.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Project and account verification](https://aistudio.google.com/docs/verification.md) | `REFERENCE` | — |
| [API troubleshooting](https://aistudio.google.com/docs/troubleshooting.md) | `REFERENCE` | — |
| [API errors](https://aistudio.google.com/docs/api-errors.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Partner and library integrations](https://aistudio.google.com/docs/partner-integration.md) | `REFERENCE` | — |
| [Google Cloud Platform — Gemini Enterprise Agent Platform Gemini API](https://aistudio.google.com/docs/migrate-to-cloud.md) | `REFERENCE` | — |
| [Google Cloud Platform — OAuth authentication](https://aistudio.google.com/docs/oauth.md) | `REFERENCE` | — |

### Policies (6)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Terms of service](https://aistudio.google.com/docs/terms.md) | `REFERENCE` | — |
| [Additional Terms of Service archive](https://aistudio.google.com/docs/terms-archive/index.md) | `REFERENCE` | — |
| [Available regions](https://aistudio.google.com/docs/available-regions.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Abuse monitoring](https://aistudio.google.com/docs/usage-policies.md) | `REFERENCE` | — |
| [Feedback information](https://aistudio.google.com/docs/feedback-policies.md) | `REFERENCE` | — |
| [Documentation policy](https://aistudio.google.com/docs/documentation-policy.md) | `REFERENCE` | — |

### API reference (2)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Overview](https://aistudio.google.com/api-reference.md) | `REFERENCE` | — |
| [API versions](https://aistudio.google.com/api-reference/api-versions.md) | `REFERENCE` | — |

### API reference — Core APIs (17)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Interactions API — Overview](https://aistudio.google.com/api-reference/interactions-api.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — Overview (v1)](https://aistudio.google.com/api-reference/interactions-api.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — create](https://aistudio.google.com/api-reference/interactions-api/create-interaction.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — create (v1)](https://aistudio.google.com/api-reference/interactions-api/create-interaction.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — cancel](https://aistudio.google.com/api-reference/interactions-api/cancel-interaction-by-id.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — cancel (v1)](https://aistudio.google.com/api-reference/interactions-api/cancel-interaction-by-id.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — get](https://aistudio.google.com/api-reference/interactions-api/get-interaction-by-id.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — get (v1)](https://aistudio.google.com/api-reference/interactions-api/get-interaction-by-id.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — delete](https://aistudio.google.com/api-reference/interactions-api/delete-interaction.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Interactions API — delete (v1)](https://aistudio.google.com/api-reference/interactions-api/delete-interaction.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [GenerateContent — Overview](https://aistudio.google.com/api-reference/generate-content.md) | `REFERENCE` | — |
| [GenerateContent — Overview (v1)](https://aistudio.google.com/api-reference/generate-content.md?api-version=v1) | `REFERENCE` | — |
| [GenerateContent — generateContent](https://aistudio.google.com/api-reference/generate-content/generate-content.md) | `REFERENCE` | — |
| [GenerateContent — generateContent (v1)](https://aistudio.google.com/api-reference/generate-content/generate-content.md?api-version=v1) | `REFERENCE` | — |
| [GenerateContent — streamGenerateContent](https://aistudio.google.com/api-reference/generate-content/stream-generate-content.md) | `REFERENCE` | — |
| [GenerateContent — streamGenerateContent (v1)](https://aistudio.google.com/api-reference/generate-content/stream-generate-content.md?api-version=v1) | `REFERENCE` | — |
| [GenerateContent — createToken](https://aistudio.google.com/api-reference/generate-content/create-token.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### API reference — Real-time APIs (4)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Live API — Overview](https://aistudio.google.com/api-reference/live.md) | `REFERENCE` | — |
| [Live API — Starting a Live session](https://aistudio.google.com/api-reference/live/bidi-generate-content.md) | `REFERENCE` | — |
| [Live Music API — Overview](https://aistudio.google.com/api-reference/live-music.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Live Music API — Starting a Live Music session](https://aistudio.google.com/api-reference/live-music/bidi-generate-music.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |

### API reference — Agent APIs (42)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Agents — Overview](https://aistudio.google.com/api-reference/agents.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Agents — create](https://aistudio.google.com/api-reference/agents/create-agent.md) | `REFERENCE` | — |
| [Agents — list](https://aistudio.google.com/api-reference/agents/list-agents.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Agents — get](https://aistudio.google.com/api-reference/agents/get-agent.md) | `REFERENCE` | — |
| [Agents — delete](https://aistudio.google.com/api-reference/agents/delete-agent.md) | `REFERENCE` | — |
| [Environments — Overview](https://aistudio.google.com/api-reference/environments.md) | `REFERENCE` | — |
| [Environments — create](https://aistudio.google.com/api-reference/environments/create-environment.md) | `REFERENCE` | — |
| [Environments — list](https://aistudio.google.com/api-reference/environments/list-environments.md) | `REFERENCE` | — |
| [Environments — getEnvironmentFiles](https://aistudio.google.com/api-reference/environments/get-environment-files.md) | `REFERENCE` | — |
| [Environments — get](https://aistudio.google.com/api-reference/environments/get-environment.md) | `REFERENCE` | — |
| [Environments — startEnvironmentFileUpload](https://aistudio.google.com/api-reference/environments/start-environment-file-upload.md) | `REFERENCE` | — |
| [Environments — delete](https://aistudio.google.com/api-reference/environments/delete-environment.md) | `REFERENCE` | — |
| [Triggers — Overview](https://aistudio.google.com/api-reference/triggers.md) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Triggers — create](https://aistudio.google.com/api-reference/triggers/create-trigger.md) | `HIGH` | `scripts/subagent_ledger.py`, `scripts/fanout_detectors.py`, `scripts/worker_health.py` |
| [Triggers — runTrigger](https://aistudio.google.com/api-reference/triggers/run-trigger.md) | `REFERENCE` | — |
| [Triggers — list](https://aistudio.google.com/api-reference/triggers/list-triggers.md) | `REFERENCE` | — |
| [Triggers — get](https://aistudio.google.com/api-reference/triggers/get-trigger.md) | `REFERENCE` | — |
| [Triggers — listTriggerExecutions](https://aistudio.google.com/api-reference/triggers/list-trigger-executions.md) | `REFERENCE` | — |
| [Triggers — update](https://aistudio.google.com/api-reference/triggers/update-trigger.md) | `REFERENCE` | — |
| [Triggers — delete](https://aistudio.google.com/api-reference/triggers/delete-trigger.md) | `REFERENCE` | — |
| [Webhooks — Overview](https://aistudio.google.com/api-reference/webhooks.md) | `REFERENCE` | — |
| [Webhooks — Overview (v1)](https://aistudio.google.com/api-reference/webhooks.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — create](https://aistudio.google.com/api-reference/webhooks/create-webhook.md) | `REFERENCE` | — |
| [Webhooks — create (v1)](https://aistudio.google.com/api-reference/webhooks/create-webhook.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — pingWebhook](https://aistudio.google.com/api-reference/webhooks/ping-webhook.md) | `REFERENCE` | — |
| [Webhooks — pingWebhook (v1)](https://aistudio.google.com/api-reference/webhooks/ping-webhook.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — rotateSigningSecret](https://aistudio.google.com/api-reference/webhooks/rotate-signing-secret.md) | `REFERENCE` | — |
| [Webhooks — rotateSigningSecret (v1)](https://aistudio.google.com/api-reference/webhooks/rotate-signing-secret.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — list](https://aistudio.google.com/api-reference/webhooks/list-webhooks.md) | `REFERENCE` | — |
| [Webhooks — list (v1)](https://aistudio.google.com/api-reference/webhooks/list-webhooks.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — get](https://aistudio.google.com/api-reference/webhooks/get-webhook.md) | `REFERENCE` | — |
| [Webhooks — get (v1)](https://aistudio.google.com/api-reference/webhooks/get-webhook.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — update](https://aistudio.google.com/api-reference/webhooks/update-webhook.md) | `REFERENCE` | — |
| [Webhooks — update (v1)](https://aistudio.google.com/api-reference/webhooks/update-webhook.md?api-version=v1) | `REFERENCE` | — |
| [Webhooks — delete](https://aistudio.google.com/api-reference/webhooks/delete-webhook.md) | `REFERENCE` | — |
| [Webhooks — delete (v1)](https://aistudio.google.com/api-reference/webhooks/delete-webhook.md?api-version=v1) | `REFERENCE` | — |
| [Credentials — Overview](https://aistudio.google.com/api-reference/credentials.md) | `CRITICAL` | `plugin.json`, `mcp_config.json`, `scripts/mcp_server.py` |
| [Credentials — create](https://aistudio.google.com/api-reference/credentials/create-credential.md) | `REFERENCE` | — |
| [Credentials — list](https://aistudio.google.com/api-reference/credentials/list-credentials.md) | `REFERENCE` | — |
| [Credentials — get](https://aistudio.google.com/api-reference/credentials/get-credential.md) | `REFERENCE` | — |
| [Credentials — update](https://aistudio.google.com/api-reference/credentials/update-credential.md) | `REFERENCE` | — |
| [Credentials — delete](https://aistudio.google.com/api-reference/credentials/delete-credential.md) | `REFERENCE` | — |

### API reference — Platform APIs (88)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Files API — Overview](https://aistudio.google.com/api-reference/files.md) | `REFERENCE` | — |
| [Files API — Overview (v1)](https://aistudio.google.com/api-reference/files.md?api-version=v1) | `REFERENCE` | — |
| [Files API — get](https://aistudio.google.com/api-reference/files/get-file.md) | `REFERENCE` | — |
| [Files API — get (v1)](https://aistudio.google.com/api-reference/files/get-file.md?api-version=v1) | `REFERENCE` | — |
| [Files API — list](https://aistudio.google.com/api-reference/files/list-files.md) | `REFERENCE` | — |
| [Files API — list (v1)](https://aistudio.google.com/api-reference/files/list-files.md?api-version=v1) | `REFERENCE` | — |
| [Files API — delete](https://aistudio.google.com/api-reference/files/delete-file.md) | `REFERENCE` | — |
| [Files API — delete (v1)](https://aistudio.google.com/api-reference/files/delete-file.md?api-version=v1) | `REFERENCE` | — |
| [Files API — registerFiles](https://aistudio.google.com/api-reference/files/register-files.md) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Files API — registerFiles (v1)](https://aistudio.google.com/api-reference/files/register-files.md?api-version=v1) | `HIGH` | `scripts/home_paths.py`, `scripts/storage_and_bloat.py`, `scripts/doctor.py` |
| [Files API — create](https://aistudio.google.com/api-reference/files/create-file.md) | `REFERENCE` | — |
| [Files API — create (v1)](https://aistudio.google.com/api-reference/files/create-file.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — Overview](https://aistudio.google.com/api-reference/file-search/file-search-stores.md) | `REFERENCE` | — |
| [File Search stores — Overview (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — create](https://aistudio.google.com/api-reference/file-search/file-search-stores/create-file-search-store.md) | `REFERENCE` | — |
| [File Search stores — create (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/create-file-search-store.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — delete](https://aistudio.google.com/api-reference/file-search/file-search-stores/delete-file-search-store.md) | `REFERENCE` | — |
| [File Search stores — delete (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/delete-file-search-store.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — get](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store.md) | `REFERENCE` | — |
| [File Search stores — get (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — list](https://aistudio.google.com/api-reference/file-search/file-search-stores/list-file-search-stores.md) | `REFERENCE` | — |
| [File Search stores — list (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/list-file-search-stores.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — importFile](https://aistudio.google.com/api-reference/file-search/file-search-stores/import-file.md) | `REFERENCE` | — |
| [File Search stores — importFile (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/import-file.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — getFileSearchStoreOperation](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store-operation.md) | `REFERENCE` | — |
| [File Search stores — getFileSearchStoreOperation (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store-operation.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — getFileSearchStoreUploadOperation](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store-upload-operation.md) | `REFERENCE` | — |
| [File Search stores — getFileSearchStoreUploadOperation (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/get-file-search-store-upload-operation.md?api-version=v1) | `REFERENCE` | — |
| [File Search stores — uploadToFileSearchStore](https://aistudio.google.com/api-reference/file-search/file-search-stores/upload-to-file-search-store.md) | `REFERENCE` | — |
| [File Search stores — uploadToFileSearchStore (v1)](https://aistudio.google.com/api-reference/file-search/file-search-stores/upload-to-file-search-store.md?api-version=v1) | `REFERENCE` | — |
| [File Search documents — Overview](https://aistudio.google.com/api-reference/file-search/documents.md) | `REFERENCE` | — |
| [File Search documents — Overview (v1)](https://aistudio.google.com/api-reference/file-search/documents.md?api-version=v1) | `REFERENCE` | — |
| [File Search documents — delete](https://aistudio.google.com/api-reference/file-search/documents/delete-document.md) | `REFERENCE` | — |
| [File Search documents — delete (v1)](https://aistudio.google.com/api-reference/file-search/documents/delete-document.md?api-version=v1) | `REFERENCE` | — |
| [File Search documents — get](https://aistudio.google.com/api-reference/file-search/documents/get-document.md) | `REFERENCE` | — |
| [File Search documents — get (v1)](https://aistudio.google.com/api-reference/file-search/documents/get-document.md?api-version=v1) | `REFERENCE` | — |
| [File Search documents — list](https://aistudio.google.com/api-reference/file-search/documents/list-documents.md) | `REFERENCE` | — |
| [File Search documents — list (v1)](https://aistudio.google.com/api-reference/file-search/documents/list-documents.md?api-version=v1) | `REFERENCE` | — |
| [Caching — Overview](https://aistudio.google.com/api-reference/caching.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Caching — create](https://aistudio.google.com/api-reference/caching/create-cached-content.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Caching — list](https://aistudio.google.com/api-reference/caching/list-cached-contents.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Caching — get](https://aistudio.google.com/api-reference/caching/get-cached-content.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Caching — update](https://aistudio.google.com/api-reference/caching/update-cached-content.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Caching — delete](https://aistudio.google.com/api-reference/caching/delete-cached-content.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Embeddings — Overview](https://aistudio.google.com/api-reference/embeddings.md) | `REFERENCE` | — |
| [Embeddings — Overview (v1)](https://aistudio.google.com/api-reference/embeddings.md?api-version=v1) | `REFERENCE` | — |
| [Embeddings — embedContent](https://aistudio.google.com/api-reference/embeddings/embed-content.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Embeddings — embedContent (v1)](https://aistudio.google.com/api-reference/embeddings/embed-content.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Embeddings — batchEmbedContents](https://aistudio.google.com/api-reference/embeddings/batch-embed-contents.md) | `REFERENCE` | — |
| [Embeddings — batchEmbedContents (v1)](https://aistudio.google.com/api-reference/embeddings/batch-embed-contents.md?api-version=v1) | `REFERENCE` | — |
| [Embeddings — asyncBatchEmbedContent](https://aistudio.google.com/api-reference/embeddings/async-batch-embed-content.md) | `REFERENCE` | — |
| [Embeddings — asyncBatchEmbedContent (v1)](https://aistudio.google.com/api-reference/embeddings/async-batch-embed-content.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — Overview](https://aistudio.google.com/api-reference/batch-api.md) | `REFERENCE` | — |
| [Batch API — Overview (v1)](https://aistudio.google.com/api-reference/batch-api.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — batchGenerateContent](https://aistudio.google.com/api-reference/batch-api/batch-generate-content.md) | `REFERENCE` | — |
| [Batch API — batchGenerateContent (v1)](https://aistudio.google.com/api-reference/batch-api/batch-generate-content.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — asyncBatchEmbedContent](https://aistudio.google.com/api-reference/batch-api/async-batch-embed-content.md) | `REFERENCE` | — |
| [Batch API — asyncBatchEmbedContent (v1)](https://aistudio.google.com/api-reference/batch-api/async-batch-embed-content.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — get](https://aistudio.google.com/api-reference/batch-api/get-batch.md) | `REFERENCE` | — |
| [Batch API — get (v1)](https://aistudio.google.com/api-reference/batch-api/get-batch.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — list](https://aistudio.google.com/api-reference/batch-api/list-batches.md) | `REFERENCE` | — |
| [Batch API — list (v1)](https://aistudio.google.com/api-reference/batch-api/list-batches.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — cancel](https://aistudio.google.com/api-reference/batch-api/cancel-batch.md) | `REFERENCE` | — |
| [Batch API — cancel (v1)](https://aistudio.google.com/api-reference/batch-api/cancel-batch.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — delete](https://aistudio.google.com/api-reference/batch-api/delete-batch.md) | `REFERENCE` | — |
| [Batch API — delete (v1)](https://aistudio.google.com/api-reference/batch-api/delete-batch.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — update](https://aistudio.google.com/api-reference/batch-api/update-generate-content-batch.md) | `REFERENCE` | — |
| [Batch API — update (v1)](https://aistudio.google.com/api-reference/batch-api/update-generate-content-batch.md?api-version=v1) | `REFERENCE` | — |
| [Batch API — updateEmbedContentBatch](https://aistudio.google.com/api-reference/batch-api/update-embed-content-batch.md) | `REFERENCE` | — |
| [Batch API — updateEmbedContentBatch (v1)](https://aistudio.google.com/api-reference/batch-api/update-embed-content-batch.md?api-version=v1) | `REFERENCE` | — |
| [Tokens — Overview](https://aistudio.google.com/api-reference/tokens.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Tokens — Overview (v1)](https://aistudio.google.com/api-reference/tokens.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Tokens — countTokens](https://aistudio.google.com/api-reference/tokens/count-tokens.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Tokens — countTokens (v1)](https://aistudio.google.com/api-reference/tokens/count-tokens.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Voices — Overview](https://aistudio.google.com/api-reference/voices.md) | `REFERENCE` | — |
| [Voices — create](https://aistudio.google.com/api-reference/voices/create-voice.md) | `REFERENCE` | — |
| [Voices — list](https://aistudio.google.com/api-reference/voices/list-voices.md) | `REFERENCE` | — |
| [Voices — get](https://aistudio.google.com/api-reference/voices/get-voice.md) | `REFERENCE` | — |
| [Voices — delete](https://aistudio.google.com/api-reference/voices/delete-voice.md) | `REFERENCE` | — |
| [Model API — Overview](https://aistudio.google.com/api-reference/models.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Model API — Overview (v1)](https://aistudio.google.com/api-reference/models.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Model API — get](https://aistudio.google.com/api-reference/models/get-model.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Model API — get (v1)](https://aistudio.google.com/api-reference/models/get-model.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Model API — list](https://aistudio.google.com/api-reference/models/list-models.md) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Model API — list (v1)](https://aistudio.google.com/api-reference/models/list-models.md?api-version=v1) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
| [Gemini Decisions API — Overview](https://aistudio.google.com/api-reference/decisions.md) | `REFERENCE` | — |
| [Gemini Decisions API — create](https://aistudio.google.com/api-reference/decisions/create-decision.md) | `REFERENCE` | — |
| [All methods](https://aistudio.google.com/api-reference/all-methods.md) | `REFERENCE` | — |

### Optional (1)

| Page | Priority | `agy-scope` Targets |
| --- | --- | --- |
| [Full documentation corpus (llms-full.txt)](https://aistudio.google.com/llms-full.txt) | `CRITICAL` | `scripts/pricing_and_cost.py`, `scripts/quota_collector.py`, `scripts/transcript_metrics.py` |
