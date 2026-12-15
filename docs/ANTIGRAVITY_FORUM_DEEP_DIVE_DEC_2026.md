# Google Antigravity Forum Deep Dive (Dec 8–15, 2026)

**Source:** `https://discuss.ai.google.dev` (Category 64 `Google Antigravity`, plus `antigravity`-tagged threads in Categories 4 & 6, and official `antigravity.google` / `github.com/google-antigravity/antigravity-cli` release feeds)  
**Snapshot Window:** December 8–15, 2026 (through `2026-12-15T05:50Z`, topic ID `214194`)  
**Baseline Comparison:** [docs/upstream-tracker/UPDATES.md](upstream-tracker/UPDATES.md) (last synced `2026-12-14T16:16:45Z`)

---

## 1. Executive Summary & Forum Volume

Google Antigravity dominates `discuss.ai.google.dev` activity, accounting for more weekly topics than Gemini API and Google AI Studio combined:

| Forum Category | Weekly Topics | Monthly Topics |
|---|---:|---:|
| **Google Antigravity** (Cat 64) | **916** | **3,653** |
| **Gemini API** (Cat 4) | 235 | 1,094 |
| **Google AI Studio** (Cat 8) | 215 | 1,090 |
| **Community** (Cat 6) | 8 | — |
| **HAI-DEF** | 5 | — |
| **Gemma / Stitch / TensorFlow / Site Feedback** | 2–3 each | — |

In **Dec 14–15, 2026** alone, **124+ Antigravity-related topics** were created (19 on Dec 15 up to `05:47Z`, 105 on Dec 14), including **34 topics with IDs `> 214000`**.

### Top 5 Takeaways
1. **Critical `v2.41.0` Regression:** `v2.40.1` (Dec 14) shipped a hotfix for `task-*.log` SSD write amplification, but **`v2.41.0` (Dec 15, macOS arm64) reverted the fix** (`(*taskLogWriter).flush` missing from `language_server`), while a main-process browser audio crash remains unpatched (`#214156`, `#213749`).
2. **Deep Client-Side Root Causes Uncovered by Users:**
   - **macOS `fork()` livelock (`#213995`):** `language_server` (`go1.28`) calls `_fork` after `NEFlowDirector` initializes on VPN/Tailscale traffic, wedging child processes at 100% CPU, starving `securityd` for 31–46s, and triggering false Keychain sign-outs while truncating `language_server.log`.
   - **Windows `fsnotify` Error 995 crash loop (`#213239`):** `readDirChangesW.readEvents()` calls `LockOSThread()` without `UnlockOSThread()`, killing shared `AcceptEx` threads on watcher close and triggering `log.Fatalf` (`os.Exit(2)`).
   - **KV-Cache Wipe on Split Orchestrator/Executor (`#214056`, `#213936`):** `v2.40.0` forces split models on Carbon Medium and recommends cheaper Executors, dropping `cache_read_tokens` to `0` on Plan/Execute handoffs (`~4.44M` re-billed uncached tokens in 31 min).
3. **Quota Compression & Entitlement Desyncs:** Pro weekly-to-5h pool ratio is compressed to **~4x** (vs. 15x–20x in Gemini Web), an Ultra 20x account remains locked at **4.0000x (~1/3 pool)** across resets (`#210009`), and Student/Verizon/Family plans suffer widespread Starter-tier or `0%` lockouts.
4. **Appeal Portal vs. Client 403 Desync & `loadCodeAssist` Loops:** Many suspended accounts show `"Your Antigravity access is active"` on `/appeal` while Desktop/Web still return 403 ToS disabled; meanwhile, `loadCodeAssist` returns empty `projectID`/`location`/`userTier` (`failure_kind=ineligible` / `license_required`) even after verification.
5. **Active Builder Ecosystem:** Despite friction, builders shipped major open-source Antigravity tooling this week (`agy-nexus-mcp v5.3.0`, `yeet`, `antigravity-bridge v0.3`, `diffduel`, `solony`, `compaction-checkpoint`, `agy-hud`, `agy-forge`, `ajia`, and an SSE stall plugin).

---

## 2. Official Releases Since `UPDATES.md` (`2026-12-14T16:16:45Z`)

- **Antigravity Hub [v2.41.0](https://antigravity.google/docs/changelog/?tab=hub#rel-hub-2.41.0) (2026-12-15):** Manual plan and quota refresh across settings/menus, built-in browser launcher in Overview panel, 4 new Marketplace partner plugins, enterprise browser URL allowlist enforcement, Add to Chat quoting in inline widgets, 13 improvements, 24 fixes. *(Note: Reportedly reverted `v2.40.1` SSD write-amplification fix on macOS arm64 — see `#214156`.)*
- **Antigravity Hub [v2.40.1](https://antigravity.google/docs/changelog/?tab=hub#rel-hub-2.40.1) (2026-12-14):** 2 fixes targeting excessive background disk writes / disk I/O during active sessions and long-running background commands.
- **Antigravity CLI [v1.5.31](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.31) (2026-12-15T01:51:04Z):**
  - Added `/usage` to `agy acp` (live session context usage, cumulative token counts across resumed/forked history, refreshed quota without a model call).
  - `/model`, `--model`, and `agy acp` now honor each model family's server-configured default reasoning effort (instead of always falling back to `medium`).
  - `/projects` lists active session's project (`current`) below `+ New project...`.
  - `/swarm` model switching targets `all` or a numbered worker group prefix and revives stopped workers directly onto the new model without an extra wakeup turn.
  - Multimodal attachment fallbacks (replacing unsupported BMP/TIFF/HEIC on Claude models with text placeholders; stripping Vertex-rejected metadata).
  - Bounded-chunk descendant permission grant caching; skipped no-op SQLite step saves and unchanged index updates to reduce disk write amplification.

---

## 3. Deep Dive: Bugs, Crashes & Technical Root Causes

### 3.1 `v2.41.0` SSD Write-Amplification Revert & Browser Audio Crash
- **Threads:** [`213749`](https://discuss.ai.google.dev/t/bug-severe-ssd-write-amplification-background-task-logs-task-log-truncated-via-o-trunc-and-rewritten-in-full-every-second-agy-1-5-30-language-server-2-40-0/213749) (2 posts, 194 views), [`214156`](https://discuss.ai.google.dev/t/critical-regression-in-v2-41-0-v2-40-1-ssd-write-amplification-hotfix-was-reverted-hours-later-main-process-audio-crash-still-unfixed/214156) (1 post, 29 views), [`213525`](https://discuss.ai.google.dev/t/antigravity-ssd-tearout-issue/213525) (1 post, 82 views)
- **Root Cause (`#213749`, `@A_Feng`):** `language_server` `2.40.0` / `agy 1.5.30` writes `.system_generated/tasks/task-*.log` by truncating in place (`O_TRUNC`, `st_size == 0`, same inode) and rewriting the entire accumulated log from byte 0 every second.
  - 10s controlled test (`10 MiB` log, `+3 B/s` = `+30 B` total): `10` `O_TRUNC` events, `156.52 MB` (`14.93 MiB/s`) `write_bytes`, `157.50 MB` physical NVMe writes (~5.19M× write amplification).
  - `6h 54m` normal uptime: `26.21 GiB` `write_bytes`, `183.79 GiB` `cancelled_write_bytes`.
- **Revert (`#214156`, `@openai_chatgpt`):** `v2.40.1` reduced writes to `+4.0 KB` per `+8 B` tick, but `v2.41.0` (macOS arm64, signed `2026-12-15 05:45`) reverted back to `+1,028.0 KB` per tick; `(*taskLogWriter).flush`, `trimPendingErrorBuffer`, and `dbtrajectory.buildStepOnConflict` are absent from `v2.41.0`'s `language_server`.
- **Main-Process Audio Crash (`#214156`):** Across `v2.40.0` → `v2.41.0`, closing a built-in browser tab playing audio throws an uncaught main-process `TypeError: Cannot read properties of undefined (reading 'isDestroyed')` at `WcvBrowserRegistry.isTabEffectivelyAudible (app.asar/dist/wcvBrowserRegistry.js:1408:28)`.
- **Comments:** `@AmazingLychee` (`#213749`) noted mitigating GitHub `#1641` dropped their `@GeminiApp` quota from 100% to 40%.

### 3.2 macOS `2.40.0`–`2.40.1` `fork()` Livelock, Keychain Timeouts & Log Truncation
- **Thread:** [`213995`](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-macos-spurious-mid-session-reauthentication-prompt-clears-on-cmd-q-restart-and-language-server-log-is-truncated-on-restart/213995) (6 posts, 38 views, `@louspringer-e`)
- **Affected:** Antigravity `2.40.0` & `2.40.1` (`2.40.1-4785096906113024`), macOS `26.7.2` (Apple Silicon).
- **Root Cause (traced across Posts #1–#6):**
  1. `app.asar` opens `~/Library/Logs/Antigravity/language_server.log` with `{ flags: 'w' }` (no rotation, erasing pre-restart logs) and only `SIGKILL`s the parent `language_server` PID on quit.
  2. `language_server` (`go1.28-20261207-RC00`) links `CoreFoundation`/`Foundation`/`Security`/`Network.framework` and uses `_fork` (`os/exec`) instead of `posix_spawn`. Once `networkserviceproxy` (`NEFlow` `flow-divert`, triggered by plain HTTP `:80` OCSP traffic over `utun` VPN/Tailscale) initializes `NEFlowDirector`, every `fork()` livelocks at ~100% CPU in `fork -> _pthread_atfork_child_handlers -> nw_settings_child_has_forked() -> nw_path_release_globals -> NEFlowDirectorDestroy -> os_log_type_enabled -> _os_log_preferences_refresh`.
  3. Wedged orphaned children pile up (138–229 `PPID=1` processes), blacking out `securityd` for `31.30s–46.24s` and tripping the 5s Keychain timeout → `has_token=false` → cancels all active runs and prompts `[AuthBootstrap] Loading Hub window URL`.
- **Workarounds:** `Cmd+Q` and relaunch instead of re-authenticating; run a `1.0s` `KeepAlive` reaper script to `SIGKILL` non-Electron-parented `language_server` children `>1s` old.

### 3.3 Windows `language_server.exe` Exit Code 2 Crash Loop (`fsnotify` + Error 995)
- **Thread:** [`213239`](https://discuss.ai.google.dev/t/windows-bug-language-server-exe-exit-code-2-crash-loop-fsnotify-missing-unlockosthread-kills-acceptex-os-thread-error-995-server-common-go-58-98-log-fatalf/213239) (1 post)
- **Affected:** Windows 11 x64 (`10.0.22631`), `v2.35.x`–`v2.40.0` (`CL 1042482837`).
- **Root Cause:**
  1. `fsnotify.(*readDirChangesW).readEvents` calls `runtime.LockOSThread()` and never calls `runtime.UnlockOSThread()` (2 `UnlockOSThread` callers vs. 5 `LockOSThread` callers in binary). Under `GOMAXPROCS=4`, `readEvents()` pins a shared OS worker thread `M` owning a pending overlapped `AcceptEx` IRP; when the watcher closes, Go exits `M` (`ExitThread`) and Windows `IoCancelThreadIo` aborts `AcceptEx` with Win32 Error 995 (`ERROR_OPERATION_ABORTED`).
  2. `server_common.go:58` (`startHTTPSServer.func2`) and `:98` (`setUpHTTPServersCommon.func2`) only ignore `http.ErrServerClosed` and call `log.Fatalf` (`os.Exit(2)`) on Error 995.
  3. Lack of a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) leaks 3 child processes (`~415+ MB`) per crash.

### 3.4 Orchestrator/Executor Model Split Wiping KV Cache & Late Compaction (`2.40.0`)
- **Threads:** [`214056`](https://discuss.ai.google.dev/t/design-bug-antigravity-2-40-0-using-different-models-for-orchestrator-and-executor-pick-a-faster-cheaper-model-is-counterproductive-wipes-kv-cache-costs-more-credits-degrades-quality-and-is-forced-on-carbon-medium/214056) (1 post), [`213936`](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-prompt-cache-discarded-on-plan-execute-handoff-and-same-model-turns-plus-late-compaction-4-44m-re-billed-uncached-tokens-in-31-min/213936) (2 posts)
- **Root Cause (`@louspringer-e`):**
  - Same-model Plan→Execute (`Neon Medium -> Neon Medium`) preserves KV cache (`366,903 -> 369,607` `cache_read_tokens`, `4,599` uncached delta). Split-model (`Neon -> Hydrogen`, `Carbon -> Hydrogen`, `Carbon -> Neon`) drops `cache_read_tokens` to `0`, cold-prefilling `105,425–462,478` uncached tokens per transition. If execution exceeds ~5 min, returning to Planner triggers a second cold prefill (`264,520–500,384` uncached).
  - `codeassistclient.parseOrchestratorRoles` → `firstEligibleRoleModel` → `resolveOrchestratorBaseModels` omits `Gemini 4 Carbon (Medium)` (`MODEL_PLACEHOLDER_M437`) from `orchestratorExecutorModel`, making homogeneous `Carbon + Carbon` impossible in UI.
  - Combined with late compaction (~493K–504K / 512K) and `<SYSTEM_MESSAGE>` wakeups in >200K threads, a 31-minute session (556 calls) re-billed **~4.44M** uncached tokens (`~64%` of 6.99M uncached input).

### 3.5 Intermittent Same-Model `cache_read_tokens = 0` Drops (`v2.38–v2.40`)
- **Thread:** [`211353`](https://discuss.ai.google.dev/t/desktop-v2-38-0-v2-39-0-windows-frequent-intermittent-prompt-cache-drops-cache-read-tokens-0-within-8s-60s-on-long-context-150k-485k-rapidly-draining-quota/211353) (3 posts)
- **Findings:** OP recorded 66 sudden drops (`19.07M` re-billed uncached tokens; 86.4% recovered to `>=80%` on the very next turn within `8s–60s`), pointing to KV-cache replica stickiness drift on `daily-cloudcode-pa.googleapis.com`.
- **Comments:** `@dllhell` audited 6,975 warm turns (180 transcripts): `0.50%` overall spontaneous drop rate, highest on `gemini-4-hydrogen-high` (`2.53%` vs. `0.60%` `neon-high`, `0.10%` `hydrogen-xhigh`), plus 6/8 drops within 20s of `language_server` restarts. `@Evan_The_Duck` reported 170 mid-session drops across 63 sessions (`language_server.log` 0 bytes).

### 3.6 Other Technical Bugs & Regressions (Dec 8–15)
- **Turbo Mode `update_focus` prompts** ([`212725`](https://discuss.ai.google.dev/t/turbo-mode-is-enabled-but-the-agent-still-prompts-for-permission-to-run-update-focus/212725), 7 posts; [`213049`](https://discuss.ai.google.dev/t/most-tool-calls-including-update-focus-still-prompt-for-manual-approval-in-turbo-mode/213049), 6 posts): Root cause traced in comments to third-party wildcard `PreToolUse` hooks (`orca-status` in `~/.gemini/config/hooks.json` or Microsoft Intelligent Terminal `wt-agent-hooks`) returning `{"decision": "ask"}` on internal UI tools.
- **Multimodal Inline Blob Re-Upload** ([`212853`](https://discuss.ai.google.dev/t/bandwidth-bug-multimodal-sessions-re-upload-inline-video-image-blobs-on-every-turn-48-gib-week-600-1-up-down-ratio/212853), [`214057`](https://discuss.ai.google.dev/t/antigravity-re-sends-every-image-and-video-on-every-turn-47-to-59-s-on-working-with-10-mb-of-media-in-the-history/214057)): Desktop `2.40.0` and `agy 1.5.30` / `agy acp` re-upload all historical media as inline Base64 every turn (`~48 GiB/week`, `600:1` up/down ratio; `47–59s` stalls on `9.86 MB` media).
- **Local MITM Proxy (`proxy_cert_*.pem`) in Turbo Mode** ([`211247`](https://discuss.ai.google.dev/t/bug-regression-v2-38-0-v2-39-0-injected-local-proxy-proxy-cert-pem-still-returns-403-on-websocket-upgrades-even-with-sandbox-disabled-request-review-turbo-breaks-google-colab-cli/211247), [`211389`](https://discuss.ai.google.dev/t/bug-windows-v2-39-0-injected-local-mitm-proxy-proxy-cert-pem-cn-antigravity-ca-breaks-gh-exe-go-and-windows-curl-exe-schannel-with-x509-certificate-signed-by-unknown-authority/211389), [`212405`](https://discuss.ai.google.dev/t/bug-feature-request-built-in-https-proxy-breaks-go-clis-e-g-gh-on-macos-even-in-turbo-mode/212405), [`210814`](https://discuss.ai.google.dev/t/windows-terminal-sandbox-proxy-http-proxy-https-proxy-is-still-injected-in-turbo-mode-and-blocks-localhost-docker-dev-ports/210814)): Injects `http_proxy`/`https_proxy` + `CN=antigravity CA` even in Turbo mode, breaking `gh`, Windows `curl.exe`, Docker localhost ports, and WebSocket upgrades.
- **macOS `2.40.0` Archived Ghost Conversations** ([`214007`](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-macos-archived-conversations-persist-as-stale-un-archivable-ghost-entries-in-the-project-sidebar/214007), 6 posts): `@louspringer-e` and `@dllhell` ruled out `app_storage.json`, missing trajectories, `not_fully_idle != 0`, and Chromium `localStorage`/`IndexedDB` across 1,290 SQLite rows; investigating `agyhub_summaries_proto.pb` and lockfiles.
- **Scheduled Automations `agentapi new-conversation` `unexpected EOF`** ([`214008`](https://discuss.ai.google.dev/t/bug-report-scheduled-automations-agentapi-new-conversation-fails-with-failed-to-fetch-available-models-rpc-error-code-internal-desc-unexpected-eof/214008)): Direct `ConversationService/CreateConversation` HTTP RPC works; bug is isolated to `agentapi new-conversation` in `language_server.exe`.
- **IDE Extension `.agents/skills` `Not in Project` & Docs Gap** ([`213213`](https://discuss.ai.google.dev/t/bug-docs-ide-extension-fails-to-recognize-project-agents-skills-until-first-chat-with-active-document-plus-undocumented-disable-model-invocation/213213), 3 posts): Workspace skills invisible until first chat with an Active Document; `@Ritesh_Dhawade` requested redacted logs, while `@kousuke_kitaichi` noted docs cover `disable-slash-command: true` rather than `disable-model-invocation: true`.
- **Other Verified Bugs:**
  - Windows `v2.40.0` Hub UI spinning / 15s `127.0.0.1` gRPC-Web timeout (`v2.39.0` works) ([`213686`](https://discuss.ai.google.dev/t/v2-40-0-windows-hub-ui-stuck-spinning-on-model-quota-conversation-view-grpc-web-requests-to-http-127-0-0-1-time-out-at-15s-v2-39-0-works/213686)).
  - Windows `!` in user profile path triggers `"Shell Injection Detected"` ([`213986`](https://discuss.ai.google.dev/t/windows-run-command-fails-with-shell-injection-detected-when-windows-user-profile-path-contains/213986)).
  - macOS `2.39.0` Squirrel/ShipIt hourly pending-update loop writing `~1.01 GB/hr` (`46.48 GB` total) ([`213959`](https://discuss.ai.google.dev/t/macos-antigravity-repeatedly-requests-the-same-pending-update-with-1-gb-of-writes-every-hour-until-restart/213959)).
  - Built-in browser `v2.40.0` drops Discord Web sessions across tabs ([`214015`](https://discuss.ai.google.dev/t/built-in-browser-v2-40-0-discord-web-session-drops-immediately-in-new-reopened-tabs-please-log-in-again-despite-cookies-multiaccountstore-persisting/214015)).
  - Remote WSL Artifact Review `Uint8Array` serialization error ([`212837`](https://discuss.ai.google.dev/t/bug-report-artifact-review-image-annotation-fails-with-uint8array-serialization-error-in-vs-code-remote-wsl/212837)).
  - Unsigned Windows IDE `2.10.0` (41 `NotSigned` binaries blocked by Smart App Control) ([`210803`](https://discuss.ai.google.dev/t/antigravity-ide-2-10-0-main-executable-is-unsigned-and-blocked-by-smart-app-control/210803)).
  - `generate_image` HTTP 500 ([`214192`](https://discuss.ai.google.dev/t/antigravity-image-gennerate-hppt-500/214192)) and 1K resolution cap vs. 2K on Gemini Web ([`211581`](https://discuss.ai.google.dev/t/why-is-antigravitys-built-in-image-generator-capped-at-1k-when-gemini-web-app-gives-native-2k/211581)).
  - CLI `1.5.24`/`1.5.25` `<mcp_servers>` listing 0 tools ([`209875`](https://discuss.ai.google.dev/t/bug-cli-only-all-mcp-servers-connect-cache-schemas-but-mcp-servers-lists-0-tools-and-call-mcp-tool-is-omitted-from-declared-tools/209875) — `@Ritesh_Dhawade` advised `agy update` to `1.5.27+`).

---

## 4. Deep Dive: Quota Drain, Pool Compression & Entitlement Desyncs

- **Compressed Weekly-to-5h Pool Ratio & Post-Reset Drain Spike:**
  - `Henry_Shadow` ([`206677`](https://discuss.ai.google.dev/t/quota-issue-weekly-limit-exhausted-too-fast-on-google-ai-pro-5-hour-reset-unusable/206677) #69, [`210771`](https://discuss.ai.google.dev/t/formal-complaint-severe-and-abrupt-quota-reduction-in-google-antigravity-for-gemini-pro-subscribers/210771) #11): Antigravity Pro weekly cap is **~4x** (sometimes 2x) the 5h window vs. 15x–20x in Gemini Web. Once weekly hits 0%, 5h refills are blocked.
  - `deuxmille` (`210748` #7, Dec 14): `gen_metadata` logged **274 inference calls** (`93.16%` cache hit: `6.07M` uncached, `82.69M` cached, `0.42M` output) draining **75%→0% weekly** and **100%→0% 5h**.
  - `rpoddar` (`210748` #8, Dec 15, `230–290k` context, ~97% cached): Steady burn jumped **4–5x** after a Dec 13 re-anchor (`0.97–1.73%` → `5.07%` weekly per 100 reqs).
  - Single Claude Opus 5.5 prompts draining **100% 5h + 50% weekly** (or 42% weekly / 84% 5h on `"hey" + 1 image` on a fresh install): [`211183`](https://discuss.ai.google.dev/t/claude-opus-5-5-medium-failed-and-drained-50-weekly-100-5h/211183), [`211614`](https://discuss.ai.google.dev/t/first-prompt-of-weekly-cycle-on-claude-opus-5-5-consumed-100-5h-50-weekly/211614), [`213558`](https://discuss.ai.google.dev/t/bug-report-quota-reset-request-google-ai-pro-claude-opus-5-5-high-drained-100-of-5h-quota-and-50-of-weekly-quota-in-3-seconds/213558), [`213258`](https://discuss.ai.google.dev/t/bug-google-ai-pro-single-prompt-hey-1-image-drained-42-of-weekly-84-of-5h-claude-quota-in-10-seconds/213258).
- **Ultra 20x Locked at 4.0000x (~1/3 Pool) Across Resets ([`210009`](https://discuss.ai.google.dev/t/paid-us-ultra-20x-199-99-mo-stuck-on-1-3-weekly-pool-forum-points-to-google-one-google-one-says-cannot-sync-case-6-7893000041894/210009)):** Upgraded US Ultra 20x account hit 0% after 9.28M output tokens (vs. ~21.6M for peers) and remained locked at `4.0000x` weekly-to-5h after the Dec 13 reset (`-4.9198%` 5h vs `-1.2300%` weekly).
- **Student, Carrier, Family & Zero-Quota Desyncs:**
  - Paid Student Pro stuck on free-trial quota or `"not eligible"` ([`213010`](https://discuss.ai.google.dev/t/paid-student-google-ai-pro-plan-stuck-on-free-trial-antigravity-quota-conflicting-responses-between-forum-and-google-one-support/213010), [`212393`](https://discuss.ai.google.dev/t/google-ai-pro-paid-student-plan-75-off-same-antigravity-limits-as-regular-ai-pro-conflicting-support-answers/212393), [`214151`](https://discuss.ai.google.dev/t/has-anyone-switched-from-the-regular-20-google-ai-pro-plan-to-the-paid-student-plan-are-antigravity-quotas-actually-the-same/214151), [`214145`](https://discuss.ai.google.dev/t/bug-your-current-account-is-not-eligible-for-antigravity-on-us-personal-gmail-with-active-12-month-google-ai-pro-student-plan-already-verified/214145), [`200361`](https://discuss.ai.google.dev/t/redeeming-student-offer-downgraded-paid-pro/200361)).
  - Verizon carrier-billed Pro missing direct Play billing tokens ([`206702`](https://discuss.ai.google.dev/t/verizon-google-ai-pro-antigravity-limits/206702)).
  - Active Pro/Ultra stuck at 0% weekly or Starter Quota ([`214089`](https://discuss.ai.google.dev/t/google-ai-pro-subscription-active-but-antigravity-weekly-usage-limits-are-stuck-at-0/214089), [`214033`](https://discuss.ai.google.dev/t/bug-quota-reset-request-google-ai-pro-both-gemini-and-claude-limits-at-0-after-refresh-with-zero-usage/214033), [`214060`](https://discuss.ai.google.dev/t/entitlement-desync-paid-google-ai-ultra-stuck-on-starter-quota-in-antigravity-cli/214060), [`214139`](https://discuss.ai.google.dev/t/family-member-on-paid-google-ai-pro-stuck-on-gemini-4-hydrogen-starter-quota/214139)).
  - Google One Family Group quota sharing causing apparent "idle drain" ([`211332`](https://discuss.ai.google.dev/t/unannounced-unacceptable-change-anti-gravity-quotas-now-shared-across-google-one-family-group/211332), [`201463`](https://discuss.ai.google.dev/t/idle-quota-drain/201463), [`214119`](https://discuss.ai.google.dev/t/ai-quota-antigravity-usage-shared-across-google-family-after-switching-from-jio-18-month-offer-to-a-ai-pro-plan/214119)).
  - Google Fi postpaid Ultra quota farming abuse vector ([`214124`](https://discuss.ai.google.dev/t/google-fi-postpaid-billing-lag-allows-bulk-google-one-ai-ultra-provisioning-for-antigravity-quota-farming-at-the-expense-of-paying-subscribers/214124)).
  - Usage popover UI copy still says `"Claude and GPT models"` when no GPT models are available ([`214187`](https://discuss.ai.google.dev/t/ui-copy-mismatch-usage-popover-shows-claude-and-gpt-models-when-no-gpt-models-are-available/214187)).

---

## 5. Deep Dive: Auth, ToS Suspensions, Appeal Portal Desyncs & Geo-IP

- **Appeal Mega-Thread (`#278`–`#292` in [`199195`](https://discuss.ai.google.dev/t/appeal-google-antigravity-service-disabled/199195), Dec 11–15):** First-login official-client suspensions, 7–21 day appeal queues with no email confirmation, and re-suspensions right after QR verification.
- **Appeal Portal `"active"` vs. Client 403 Desync ([`212893`](https://discuss.ai.google.dev/t/appeal-portal-says-active-but-app-returns-403-tos-disabled/212893), [`212838`](https://discuss.ai.google.dev/t/ai-ultra-family-member-403-tos-disabled-portal-active/212838), [`212760`](https://discuss.ai.google.dev/t/403-tos-disabled-while-appeal-portal-active/212760), [`212710`](https://discuss.ai.google.dev/t/appealed-dec-8-portal-active-still-blocked/212710), [`212564`](https://discuss.ai.google.dev/t/ultra-family-403-desync/212564), [`212541`](https://discuss.ai.google.dev/t/403-tos-portal-desync/212541), [`213397`](https://discuss.ai.google.dev/t/bug-antigravity-disabled-for-tos-violation-on-app-but-appeal-page-says-access-is-active-google-ultra/213397), [`213426`](https://discuss.ai.google.dev/t/account-status-desync-desktop-client-shows-service-disabled-for-tos-violation-but-appeal-page-says-your-antigravity-access-is-active/213426)):**
  - `@Jagadeesh_Vadapalli` (Dec 15): Do not submit a duplicate appeal when the portal shows active. Test single-account Incognito, revoke permissions at `myaccount.google.com/permissions` for 10–15 min, and submit in-app feedback (`Settings > Give Feedback` / `/feedback`) immediately after reproducing.
- **`loadCodeAssist` `ineligible` / `license_required` Loops ([`214168`](https://discuss.ai.google.dev/t/plans-0-listed-license-required-on-two-personal-google-accounts-us-tos-age-verified-no-payment/214168), [`211570`](https://discuss.ai.google.dev/t/antigravity-desktop-cli-get-auth-status-returns-ineligible-server-replies-403-verify-your-account-to-continue-hk-account-age-verified-ai-pro-includes-antigravity/211570), [`212503`](https://discuss.ai.google.dev/t/loadcodeassist-ineligible-personal-while-business-payg-works/212503), [`212533`](https://discuss.ai.google.dev/t/loadcodeassist-ineligible-web-works-desktop-fails/212533), [`212695`](https://discuss.ai.google.dev/t/macos-2-39-0-further-action-required-loop/212695), [`213820`](https://discuss.ai.google.dev/t/reinstated-account-stuck-in-verify-loop/213820)):**
  - OAuth succeeds, then `loadCodeAssist` returns empty `projectID`/`location`/`userTier` (`failure_kind=ineligible` or `license_required`, `by CCPA: true`). In `212503`, `Use Business Account -> Pay As You Go` works on the exact same account/machine where Personal fails. Workaround ([`213882`](https://discuss.ai.google.dev/t/solved-further-action-is-required-verification-loop-in-antigravity-windows-paid-account/213882)): sign into the website in the browser first, then click `Verify` in Desktop.
- **Geo-IP & Region Blocks:** Sydney AU VPS `77.90.35.0/24` misclassified as `CN` (`LOCATION_NOT_ELIGIBLE`, [`214174`](https://discuss.ai.google.dev/t/sydney-vps-range-77-90-35-0-24-detected-as-cn-location-not-eligible-in-antigravity-cli/214174)); HK Ultra users blocked in Pi/Amp/OpenClaw pilot ([`211734`](https://discuss.ai.google.dev/t/hk-ultra-subscribers-stuck-in-plan-required-on-3rd-party-pilot/211734)).

---

## 6. Official Forum Support Rulings & Confirmed Boundaries

Active Forum Support responders (`@Rebbanpalli_Naveen`, `@Jagadeesh_Vadapalli`, `@Ritesh_Dhawade`) established the following boundaries during Dec 8–15:
- **Automation & Section 6(b) ([`210790`](https://discuss.ai.google.dev/t/section-6-b-clarification-technical-boundary-between-permitted-headless-agy-cli-hooks-mcp-and-prohibited-raw-model-proxy/210790), [`213104`](https://discuss.ai.google.dev/t/ultra-suspended-after-t3-code-via-agy-acp/213104)):** Unmodified `agy`, `agy -p`, `agy acp`, `PreToolUse` hooks, and local MCPs (`~/.gemini/config/mcp_config.json`) are **permitted**; OAuth extraction, runtime modification, or raw model proxying is **prohibited**.
- **Co-Devs & Resellers:** Two co-developers on separate paid Ultra accounts over shared Wi-Fi/repo is not prohibited ([`213224`](https://discuss.ai.google.dev/t/tos-clarification-two-co-developers-on-separate-paid-ultra-plans-sharing-a-repo-home-wi-fi-and-local-task-dispatch/213224)); unofficial resellers (e.g., GamsGo) are unsupported and risk suspension ([`213266`](https://discuss.ai.google.dev/t/antigravity-has-stopped/213266)).
- **Support Limitations:** Forum support cannot inspect private account records, view enforcement triggers, expedite appeals, reset quotas, or resync entitlements. Posting Error IDs on the forum does not queue a review.
- **Confirmed Platform Limits:**
  - No mid-tier $40–$60 plan ([`213711`](https://discuss.ai.google.dev/t/feature-request-add-a-mid-tier-google-ai-plan-40-60-mo-between-pro-and-ultra-5x/213711)).
  - Active account-level GCP restrictions block personal Antigravity ([`213440`](https://discuss.ai.google.dev/t/feedback-automated-gcp-suspensions-blocked-my-antigravity-access-and-leaving-gcp-billing-even-breaks-gemini-api-credits/213440)).
  - Linux `x86_64` binaries strictly require `x86-64-v3` + `pclmul` ([`211166`](https://discuss.ai.google.dev/t/linux-amd64-sigill-crash-on-generic-qemu-virtual-cpu-due-to-hard-x86-64-v3-pclmul-requirement-with-no-baseline-fallback/211166)).
  - `/btw` is unsupported in `--remote-agent` / remote cloud sessions ([`213447`](https://discuss.ai.google.dev/t/btw-and-compact-dont-work-in-chat-for-github-projects-work-fine-locally/213447)).
  - No official `ConversationService/SendMessage` RPC or Discord/Telegram channel plugins yet ([`212341`](https://discuss.ai.google.dev/t/feature-request-official-conversationservice-sendmessage-rpc-native-discord-telegram-channels-for-persistent-sessions/212341)); use Desktop Remote Control or `agy remote-control start`.
  - No per-workspace global plugin toggles yet ([`212335`](https://discuss.ai.google.dev/t/feature-request-per-workspace-or-on-demand-plugin-loading-to-stop-burning-tokens-on-unused-global-plugins/212335)); use `.agents/plugins/` for workspace-local plugins.

---

## 7. Community Tools, Plugins & Workarounds (Dec 8–15)

| Tool / Plugin | Thread | Summary |
|---|---|---|
| **`agy-nexus-mcp` v5.3.0** | [`212198`](https://discuss.ai.google.dev/t/release-agy-nexus-mcp-v5-3-0-passkeys-scoped-chat-leases-unsmoothed-3-pool-quota-pacers-zero-quota-api-offload-cross-chat-relay-room-visual-issue-reporter/212198) | Passkey-gated dual-doorway MCP server with 60s 3-pool quota pacers, Cross-Chat Relay Room, visual redaction reporter, and Gemini API diff/screenshot offload |
| **SSE Stall Workaround Plugin** | [`211478`](https://discuss.ai.google.dev/t/workaround-for-endless-working-hangs-silent-sse-stalls-on-large-file-edits-official-plugin/211478) | Splits `write_file`/`edit_file` calls into ~100–120 line chunks to avoid 30–120s 0-byte server buffering that drops NAT/VPN SSE connections |
| **Yeet** | [`213449`](https://discuss.ai.google.dev/t/showcase-yeet-trigger-local-antigravity-projects-from-ios-share-sheet-system-translate-open-source-bridge-zero-vendor-relay/213449) | SwiftUI iOS/iPadOS client + MIT `yeet-bridge` plugin to trigger local Antigravity projects from iOS Share Sheet |
| **Antigravity Bridge v0.3** | [`212965`](https://discuss.ai.google.dev/t/show-tell-antigravity-bridge-v0-3-hybrid-c-net-8-python-mcp-for-20x-faster-windows-computer-use-silent-mode/212965) | C# (.NET 8) + Python MCP server for Windows Computer-Use (batched actions + silent mode) |
| **Diffduel** | [`212756`](https://discuss.ai.google.dev/t/diffduel-race-gemini-cli-claude-codex-and-opencode-in-git-worktrees/212756) | Zero-dependency CLI racing `gemini`, `claude`, `codex`, `opencode` in parallel git worktrees |
| **Solony** | [`212630`](https://discuss.ai.google.dev/t/solony-a-program-workspace-management-sidecar-for-running-parallel-projects/212630) | Parallel Git worktree orchestration sidecar with GitHub/Linear issues |
| **Compaction Checkpoint v0.5.1** | [`212158`](https://discuss.ai.google.dev/t/showcase-compaction-checkpoint-v0-5-1-deterministic-iips-checkpoints-interactive-mind-map-mcp-app-for-antigravity/212158) | Deterministic IIPS checkpoints & interactive mind-map MCP App across compacted sessions |
| **`agy-hud`** | [`211744`](https://discuss.ai.google.dev/t/i-built-a-real-time-statusline-hud-for-agy-with-full-claude-hud-parity-and-native-node-js-permission-sandboxing/211744) | Real-time CLI `statusLine` HUD with `claude-hud` parity |
| **Video Annotator v0.7.3** | [`211538`](https://discuss.ai.google.dev/t/showcase-video-annotator-frame-accurate-video-review-box-arrow-markup-a-b-split-compare-in-the-antigravity-sidecar/211538) | Frame-accurate video review & A/B split compare sidecar |
| **Forge (`agy-forge`)** | [`211018`](https://discuss.ai.google.dev/t/built-forge-a-zero-token-mcp-app-for-antigravity-plugins-mcps-skills-rules-hooks-would-love-your-feedback/211018) | Zero-token MCP App side panel for managing plugins, MCPs, skills, rules, and hooks |
| **Ajia Harness v0.3.6** | [`210845`](https://discuss.ai.google.dev/t/i-built-an-antigravity-plugin-to-review-and-approve-codex-and-claude-code-changes/210845) | Control Tower sidecar to delegate & approve Codex/Claude Code worktree changes |

---

## 8. Chronological Index: Newest Threads (`> 214000`, Dec 14–15)

| ID | Timestamp (UTC) | Title & Link |
|---:|---|---|
| `214194` | `2026-12-15T05:47` | [Paid Google AI Pro Annual Subscriber] Antigravity Service Disabled - Appeal Pending Since Dec 02 |
| `214192` | `2026-12-15T05:42` | [Antigravity Image gennerate HPPT 500](https://discuss.ai.google.dev/t/antigravity-image-gennerate-hppt-500/214192) |
| `214191` | `2026-12-15T05:38` | [Introducing Midway — A Gemini-Powered Desktop Assistant](https://discuss.ai.google.dev/t/introducing-midway-a-gemini-powered-desktop-assistant-built-with-ai-driven-by-a-product-vision/214191) (Cat 6) |
| `214187` | `2026-12-15T05:23` | [UI Copy Mismatch: Usage popover shows "Claude and GPT models"](https://discuss.ai.google.dev/t/ui-copy-mismatch-usage-popover-shows-claude-and-gpt-models-when-no-gpt-models-are-available/214187) |
| `214184` | `2026-12-15T05:03` | [Material Downgrade of Paid Google AI Pro Plan](https://discuss.ai.google.dev/t/subject-formal-complaint-refund-compensation-request-material-downgrade-of-paid-google-ai-pro-plan/214184) |
| `214183` | `2026-12-15T04:54` | [Please Improve Antigravity IDE and Gemini Model Stability Before Releases](https://discuss.ai.google.dev/t/please-improve-antigravity-ide-and-gemini-model-stability-before-releases/214183) |
| `214182` | `2026-12-15T04:47` | [[Appeal Follow-up] Pro Subscriber Pending Since Dec 12](https://discuss.ai.google.dev/t/appeal-follow-up-google-ai-pro-subscriber-antigravity-appeal-pending-since-dec-12/214182) |
| `214174` | `2026-12-15T04:24` | [Sydney VPS range 77.90.35.0/24 detected as CN – LOCATION_NOT_ELIGIBLE](https://discuss.ai.google.dev/t/sydney-vps-range-77-90-35-0-24-detected-as-cn-location-not-eligible-in-antigravity-cli/214174) |
| `214168` | `2026-12-15T04:13` | [Plans: 0 listed / license_required on two personal US accounts](https://discuss.ai.google.dev/t/plans-0-listed-license-required-on-two-personal-google-accounts-us-tos-age-verified-no-payment/214168) |
| `214156` | `2026-12-15T03:41` | [[CRITICAL REGRESSION in v2.41.0] v2.40.1 SSD hotfix reverted + audio crash](https://discuss.ai.google.dev/t/critical-regression-in-v2-41-0-v2-40-1-ssd-write-amplification-hotfix-was-reverted-hours-later-main-process-audio-crash-still-unfixed/214156) |
| `214155` | `2026-12-15T03:35` | [Strategic Suggestion: Blank-Slate to Per-User Specialization](https://discuss.ai.google.dev/t/strategic-suggestion-from-general-ai-to-personally-trained-specialist-ai-blank-slate-to-per-user-specialization/214155) |
| `214151` | `2026-12-15T03:09` | [Paid student plan vs $20 Pro quotas](https://discuss.ai.google.dev/t/has-anyone-switched-from-the-regular-20-google-ai-pro-plan-to-the-paid-student-plan-are-antigravity-quotas-actually-the-same/214151) |
| `214145` | `2026-12-15T02:57` | ["Not eligible for Antigravity" on US 12-Month Student Pro](https://discuss.ai.google.dev/t/bug-your-current-account-is-not-eligible-for-antigravity-on-us-personal-gmail-with-active-12-month-google-ai-pro-student-plan-already-verified/214145) |
| `214144` | `2026-12-15T02:55` | [[Appeal] Pro user suspended 96+ hours](https://discuss.ai.google.dev/t/appeal-google-ai-pro-user-antigravity-ide-suspended-for-4-days-96-hours-with-no-update/214144) |
| `214139` | `2026-12-15T02:31` | [Family member on paid Pro stuck on Hydrogen Starter Quota](https://discuss.ai.google.dev/t/family-member-on-paid-google-ai-pro-stuck-on-gemini-4-hydrogen-starter-quota/214139) |
| `214124` | `2026-12-15T01:40` | [Google Fi postpaid billing lag Ultra quota farming](https://discuss.ai.google.dev/t/google-fi-postpaid-billing-lag-allows-bulk-google-one-ai-ultra-provisioning-for-antigravity-quota-farming-at-the-expense-of-paying-subscribers/214124) |
| `214119` | `2026-12-15T01:31` | [Quota shared across Google Family after switching from Jio](https://discuss.ai.google.dev/t/ai-quota-antigravity-usage-shared-across-google-family-after-switching-from-jio-18-month-offer-to-a-ai-pro-plan/214119) |
| `214089` | `2026-12-15T01:09` | [Pro active, Antigravity Weekly Limits stuck at 0%](https://discuss.ai.google.dev/t/google-ai-pro-subscription-active-but-antigravity-weekly-usage-limits-are-stuck-at-0/214089) |
| `214078` | `2026-12-15T00:33` | [Entitlement Resync Request — deleted by author] (Cat 4) |
| `214072` | `2026-12-14T23:54` | [[Google AI Ultra] False-positive ToS restriction](https://discuss.ai.google.dev/t/google-ai-ultra-false-positive-tos-restriction-on-antigravity-case-8-7712000041601/214072) |
| `214062` | `2026-12-14T22:44` | [Case Study: 220-Page Legal Publishing Pipeline](https://discuss.ai.google.dev/t/case-study-feature-feedback-using-antigravity-as-a-220-page-legal-publishing-pipeline/214062) |
| `214060` | `2026-12-14T22:31` | [Paid Google AI Ultra stuck on Starter Quota in CLI](https://discuss.ai.google.dev/t/entitlement-desync-paid-google-ai-ultra-stuck-on-starter-quota-in-antigravity-cli/214060) |
| `214057` | `2026-12-14T22:26` | [Re-sends every image/video on every turn (47–59s stalls)](https://discuss.ai.google.dev/t/antigravity-re-sends-every-image-and-video-on-every-turn-47-to-59-s-on-working-with-10-mb-of-media-in-the-history/214057) |
| `214056` | `2026-12-14T22:18` | [Orchestrator/Executor split wipes KV cache & forced on Carbon Medium](https://discuss.ai.google.dev/t/design-bug-antigravity-2-40-0-using-different-models-for-orchestrator-and-executor-pick-a-faster-cheaper-model-is-counterproductive-wipes-kv-cache-costs-more-credits-degrades-quality-and-is-forced-on-carbon-medium/214056) |
| `214045` | `2026-12-14T20:22` | [Stuck in "not eligible for Antigravity" loop after verification](https://discuss.ai.google.dev/t/account-eligibility-review-stuck-in-not-eligible-for-antigravity-loop-after-successful-verification/214045) |
| `214043` | `2026-12-14T20:20` | [[Showcase] GPU kernel verification & Lean 4 math](https://discuss.ai.google.dev/t/showcase-ran-out-of-tokens-elsewhere-threw-a-week-of-gpu-kernel-verification-lean-4-math-at-the-4-models-cruxia/214043) |
| `214042` | `2026-12-14T20:15` | [Toggle & Plan-Quota-First Fallback for Personal Gemini API Keys](https://discuss.ai.google.dev/t/toggle-plan-quota-first-fallback-for-personal-gemini-api-keys/214042) |
| `214033` | `2026-12-14T19:13` | [Pro: Both Gemini and Claude 5h limits at 0% with zero usage](https://discuss.ai.google.dev/t/bug-quota-reset-request-google-ai-pro-both-gemini-and-claude-limits-at-0-after-refresh-with-zero-usage/214033) |
| `214024` | `2026-12-14T18:55` | [Paid Pro blocked by VALIDATION_REQUIRED loop since Dec 9](https://discuss.ai.google.dev/t/paid-google-ai-pro-but-antigravity-is-blocked-by-a-validation-required-loop-since-dec-9/214024) |
| `214015` | `2026-12-14T18:26` | [Built-in Browser v2.40.0 drops Discord Web session across tabs](https://discuss.ai.google.dev/t/built-in-browser-v2-40-0-discord-web-session-drops-immediately-in-new-reopened-tabs-please-log-in-again-despite-cookies-multiaccountstore-persisting/214015) |
| `214010` | `2026-12-14T18:16` | [Status of appeal — more than a week suspended ("Oh My Pi")](https://discuss.ai.google.dev/t/status-of-apeal-more-than-a-week-suspended/214010) |
| `214009` | `2026-12-14T18:06` | [Pro stuck in eligibility/validation check after verification](https://discuss.ai.google.dev/t/google-ai-pro-account-stuck-in-antigravity-eligibility-validation-check-after-successful-verification/214009) |
| `214008` | `2026-12-14T18:06` | [Scheduled Automations / agentapi new-conversation `unexpected EOF`](https://discuss.ai.google.dev/t/bug-report-scheduled-automations-agentapi-new-conversation-fails-with-failed-to-fetch-available-models-rpc-error-code-internal-desc-unexpected-eof/214008) |
| `214007` | `2026-12-14T18:02` | [macOS 2.40.0 Archived conversations persist as ghost sidebar entries](https://discuss.ai.google.dev/t/bug-antigravity-2-40-0-macos-archived-conversations-persist-as-stale-un-archivable-ghost-entries-in-the-project-sidebar/214007) |

---

## 9. Actionable Implications for `agy-scope`

1. **Flag Plan/Execute Cache Wipes & Split Models:** Surface `cache_read_tokens = 0` drops on `exit_plan_mode`/`enter_plan_mode` or mid-thread model switches (`#214056`, `#213936`) so users see the exact uncached token cost.
2. **Surface `v2.40.0` / `v2.41.0` SSD Write-Amplification Risk:** `storage_and_bloat.py` / `doctor.py` can check `.system_generated/tasks/task-*.log` churn and warn users on affected Hub versions (`2.40.0`, `2.41.0` macOS).
3. **Hook Conflict Guard for Turbo Mode:** `doctor.py` can detect third-party `PreToolUse` wildcard hooks (`orca-status`, `wt-agent-hooks`) in `~/.gemini/config/` that cause Turbo Mode to prompt on `update_focus` (`#212725`, `#213049`).
4. **Multimodal Re-Upload & Media Bloat Warning:** Detect repeated large Base64 media payloads in long sessions (`#212853`, `#214057`) and recommend `/compact` or externalizing media.
