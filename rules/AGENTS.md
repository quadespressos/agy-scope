# AGY Scope Rules

- At >=70% of the model ceiling (or >=140K), split file writes/edits >150 lines or >16KB into smaller `write_file` + `edit_file` steps (avoids 90s `unexpected EOF` retries; larger ones are blocked).
- Run dev servers/watchers with `IsDaemon: true` so idle wakeups do not evict the prompt cache.
- When `<agy-scope>` reports urgent context or a cache-miss/runaway-loop streak, pause and run `/compact` or `prepare_clean_handoff`.
- Read files >200 lines in `StartLine`/`EndLine` slices of <=400 lines (find targets with `rg` first); pipe test/lint/log output through `| tail -n 80` or `-q`.
