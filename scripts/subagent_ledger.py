"""File-locked, 7-day TTL ledger for killed subagents and swarm workers."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

_LEDGER_TTL_S = 7 * 86400


def _ledger_path(homes_fn: Callable[[], list[Path]]) -> Path:
    for base in homes_fn():
        if base.is_dir():
            return base / "agy_scope_killed_subagents.json"
    base = Path.home() / ".gemini" / "antigravity-insiders"
    base.mkdir(parents=True, exist_ok=True)
    return base / "agy_scope_killed_subagents.json"


def _load_ledger(target: Path) -> dict[str, float]:
    """Return {id: recorded_ts}. Accepts the legacy list format; drops expired entries."""
    try:
        if target.is_symlink() or not target.exists():
            return {}
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {}
    now = time.time()
    out: dict[str, float] = {}
    if isinstance(data, list):
        for x in data:
            if x:
                out[str(x)] = now
    elif isinstance(data, dict):
        for k, v in data.items():
            try:
                ts = float(v)
            except (TypeError, ValueError):
                continue
            if k and now - ts <= _LEDGER_TTL_S:
                out[str(k)] = ts
    return {k: v for k, v in out.items() if now - v <= _LEDGER_TTL_S}


def record_killed_subagents(
    ids: list[str],
    homes_fn: Callable[[], list[Path]],
    atomic_write_fn: Callable[..., None],
    ledger_file: Path | None = None,
) -> None:
    """Persist killed subagent IDs (with timestamp, 7-day TTL) under an exclusive file lock."""
    target = ledger_file or _ledger_path(homes_fn)
    lock_fh = None
    try:
        try:
            import fcntl  # POSIX only

            lock_fh = open(str(target) + ".lock", "a")
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
        except Exception:
            lock_fh = None
        merged = _load_ledger(target)
        now = time.time()
        for x in ids:
            if x:
                merged[str(x)] = now
        atomic_write_fn(target, merged, prefix=".cg_killed_")
    finally:
        if lock_fh is not None:
            try:
                lock_fh.close()
            except Exception:
                pass


def is_killed_subagent(
    conversation_id: str | None,
    homes_fn: Callable[[], list[Path]],
    ledger_file: Path | None = None,
) -> bool:
    if not conversation_id:
        return False
    target = ledger_file or _ledger_path(homes_fn)
    return conversation_id in _load_ledger(target)
