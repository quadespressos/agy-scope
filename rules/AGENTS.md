# AGY Scope Rules

- When context reaches >=70% of the model ceiling (or >=140K), chunk large file edits (>150 lines / >16KB) into smaller `write_file` + `edit_file` steps to avoid 90s `unexpected EOF` retry loops.
- For dev servers, watchers, or background processes, set `IsDaemon: true` on `run_command` so 30-minute idle wakeups do not evict the prompt cache.
- When `<agy-scope>` reports urgent context (>=80% ceiling) or a cache-miss/runaway-loop streak, pause and run `/compact` or `prepare_clean_handoff`.
