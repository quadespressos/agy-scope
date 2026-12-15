"""Local scrubbed error ring-buffer and sanitized diagnostic bundle builder for AGY Scope."""

from __future__ import annotations

import json
import os
import platform
import re
import sys
import tempfile
import threading
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

_MAX_ERRORS = 50
_ERRORS_LOCK = threading.Lock()
_REPO_URL = "https://github.com/quadespressos/agy-scope"
_HOME_RE = re.compile(r"(/home/[^/\s\"']+|/Users/[^/\s\"']+|[A-Za-z]:\\Users\\[^\\\s\"']+)")


def _state_dir() -> Path:
    override = os.environ.get("AGY_SCOPE_TELEMETRY_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".agy-scope"


def _errors_file() -> Path:
    return _state_dir() / "recent_errors.json"


def scrub_paths(text: str) -> str:
    """Replace local home/user directory paths with <HOME>."""
    if not text:
        return ""
    home_str = str(Path.home())
    if home_str and len(home_str) > 1:
        text = text.replace(home_str, "<HOME>")
    return _HOME_RE.sub("<HOME>", text)


def record_error(source: str, exc: BaseException | str, context: str = "") -> None:
    """Append a scrubbed error entry to the local ring buffer. Never raises."""
    try:
        err_path = _errors_file()
        err_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            import subagent_ledger as _sl

            lock_ctx = _sl.file_lock(str(err_path) + ".lock")
            replace_fn = _sl.replace_with_retry
        except Exception:
            lock_ctx = nullcontext()
            replace_fn = os.replace

        err_type = type(exc).__name__ if isinstance(exc, BaseException) else "Error"
        msg = scrub_paths(str(exc))[:400]
        entry = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": str(source)[:64],
            "type": err_type[:64],
            "message": msg,
        }
        if context:
            entry["context"] = scrub_paths(str(context))[:160]

        with _ERRORS_LOCK, lock_ctx:
            existing: list[dict[str, Any]] = []
            if err_path.exists():
                try:
                    loaded = json.loads(err_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(loaded, list):
                        existing = [e for e in loaded if isinstance(e, dict)]
                except Exception:
                    existing = []

            existing.append(entry)
            trimmed = existing[-_MAX_ERRORS:]

            fd, tmp_name = tempfile.mkstemp(prefix="agy_err_", suffix=".tmp", dir=str(err_path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(trimmed, fh, indent=2)
                replace_fn(tmp_name, err_path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    except Exception:
        pass


def get_recent_errors(limit: int = 10) -> list[dict[str, Any]]:
    """Return the most recent scrubbed error entries (newest first)."""
    try:
        err_path = _errors_file()
        if not err_path.exists():
            return []
        loaded = json.loads(err_path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(loaded, list):
            return []
        items = [e for e in loaded if isinstance(e, dict)]
        return list(reversed(items[-max(1, limit):]))
    except Exception:
        return []


def _plugin_meta() -> tuple[str, str]:
    plugin_json = Path(__file__).resolve().parent.parent / "plugin.json"
    version = "unknown"
    repo = _REPO_URL
    try:
        data = json.loads(plugin_json.read_text(encoding="utf-8"))
        version = str(data.get("version") or "unknown")
        repo = str(data.get("repository") or _REPO_URL).rstrip("/")
    except Exception:
        pass
    return version, repo


# GitHub rejects/truncates very long new-issue URLs (~8 KB). Percent-encoding can triple the size of
# JSON/markdown, so the budget is enforced on the *encoded* query, not on the raw markdown length.
_MAX_ISSUE_QUERY_CHARS = 6000
_TRUNC_NOTE = "\n\n...(truncated; paste full diagnostics if needed)"


def _issue_url(repo: str, title: str, markdown: str, max_query: int = _MAX_ISSUE_QUERY_CHARS) -> str:
    def _query(body: str) -> str:
        return urlencode({"title": title, "body": body})

    if len(_query(markdown)) <= max_query:
        return f"{repo}/issues/new?" + _query(markdown)
    lo, hi = 0, len(markdown)
    while lo < hi:  # longest prefix whose encoded query (plus the note) fits
        mid = (lo + hi + 1) // 2
        if len(_query(markdown[:mid] + _TRUNC_NOTE)) <= max_query:
            lo = mid
        else:
            hi = mid - 1
    return f"{repo}/issues/new?" + _query(markdown[:lo] + _TRUNC_NOTE)


def build_diagnostic_bundle(
    metrics: dict[str, Any] | None = None,
    *,
    user_note: str = "",
) -> dict[str, Any]:
    """Build a sanitized diagnostic markdown report and pre-filled GitHub Issue URL."""
    version, repo = _plugin_meta()
    recent_errors = get_recent_errors(limit=10)
    m = metrics or {}

    perf_snapshot = {
        "model": m.get("model") or "unknown",
        "context_tokens": m.get("total_context_tokens"),
        "compaction_ceiling": m.get("compaction_ceiling"),
        "cache_hit_pct": m.get("cache_hit_pct"),
        "session_cache_hit_pct": m.get("session_cache_hit_pct"),
        "quota_reach_multiplier": m.get("quota_reach_multiplier"),
        "turn_count": m.get("turn_count"),
        "avg_tps": m.get("avg_tps"),
        "avg_ttft_s": m.get("avg_ttft_s"),
        "degraded": bool(m.get("degraded")),
        "anomalies": m.get("anomalies") or [],
    }
    clean_alerts = [scrub_paths(str(a)) for a in (m.get("alerts") or [])[:5]]
    doctor_issues: list[dict[str, str]] = []
    try:
        import doctor as _doc

        doc_res = _doc.run_doctor()
        for chk in doc_res.get("checks") or []:
            if chk.get("status") in ("warn", "fail"):
                doctor_issues.append(
                    {
                        "name": str(chk.get("name") or ""),
                        "status": str(chk.get("status") or ""),
                        "detail": scrub_paths(str(chk.get("detail") or "")),
                    }
                )
    except Exception:
        pass

    lines: list[str] = []
    if user_note.strip():
        lines.append("## Feedback / What Happened")
        lines.append(scrub_paths(user_note.strip()))
        lines.append("")
    lines.append("## Environment")
    lines.append(f"- **AGY Scope Version**: `{version}`")
    lines.append(f"- **OS / Python**: `{platform.system()} {platform.release()}` / `Python {sys.version.split()[0]}`")
    lines.append("")
    lines.append("## Performance & Telemetry Snapshot (Sanitized)")
    lines.append("```json")
    lines.append(json.dumps({**perf_snapshot, "alerts": clean_alerts}, indent=2))
    lines.append("```")
    lines.append("")
    if doctor_issues:
        lines.append(f"## Health Check Issues ({len(doctor_issues)})")
        for iss in doctor_issues:
            lines.append(f"- **[{iss['status'].upper()}] `{iss['name']}`**: {iss['detail']}")
        lines.append("")
    lines.append(f"## Recent Plugin Errors ({len(recent_errors)})")
    if recent_errors:
        lines.append("```json")
        lines.append(json.dumps(recent_errors, indent=2))
        lines.append("```")
    else:
        lines.append("_No recent errors recorded._")

    markdown = "\n".join(lines)
    title_prefix = "[Bug]" if recent_errors or m.get("degraded") else "[Feedback]"
    # The title is part of the public issue URL too, so it must be scrubbed like the body.
    first_line = (
        scrub_paths(user_note.strip().splitlines()[0])[:60] if user_note.strip() else "AGY Scope diagnostics & feedback"
    )
    issue_title = f"{title_prefix} {first_line}"
    issue_url = _issue_url(repo, issue_title, markdown)

    return {
        "version": version,
        "repo": repo,
        "error_count": len(recent_errors),
        "recent_errors": recent_errors,
        "snapshot": perf_snapshot,
        "markdown": markdown,
        "issue_url": issue_url,
    }
