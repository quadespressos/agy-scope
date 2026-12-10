"""Cross-platform Antigravity data directory discovery (Linux, macOS, Windows, WSL2)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

_HOMES_TTL_S = 30.0
_ENV_KEYS = (
    "ANTIGRAVITY_HOME",
    "GEMINI_HOME",
    "XDG_CONFIG_HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "HOME",
    "USERPROFILE",
    "AGY_SCOPE_NO_WSL_DISCOVERY",
)
# Set to 1 to skip the WSL2 /mnt/c/Users/* scan (tests, or a Linux-only Antigravity install).
NO_WSL_DISCOVERY_ENV = "AGY_SCOPE_NO_WSL_DISCOVERY"
_homes_cache: tuple[tuple[Any, ...], float, list[Path]] | None = None


def candidate_antigravity_homes() -> list[Path]:
    """Cached (30s, env-keyed) discovery; the /mnt/c scan is slow on WSL2."""
    global _homes_cache
    key = tuple(os.environ.get(k) for k in _ENV_KEYS)
    now = time.monotonic()
    if _homes_cache and _homes_cache[0] == key and now - _homes_cache[1] < _HOMES_TTL_S:
        return list(_homes_cache[2])
    result = _discover_antigravity_homes()
    _homes_cache = (key, now, result)
    return list(result)


def _env_flag(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _discover_antigravity_homes() -> list[Path]:
    """Return existing/candidate Antigravity data directories across OSes and WSL2.

    ANTIGRAVITY_HOME is authoritative: when set, only it (and its antigravity[-insiders] children) is returned.
    """
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            candidates.append(p)

    explicit = (os.environ.get("ANTIGRAVITY_HOME") or "").strip()
    if explicit:
        base = Path(os.path.expanduser(explicit))
        _add(base)
        _add(base / "antigravity-insiders")
        _add(base / "antigravity")
        return candidates

    for env_key in ("GEMINI_HOME",):
        val = os.environ.get(env_key)
        if val:
            base = Path(os.path.expanduser(val))
            _add(base)
            _add(base / "antigravity-insiders")
            _add(base / "antigravity")

    home = Path.home()
    _add(home / ".gemini" / "antigravity-insiders")
    _add(home / ".gemini" / "antigravity")
    _add(home / ".antigravity-ide")

    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
    _add(xdg_cfg / "Antigravity - Insiders")
    _add(xdg_cfg / "Antigravity")

    mac_support = home / "Library" / "Application Support"
    _add(mac_support / "Antigravity - Insiders")
    _add(mac_support / "Antigravity")

    for win_env in ("APPDATA", "LOCALAPPDATA"):
        wval = os.environ.get(win_env)
        if wval:
            wbase = Path(wval)
            _add(wbase / "Antigravity - Insiders")
            _add(wbase / "Antigravity")

    wsl_users = Path("/mnt/c/Users")
    if not _env_flag(NO_WSL_DISCOVERY_ENV) and wsl_users.is_dir():
        try:
            for udir in wsl_users.iterdir():
                if not udir.is_dir() or udir.name in ("Public", "Default", "Default User", "All Users"):
                    continue
                _add(udir / ".gemini" / "antigravity-insiders")
                _add(udir / ".gemini" / "antigravity")
        except OSError:
            pass

    return candidates
