"""Shared test isolation: never let the suite touch the real Antigravity home.

Importing this module (every test module does so before importing anything from
``scripts/``) points HOME, USERPROFILE and ANTIGRAVITY_HOME at a per-run temp
directory for the whole test process, and sets the kill switches that stop WSL2
``/mnt/c/Users/*`` home discovery and background ``worker_health.py --refresh``
spawns. Tests that spawn scripts as subprocesses should pass ``env=isolated_env()``
(optionally with their own ``home``) so children inherit the same isolation.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

ISOLATION_FLAGS = {
    "AGY_SCOPE_NO_WSL_DISCOVERY": "1",
    "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1",
    "PYTHONUTF8": "1",
}
# Env vars that could redirect discovery back to a real profile.
_REDIRECT_KEYS = ("GEMINI_HOME", "PLUGIN_DATA", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")

SESSION_HOME = Path(tempfile.mkdtemp(prefix="agy-scope-tests-"))
atexit.register(shutil.rmtree, SESSION_HOME, True)


def isolated_env(home: str | os.PathLike[str] | None = None, base: dict[str, str] | None = None, **extra: str) -> dict[str, str]:
    """Return a copy of ``base`` (default ``os.environ``) isolated to ``home``."""
    env = dict(os.environ if base is None else base)
    for key in _REDIRECT_KEYS:
        env.pop(key, None)
    root = str(home if home is not None else SESSION_HOME)
    env["HOME"] = root
    env["USERPROFILE"] = root
    env["ANTIGRAVITY_HOME"] = root
    env.update(ISOLATION_FLAGS)
    env.update(extra)
    return env


def install_process_isolation() -> None:
    """Apply isolation to this process's environment (idempotent)."""
    if os.environ.get("_AGY_SCOPE_TEST_ISOLATED") == str(SESSION_HOME):
        return
    isolated = isolated_env()
    for key in _REDIRECT_KEYS:
        os.environ.pop(key, None)
    os.environ.update(isolated)
    os.environ["_AGY_SCOPE_TEST_ISOLATED"] = str(SESSION_HOME)


install_process_isolation()
