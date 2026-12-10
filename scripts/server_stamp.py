"""Stale-server stamp: the MCP server records the code version it started with; the hook warns once
when the code on disk is newer (the plugin must be restarted to pick it up)."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

STALE_MARGIN_S = 2.0
STALE_TEXT = "AGY Scope server is older than code on disk: restart the plugin (toggle in Customizations -> Installed or restart Antigravity)"


def code_mtime(scripts_dir: Path | None = None) -> float:
    d = scripts_dir or Path(__file__).resolve().parent
    best = 0.0
    for f in d.glob("*.py"):
        try:
            best = max(best, f.stat().st_mtime)
        except OSError:
            pass
    ui_file = d.parent / "ui" / "viewer.html"
    try:
        if ui_file.is_file():
            best = max(best, ui_file.stat().st_mtime)
    except OSError:
        pass
    return best


def _stamp_path() -> Path | None:
    import transcript_metrics as tm

    for h in tm.candidate_antigravity_homes():
        if h.is_dir():
            return h / "agy_scope_server_stamp.json"
    return None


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


def write_stamp(*, path: Path | None = None, scripts_dir: Path | None = None) -> None:
    p = path or _stamp_path()
    if p is None:
        return
    data: dict[str, Any] = {
        "code_mtime": code_mtime(scripts_dir),
        "pid": os.getpid(),
        "started_at": time.time(),
        "warned": False,
    }
    try:
        _atomic_write_text(p, json.dumps(data))
    except OSError:
        pass


def stale_warning(*, path: Path | None = None, scripts_dir: Path | None = None) -> str | None:
    """Return the warning once per stamp when code on disk is newer than the running server."""
    p = path or _stamp_path()
    if p is None:
        return None
    try:
        import subagent_ledger as _sl

        lock_ctx = _sl.file_lock(str(p) + ".lock")
    except Exception:
        from contextlib import nullcontext

        lock_ctx = nullcontext()
    try:
        with lock_ctx:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("warned"):
                return None
            if code_mtime(scripts_dir) - float(data.get("code_mtime", 0)) <= STALE_MARGIN_S:
                return None
            data["warned"] = True
            _atomic_write_text(p, json.dumps(data))
    except (OSError, ValueError):
        return None
    return STALE_TEXT
