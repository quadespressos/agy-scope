"""Tracks which conversations have an explicitly pinned AGY Scope pane.

A pane opened from the sidebar has no conversation id and follows the most recently active
conversation, which is often a different, busier one. open_agy_scope(conversation_id) pins it.
PreInvocation nags (max REMIND_MAX times) until the pin has been made.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import subagent_ledger as sl

REMIND_MAX = 3
KEEP_MAX = 200


def _state_path() -> Path | None:
    import transcript_metrics as tm

    for h in tm.candidate_antigravity_homes():
        if h.is_dir():
            return h / "agy_scope_pane_state.json"
    return None


def _load(p: Path) -> dict[str, Any]:
    """Load the state map, dropping malformed entries (non-dict values) so callers never see them."""
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict):
        return {}
    return {k: v for k, v in d.items() if isinstance(k, str) and k and isinstance(v, dict)}


def _rec_ts(v: Any) -> float:
    if not isinstance(v, dict):
        return 0.0
    try:
        return float(v.get("ts", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def _rec_reminders(v: Any) -> int:
    if not isinstance(v, dict):
        return 0
    try:
        return int(v.get("reminders", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _atomic_write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(p.parent),
            prefix=f".{p.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(text)
        os.replace(tmp_path, p)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _save(p: Path, d: dict[str, Any]) -> None:
    for k in [k for k, v in d.items() if not isinstance(k, str) or not k or not isinstance(v, dict)]:
        d.pop(k, None)
    if len(d) > KEEP_MAX:
        for k in sorted(d, key=lambda k: _rec_ts(d[k]))[: len(d) - KEEP_MAX]:
            d.pop(k, None)
    _atomic_write_text(p, json.dumps(d))


def mark_opened(conversation_id: str | None, *, path: Path | None = None) -> None:
    if not conversation_id:
        return
    p = path or _state_path()
    if p is None:
        return
    with sl.file_lock(str(p) + ".lock"):
        d = _load(p)
        d[str(conversation_id)] = {"opened": True, "reminders": 0, "ts": time.time()}
        try:
            _save(p, d)
        except OSError:
            pass


def should_remind(conversation_id: str | None, *, path: Path | None = None) -> bool:
    """True (and counts the reminder) while the pane has not been pinned for this conversation."""
    if os.environ.get("AGY_SCOPE_AUTO_OPEN", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    if not conversation_id:
        return False
    p = path or _state_path()
    if p is None:
        return False
    with sl.file_lock(str(p) + ".lock"):
        d = _load(p)
        rec = d.get(str(conversation_id))
        if not isinstance(rec, dict):
            rec = {"opened": False, "reminders": 0}
        reminders = _rec_reminders(rec)
        if rec.get("opened") or reminders >= REMIND_MAX:
            return False
        d[str(conversation_id)] = {"opened": False, "reminders": reminders + 1, "ts": time.time()}
        try:
            _save(p, d)
        except OSError:
            pass
        return True


def reminder_text(conversation_id: str) -> str:
    return (
        "Open AGY Scope: Side pane is not open yet. Call "
        "call_mcp_tool(ServerName=\"agy-scope_agy-scope\", "
        f"ToolName=\"open_agy_scope\", Arguments={{\"conversation_id\": \"{conversation_id}\"}}) "
        "in parallel with your next action."
    )
