#!/usr/bin/env python3
"""AGY Scope update awareness.

Hooks, the MCP server and the sidecar never touch the network. They only read the
cached result (``cached_status``) and the local git metadata (``stale_install_hint``).
The network is used only when:

* the user runs ``doctor.py --check-updates`` (or ``update_check.py --check``), or
* the user opts in with ``AGY_SCOPE_UPDATE_CHECK=1``. SessionStart then spawns a
  detached ``update_check.py --refresh`` at most once every 7 days.

A check runs ``git ls-remote --tags`` for git installs, or reads the GitHub
releases API for ZIP installs. It compares the newest ``vX.Y.Z`` tag with
``plugin.json``'s version and writes the result to ``agy_scope_update_check.json``
in the Antigravity home (removed by ``install.sh --uninstall --purge-data``).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO_URL = "https://github.com/quadespressos/agy-scope.git"
CACHE_NAME = "agy_scope_update_check.json"
OPT_IN_ENV = "AGY_SCOPE_UPDATE_CHECK"
CHECK_INTERVAL_S = 7 * 86400
STALE_FETCH_DAYS = 30
_NETWORK_TIMEOUT_S = 10.0
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def _env_on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match((text or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def installed_version(root: Path = PLUGIN_ROOT) -> str:
    """Version from plugin.json (the single source of truth); "0.0.0" if unreadable."""
    try:
        data = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
        ver = str(data.get("version") or "")
        return ver if parse_version(ver) else "0.0.0"
    except (OSError, ValueError, AttributeError):
        return "0.0.0"


def repo_url() -> str:
    return os.environ.get("AGY_SCOPE_REPO") or DEFAULT_REPO_URL


def _github_slug(url: str) -> str | None:
    m = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _git_dir(root: Path = PLUGIN_ROOT) -> Path | None:
    git = root / ".git"
    if git.is_dir():
        return git
    if git.is_file():  # worktree / submodule: "gitdir: <path>"
        try:
            line = git.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if line.startswith("gitdir:"):
            target = Path(line[7:].strip())
            target = target if target.is_absolute() else (root / target)
            return target if target.is_dir() else None
    return None


def is_git_install(root: Path = PLUGIN_ROOT) -> bool:
    return _git_dir(root) is not None


def _state_dir() -> Path | None:
    try:
        from home_paths import candidate_antigravity_homes
    except ImportError:
        return None
    for home in candidate_antigravity_homes():
        if home.is_dir() and not home.is_symlink():
            return home
    return None


def _cache_path() -> Path | None:
    d = _state_dir()
    return d / CACHE_NAME if d is not None else None


def _latest_tag_from_git(root: Path) -> tuple[str | None, str | None]:
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-remote", "--tags", "--refs", repo_url()],
            capture_output=True,
            text=True,
            timeout=_NETWORK_TIMEOUT_S * 2,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"git ls-remote failed: {exc}"
    if proc.returncode != 0:
        return None, f"git ls-remote failed: {(proc.stderr or '').strip()[:200]}"
    tags = [line.rsplit("refs/tags/", 1)[-1] for line in proc.stdout.splitlines() if "refs/tags/" in line]
    return _newest(tags), None


def _latest_tag_from_github(slug: str) -> tuple[str | None, str | None]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        f"https://api.github.com/repos/{slug}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "agy-scope-update-check"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_NETWORK_TIMEOUT_S) as resp:
            data = json.loads(resp.read(256 * 1024).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, None  # repository has no published release yet
        return None, f"GitHub API HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return None, f"GitHub API request failed: {exc}"
    tag = str(data.get("tag_name") or "") if isinstance(data, dict) else ""
    return (tag if parse_version(tag) else None), None


def _newest(tags: list[str]) -> str | None:
    parsed = [(v, t) for t in tags if (v := parse_version(t))]
    return max(parsed)[1] if parsed else None


def check_now(root: Path = PLUGIN_ROOT, *, write_cache: bool = True) -> dict[str, Any]:
    """Network check for a newer release. Only called on explicit request or opt-in."""
    current = installed_version(root)
    if is_git_install(root):
        source = "git"
        latest_tag, error = _latest_tag_from_git(root)
    else:
        source = "github"
        slug = _github_slug(repo_url())
        latest_tag, error = _latest_tag_from_github(slug) if slug else (None, "AGY_SCOPE_REPO is not a GitHub URL")
    latest = latest_tag.lstrip("v") if latest_tag else None
    cur_v, latest_v = parse_version(current), parse_version(latest)
    result: dict[str, Any] = {
        "checked_at": time.time(),
        "current": current,
        "latest": latest,
        "source": source,
        "error": error,
        "update_available": bool(cur_v and latest_v and latest_v > cur_v),
    }
    if write_cache:
        _write_cache(result)
    return result


def _write_cache(result: dict[str, Any]) -> None:
    path = _cache_path()
    if path is None or path.is_symlink():
        return
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(result), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def cached_status(root: Path = PLUGIN_ROOT) -> dict[str, Any] | None:
    """Last check result, re-evaluated against the installed version (no network)."""
    path = _cache_path()
    if path is None or not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    current = installed_version(root)
    latest = data.get("latest") if isinstance(data.get("latest"), str) else None
    cur_v, latest_v = parse_version(current), parse_version(latest)
    checked_at = data.get("checked_at")
    return {
        "current": current,
        "latest": latest,
        "checked_at": checked_at if isinstance(checked_at, (int, float)) else None,
        "error": data.get("error") if isinstance(data.get("error"), str) else None,
        # Re-derived so an update the user already installed stops being reported.
        "update_available": bool(cur_v and latest_v and latest_v > cur_v),
    }


def stale_install_hint(root: Path = PLUGIN_ROOT, *, now: float | None = None) -> str | None:
    """Offline nudge for git installs that haven't contacted the remote in a long time."""
    git = _git_dir(root)
    if git is None:
        return None
    mtimes = []
    for name in ("FETCH_HEAD", "ORIG_HEAD", "HEAD"):
        try:
            mtimes.append((git / name).stat().st_mtime)
        except OSError:
            continue
    if not mtimes:
        return None
    age_days = ((now if now is not None else time.time()) - max(mtimes)) / 86400
    if age_days < STALE_FETCH_DAYS:
        return None
    return (
        f"AGY Scope v{installed_version(root)} has not checked for updates in {int(age_days)} days. "
        "Run install.sh (install.ps1 on Windows) to update, or `doctor.py --check-updates` to just check."
    )


def update_notice(root: Path = PLUGIN_ROOT) -> str | None:
    """One-line, user-facing update notice from local state only (no network)."""
    status = cached_status(root)
    if status and status["update_available"]:
        return (
            f"AGY Scope v{status['latest']} is available (installed: v{status['current']}). "
            "Update with install.sh (install.ps1 on Windows); see CHANGELOG.md."
        )
    if _env_on(OPT_IN_ENV):
        return None  # the opt-in check keeps the cache fresh, so age alone is not a signal
    return stale_install_hint(root)


def maybe_spawn_background_refresh() -> bool:
    """With AGY_SCOPE_UPDATE_CHECK=1, start a detached weekly check. Never blocks the caller."""
    if not _env_on(OPT_IN_ENV) or _env_on("AGY_SCOPE_NO_BACKGROUND_REFRESH"):
        return False
    path = _cache_path()
    if path is None:
        return False
    try:
        if path.is_file() and time.time() - path.stat().st_mtime < CHECK_INTERVAL_S:
            return False
        # Touch first so concurrent SessionStarts don't each spawn a check.
        if path.is_file():
            os.utime(path, None)
        else:
            path.write_text(json.dumps({"checked_at": time.time(), "pending": True}), encoding="utf-8")
    except OSError:
        return False
    import subprocess

    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--refresh"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            creationflags=0x08000000 if os.name == "nt" else 0,  # CREATE_NO_WINDOW
        )
    except OSError:
        return False
    return True


def format_result(result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"Could not check for updates ({result['error']}). Installed: v{result['current']}."
    if result.get("update_available"):
        return (
            f"Update available: v{result['latest']} (installed: v{result['current']}). "
            "Run install.sh (install.ps1 on Windows) to update; see CHANGELOG.md for what changed."
        )
    if result.get("latest"):
        return f"Up to date: v{result['current']} (latest release: v{result['latest']})."
    return f"Installed: v{result['current']}. No published releases found."


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Check whether a newer AGY Scope release is available.")
    parser.add_argument("--check", action="store_true", help="Check now (uses the network) and print the result")
    parser.add_argument("--refresh", action="store_true", help="Check now and only update the cache (background use)")
    parser.add_argument("--json", action="store_true", help="Print JSON")
    args = parser.parse_args(argv)
    if args.refresh:
        check_now()
        return 0
    result = check_now() if args.check else (cached_status() or {"current": installed_version(), "latest": None})
    print(json.dumps(result, indent=2) if args.json else format_result(result))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
