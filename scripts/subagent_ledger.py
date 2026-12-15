"""File-locked, 7-day TTL ledger for killed subagents and swarm workers."""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Callable, Iterator

_LEDGER_TTL_S = 7 * 86400
_WRITE_RETRIES = 4
_WRITE_RETRY_SLEEP_S = 0.05
_LOCK_TIMEOUT_S = 2.0


@contextlib.contextmanager
def file_lock(lock_path: Path | str, *, timeout_s: float = _LOCK_TIMEOUT_S) -> Iterator[bool]:
    """Best-effort exclusive inter-process lock (fcntl on POSIX, msvcrt on Windows).

    Yields True when the lock was acquired, False when locking is unavailable or timed out (callers
    proceed unlocked rather than block a hook past its host timeout).
    """
    fh = None
    locked = False
    mode = ""
    try:
        try:
            fh = open(str(lock_path), "a+b")
        except OSError:
            fh = None
        if fh is not None:
            deadline = time.monotonic() + max(0.0, timeout_s)
            try:
                import fcntl  # POSIX

                mode = "fcntl"
                while True:
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except (BlockingIOError, PermissionError):
                        if time.monotonic() >= deadline:
                            break
                        time.sleep(0.01)
            except ImportError:
                try:
                    import msvcrt  # Windows

                    mode = "msvcrt"
                    fh.seek(0)
                    while True:
                        try:
                            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                            locked = True
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                break
                            time.sleep(0.01)
                except ImportError:
                    mode = ""
            except OSError:
                locked = False
        yield locked
    finally:
        if fh is not None:
            if locked:
                try:
                    if mode == "fcntl":
                        import fcntl

                        fcntl.flock(fh, fcntl.LOCK_UN)
                    elif mode == "msvcrt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def replace_with_retry(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
    """os.replace that retries briefly on PermissionError (Windows AV/indexer briefly holding dst)."""
    for attempt in range(_WRITE_RETRIES):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _WRITE_RETRIES - 1:
                raise
            time.sleep(_WRITE_RETRY_SLEEP_S * (attempt + 1))


def _ledger_path(homes_fn: Callable[[], list[Path]], *, create: bool = True) -> Path:
    """Ledger file in the first existing Antigravity home. ``create=False`` (read paths) never makes directories."""
    for base in homes_fn():
        if base.is_dir():
            return base / "agy_scope_killed_subagents.json"
    base = Path.home() / ".gemini" / "antigravity-insiders"
    if create:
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
    return out


def record_killed_subagents(
    ids: list[str],
    homes_fn: Callable[[], list[Path]],
    atomic_write_fn: Callable[..., None],
    ledger_file: Path | None = None,
) -> None:
    """Persist killed subagent IDs (with timestamp, 7-day TTL) under an exclusive file lock."""
    target = ledger_file or _ledger_path(homes_fn)
    with file_lock(str(target) + ".lock"):
        merged = _load_ledger(target)
        now = time.time()
        for x in ids:
            if x:
                merged[str(x)] = now
        # atomic_write_fn returns False (rather than raising) when os.replace fails, e.g. a transient
        # Windows PermissionError while another process has the ledger open; retry a few times.
        for attempt in range(_WRITE_RETRIES):
            ok = atomic_write_fn(target, merged, prefix=".cg_killed_")
            if ok is not False:
                break
            time.sleep(_WRITE_RETRY_SLEEP_S * (attempt + 1))


_LEDGER_READ_CACHE: dict[str, tuple[int, int, dict[str, float]]] = {}


def is_killed_subagent(
    conversation_id: str | None,
    homes_fn: Callable[[], list[Path]],
    ledger_file: Path | None = None,
) -> bool:
    if not conversation_id:
        return False
    try:
        target = ledger_file or _ledger_path(homes_fn, create=False)
        st = target.stat()
        key = str(target)
        cached = _LEDGER_READ_CACHE.get(key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            data = cached[2]
        else:
            with file_lock(str(target) + ".lock"):
                data = _load_ledger(target)
            _LEDGER_READ_CACHE[key] = (st.st_mtime_ns, st.st_size, data)
        ts = data.get(str(conversation_id))
        # Re-check the TTL: a long-lived process (MCP server) can hold a cached ledger past an entry's expiry.
        return ts is not None and time.time() - ts <= _LEDGER_TTL_S
    except OSError:
        return False
