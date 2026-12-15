"""Rule-bloat, MCP tool-bloat, and storage-bloat audits for AGY Scope."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable


ALWAYS_ON_RULES_BUDGET_TOKENS = 20_000
ALWAYS_ON_RULES_DEMOTION_WARN_TOKENS = 16_000
RULES_FILE_READ_CAP_BYTES = 256 * 1024
MCP_CONFIG_READ_CAP_BYTES = 1024 * 1024
TASK_LOG_WRITE_AMP_BYTES = 5 * 1024 * 1024  # 5 MB
TASK_LOG_RECENT_LARGE_BYTES = 2 * 1024 * 1024  # 2 MB when recently modified
TASK_LOG_RECENT_WINDOW_SEC = 600.0
# The O_TRUNC regression rewrites a log only while its task is running; a large log whose mtime is
# older than this is reported as idle disk usage ("active": False) rather than live write-amplification.
TASK_LOG_ACTIVE_WINDOW_SEC = 24 * 3600.0


def _gemini_base_dir() -> Path:
    """Resolve the .gemini root respecting GEMINI_HOME / ANTIGRAVITY_HOME env vars."""
    gem = os.environ.get("GEMINI_HOME")
    if gem:
        return Path(os.path.expanduser(gem))
    ag = os.environ.get("ANTIGRAVITY_HOME")
    if ag:
        ag_p = Path(os.path.expanduser(ag))
        if ag_p.name in ("antigravity", "antigravity-insiders"):
            return ag_p.parent
        return ag_p
    return Path.home() / ".gemini"


def _safe_workspace_dir(workspace_path: Any) -> Path | None:
    """Accept a caller-supplied workspace only if it is an existing, non-symlink directory."""
    if not workspace_path:
        return None
    try:
        raw = os.fspath(workspace_path)
    except TypeError:
        return None
    if not isinstance(raw, str) or "\x00" in raw:
        return None
    try:
        ws = Path(raw).expanduser()
        if ws.is_symlink() or not ws.is_dir():
            return None
        return ws.resolve()
    except (OSError, ValueError):
        return None


def _contained_file(p: Path, root: Path) -> bool:
    """True if p is a regular non-symlink file whose real path stays inside root."""
    try:
        if p.is_symlink() or not p.is_file():
            return False
        return p.resolve().is_relative_to(root)
    except (OSError, ValueError):
        return False


def _read_capped_chars(p: Path, cap_bytes: int = RULES_FILE_READ_CAP_BYTES) -> tuple[int, bool]:
    """Return (estimated_chars, truncated) reading at most cap_bytes; scales by file size beyond the cap."""
    try:
        st_size = p.stat().st_size
        with p.open("rb") as fh:
            data = fh.read(cap_bytes)
    except OSError:
        return 0, False
    chars = len(data.decode("utf-8", errors="replace"))
    if st_size > len(data) and data:
        return int(chars * (st_size / len(data))), True
    return chars, False


def audit_rule_bloat(
    workspace_path: str | None = None,
    *,
    include_plugins: bool = True,
) -> dict[str, Any]:
    """Measure always-on rule footprint against Antigravity's 20,000-token auto-demotion budget."""
    gemini_base = _gemini_base_dir()
    user_ws_candidates: list[Path] = [gemini_base / "GEMINI.md"]
    ws = _safe_workspace_dir(workspace_path)
    if ws is not None:
        ws_files = [ws / "GEMINI.md", ws / "AGENTS.md"]
        rules_dir = ws / ".agents" / "rules"
        if not rules_dir.is_symlink() and rules_dir.is_dir():
            ws_files.extend(sorted(rules_dir.glob("*.md"))[:200])
        user_ws_candidates.extend(f for f in ws_files if _contained_file(f, ws))

    plugin_candidates: list[Path] = []
    if include_plugins:
        plugins_dir = gemini_base / "config" / "plugins"
        if plugins_dir.is_dir():
            plugin_candidates.extend(sorted(plugins_dir.glob("*/rules/*.md")))

    seen: set[Path] = set()
    files: list[dict[str, Any]] = []
    total_chars = 0
    user_ws_chars = 0
    plugin_chars = 0
    any_read_truncated = False

    for source, group in (("user_workspace", user_ws_candidates), ("plugin", plugin_candidates)):
        for p in group:
            if not p.is_file():
                continue
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            size, read_truncated = _read_capped_chars(p)
            any_read_truncated = any_read_truncated or read_truncated
            total_chars += size
            if source == "plugin":
                plugin_chars += size
            else:
                user_ws_chars += size
            files.append({
                "path": str(p),
                "chars": size,
                "est_tokens": (size + 3) // 4,
                "source": source,
            })

    est_tokens = (total_chars + 3) // 4
    budget_pct = round((est_tokens / ALWAYS_ON_RULES_BUDGET_TOKENS) * 100.0, 1)
    demotion_risk = est_tokens >= ALWAYS_ON_RULES_DEMOTION_WARN_TOKENS
    exceeds_budget = est_tokens > ALWAYS_ON_RULES_BUDGET_TOKENS
    largest_file = max(files, key=lambda f: f["chars"]) if files else None

    return {
        "total_chars": total_chars,
        "user_workspace_chars": user_ws_chars,
        "plugin_chars": plugin_chars,
        "est_tokens": est_tokens,
        "budget_tokens": ALWAYS_ON_RULES_BUDGET_TOKENS,
        "budget_pct": budget_pct,
        "demotion_risk": demotion_risk,
        "exceeds_budget": exceeds_budget,
        "largest_file": largest_file,
        "file_count": len(files),
        "files": files,
        "read_truncated": any_read_truncated,
        "is_bloated": user_ws_chars > 3000 or demotion_risk,
        "is_critical_bloat": total_chars > 24000 or exceeds_budget,
    }


def audit_tool_bloat(
    homes_fn: Callable[[], list[Path]],
    workspace_path: str | None = None,
) -> dict[str, Any]:
    """Measure configured MCP server/tool schema footprint, distinguishing eager vs lazy-loaded tools."""
    candidates: list[Path] = []
    for base in homes_fn():
        candidates.append(base / "mcp_config.json")
    plugins_dir = _gemini_base_dir() / "config" / "plugins"
    if plugins_dir.is_dir():
        candidates.extend(sorted(plugins_dir.glob("*/mcp_config.json")))
    ws = _safe_workspace_dir(workspace_path)
    if ws is not None:
        candidates.extend(
            f for f in (ws / ".gemini" / "mcp_config.json", ws / ".mcp.json") if _contained_file(f, ws)
        )

    seen: set[Path] = set()
    servers: set[str] = set()
    eager_servers: set[str] = set()
    eager_tools: set[str] = set()
    deferred_tools: set[str] = set()
    total_chars = 0
    files: list[dict[str, Any]] = []
    for p in candidates:
        rp = p.resolve() if p.exists() else p
        if rp in seen or not p.is_file():
            continue
        seen.add(rp)
        try:
            if p.stat().st_size > MCP_CONFIG_READ_CAP_BYTES:
                continue
            raw = p.read_text(encoding="utf-8", errors="replace")
            total_chars += len(raw)
            data = json.loads(raw)
            srv_map = data.get("mcpServers") if isinstance(data, dict) else None
            if isinstance(srv_map, dict):
                for sname, sdef in srv_map.items():
                    if isinstance(sdef, dict) and sdef.get("disabled"):
                        continue
                    sname_str = str(sname)
                    servers.add(sname_str)
                    if isinstance(sdef, dict):
                        srv_eager = sdef.get("eager") is True or sdef.get("defer_loading") is False
                        srv_deferred = sdef.get("defer_loading") is True
                        if srv_eager and not srv_deferred:
                            eager_servers.add(sname_str)
                            eager_tools.add(f"{sname_str}.*")
                        tools_cfg = sdef.get("tools")
                        tool_items: list[tuple[str, dict[str, Any]]] = []
                        if isinstance(tools_cfg, dict):
                            tool_items = [
                                (str(tname), tdef)
                                for tname, tdef in tools_cfg.items()
                                if isinstance(tdef, dict)
                            ]
                        elif isinstance(tools_cfg, list):
                            tool_items = [
                                (str(item.get("name")), item)
                                for item in tools_cfg
                                if isinstance(item, dict) and item.get("name")
                            ]
                        for tname, tdef in tool_items:
                            if tdef.get("defer_loading") is True or tdef.get("eager") is False:
                                deferred_tools.add(f"{sname_str}.{tname}")
                            elif tdef.get("eager") is True or tdef.get("defer_loading") is False:
                                eager_servers.add(sname_str)
                                eager_tools.add(f"{sname_str}.{tname}")
            files.append({"path": str(p), "chars": len(raw)})
        except Exception:
            continue

    lazy_servers = sorted(servers - eager_servers)
    return {
        "mcp_server_count": len(servers),
        "servers": sorted(servers),
        "eager_servers": sorted(eager_servers),
        "eager_tools": sorted(eager_tools),
        "eager_tool_count": len(eager_tools),
        "deferred_tools": sorted(deferred_tools),
        "deferred_tool_count": len(deferred_tools),
        "lazy_servers": lazy_servers,
        "lazy_server_count": len(lazy_servers),
        "total_chars": total_chars,
        "files": files,
        "is_tool_bloated": len(eager_tools) >= 4 or len(servers) >= 6 or total_chars > 8000,
    }


def find_idle_mcp_servers(
    servers: list[str],
    homes_fn: Callable[[], list[Path]],
    max_transcripts: int = 12,
    max_bytes_per_file: int = 200_000,
) -> list[str]:
    """Return configured MCP servers with zero tool references across recent transcripts."""
    if not servers:
        return []
    transcript_files: list[tuple[float, Path]] = []
    for cand in homes_fn():
        brain_dir = cand / "brain"
        if not brain_dir.is_dir():
            continue
        try:
            for conv in brain_dir.iterdir():
                tp = conv / ".system_generated" / "logs" / "transcript.jsonl"
                if tp.is_file():
                    try:
                        transcript_files.append((tp.stat().st_mtime, tp))
                    except OSError:
                        continue
        except OSError:
            continue
    if not transcript_files:
        return []

    transcript_files.sort(key=lambda item: item[0], reverse=True)
    recent = [tp for _, tp in transcript_files[:max_transcripts]]
    used: set[str] = set()
    for tp in recent:
        if len(used) >= len(servers):
            break
        try:
            with tp.open("rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - max_bytes_per_file))
                chunk = fh.read(max_bytes_per_file).decode("utf-8", errors="replace")
        except OSError:
            continue
        for srv in servers:
            if srv in used:
                continue
            if f"mcp_{srv}_" in chunk or f"mcp__{srv}" in chunk or f'"{srv}"' in chunk:
                used.add(srv)
    return sorted(s for s in servers if s not in used)


def _dir_size_and_count(
    root: Path,
    max_entries: int = 200_000,
    *,
    per_dir_cap: int = 5_000,
    include_truncated: bool = False,
) -> tuple[Any, ...]:
    """Return (total_bytes, item_count, top_children[, truncated]) safely bounded per directory.

    Files are enumerated (cheap, via scandir d_type) up to ``max_entries``; only the first
    ``per_dir_cap`` files of each top-level child are stat()ed and the rest are extrapolated
    from that sample's average size. ``truncated`` is True only when enumeration stopped early,
    i.e. the counts themselves are incomplete. Symlinks are never followed.
    """
    if root.is_symlink() or not root.is_dir():
        return (0, 0, [], False) if include_truncated else (0, 0, [])
    total = 0
    count = 0
    truncated = False
    children: list[tuple[int, str]] = []
    try:
        with os.scandir(root) as top_it:
            top_entries = list(top_it)
    except OSError:
        return (0, 0, [], False) if include_truncated else (0, 0, [])
    for entry in top_entries:
        if count >= max_entries:
            truncated = True
            break
        csize = 0
        try:
            if entry.is_file(follow_symlinks=False):
                csize = entry.stat(follow_symlinks=False).st_size
                count += 1
            elif entry.is_dir(follow_symlinks=False):
                sampled_bytes = 0
                sampled = 0
                unsampled = 0
                stack = [entry.path]
                while stack:
                    if count >= max_entries:
                        truncated = True
                        break
                    try:
                        it = os.scandir(stack.pop())
                    except OSError:
                        continue
                    with it:
                        for sub in it:
                            if count >= max_entries:
                                truncated = True
                                break
                            try:
                                if sub.is_dir(follow_symlinks=False):
                                    stack.append(sub.path)
                                elif sub.is_file(follow_symlinks=False):
                                    count += 1
                                    if sampled < per_dir_cap:
                                        sampled_bytes += sub.stat(follow_symlinks=False).st_size
                                        sampled += 1
                                    else:
                                        unsampled += 1
                            except OSError:
                                continue
                csize = sampled_bytes
                if unsampled and sampled:
                    csize += int(unsampled * (sampled_bytes / sampled))
        except OSError:
            continue
        total += csize
        children.append((csize, entry.name))
    children.sort(key=lambda x: x[0], reverse=True)
    top = [{"name": name, "mb": round(sz / (1024 * 1024), 2)} for sz, name in children[:3] if sz > 0]
    return (total, count, top, truncated) if include_truncated else (total, count, top)


def scan_write_amp_warnings(
    roots: list[Path],
    *,
    caches_dir: Path | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """Inspect brain `.system_generated/tasks/task-*.log` files and macOS Squirrel pending updates
    for SSD write-amplification risks (e.g. v2.40.0/v2.41.0 O_TRUNC task-log rewrites)."""
    ts_now = time.time() if now is None else now
    warnings: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    # Overlapping homes (a symlinked home, a bind mount, WSL /mnt/c vs. a Linux alias) expose the
    # same file under different paths; dedupe on (st_dev, st_ino) so it is reported only once.
    seen_inodes: set[tuple[int, int]] = set()

    def _already_seen(st: os.stat_result) -> bool:
        if not st.st_ino:  # some filesystems report 0; fall back to path dedupe only
            return False
        key = (st.st_dev, st.st_ino)
        if key in seen_inodes:
            return True
        seen_inodes.add(key)
        return False

    for root in roots:
        brain_dir = root / "brain"
        if brain_dir.is_symlink() or not brain_dir.is_dir():
            continue
        try:
            with os.scandir(brain_dir) as conv_it:
                conv_entries = list(conv_it)
        except OSError:
            continue
        for conv in conv_entries:
            try:
                if conv.is_symlink() or not conv.is_dir(follow_symlinks=False):
                    continue
                tasks_dir = Path(conv.path) / ".system_generated" / "tasks"
                if tasks_dir.is_symlink() or not tasks_dir.is_dir():
                    continue
                with os.scandir(tasks_dir) as task_it:
                    for entry in task_it:
                        if not (entry.name.startswith("task-") and entry.name.endswith(".log")):
                            continue
                        try:
                            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        age_sec = max(0.0, ts_now - st.st_mtime)
                        is_large = st.st_size >= TASK_LOG_WRITE_AMP_BYTES
                        is_recent_large = (
                            st.st_size >= TASK_LOG_RECENT_LARGE_BYTES
                            and age_sec <= TASK_LOG_RECENT_WINDOW_SEC
                        )
                        if not (is_large or is_recent_large):
                            continue
                        path_str = str(Path(entry.path))
                        if path_str in seen_paths or _already_seen(st):
                            continue
                        seen_paths.add(path_str)
                        mb = round(st.st_size / (1024 * 1024), 2)
                        active = age_sec <= TASK_LOG_ACTIVE_WINDOW_SEC
                        warnings.append({
                            "kind": "task_log_write_amp",
                            "path": path_str,
                            "conversation_id": conv.name,
                            "mb": mb,
                            "age_sec": round(age_sec, 1),
                            "active": active,
                            "detail": (
                                f"Large task log {entry.name} ({mb:.2f} MB) in {conv.name} "
                                + (
                                    "(possible v2.40.0/v2.41.0 O_TRUNC full-file rewrite write-amplification)"
                                    if active
                                    else f"(idle {age_sec / 86400:.1f}d; disk usage only, not being rewritten)"
                                )
                            ),
                        })
            except OSError:
                continue

    # Check macOS Squirrel pending/Antigravity.zip update archive if ~/Library/Caches exists
    cdir = caches_dir if caches_dir is not None else (Path.home() / "Library" / "Caches")
    if not cdir.is_symlink() and cdir.is_dir():
        candidates: list[Path] = [cdir / "pending" / "Antigravity.zip"]
        try:
            with os.scandir(cdir) as cache_it:
                for entry in cache_it:
                    try:
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                        candidates.append(Path(entry.path) / "pending" / "Antigravity.zip")
                    except OSError:
                        continue
        except OSError:
            pass
        for zip_path in candidates:
            try:
                if zip_path.parent.is_symlink() or zip_path.is_symlink() or not zip_path.is_file():
                    continue
                st = zip_path.stat(follow_symlinks=False)
            except OSError:
                continue
            path_str = str(zip_path)
            if path_str in seen_paths or _already_seen(st):
                continue
            seen_paths.add(path_str)
            mb = round(st.st_size / (1024 * 1024), 2)
            warnings.append({
                "kind": "squirrel_pending_update",
                "path": path_str,
                "mb": mb,
                "active": True,
                "detail": (
                    f"Stuck Squirrel updater archive {zip_path} ({mb:.2f} MB) — "
                    "repeated auto-update retries can cause SSD write amplification"
                ),
            })

    warnings.sort(key=lambda w: float(w.get("mb") or 0.0), reverse=True)
    return warnings


def inspect_storage_bloat(homes_fn: Callable[[], list[Path]]) -> dict[str, Any]:
    """Inspect disk footprint of Antigravity brain, browser_recordings, and conversations (read-only)."""
    root: Path | None = None
    for cand in homes_fn():
        if cand.is_dir() and ((cand / "brain").is_dir() or (cand / "conversations").is_dir()):
            root = cand
            break
    if root is None:
        return {"found": False, "total_mb": 0.0, "areas": [], "truncated": False, "write_amp_warnings": []}

    areas: list[dict[str, Any]] = []
    total_bytes = 0
    any_truncated = False
    for name in ("brain", "browser_recordings", "conversations"):
        sz, cnt, top, trunc = _dir_size_and_count(root / name, include_truncated=True)
        total_bytes += sz
        any_truncated = any_truncated or trunc
        areas.append({"name": name, "mb": round(sz / (1024 * 1024), 2), "files": cnt, "top": top, "truncated": trunc})
    write_amp_warnings = scan_write_amp_warnings([root])
    return {
        "found": True,
        "root": str(root),
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "areas": areas,
        "truncated": any_truncated,
        "write_amp_warnings": write_amp_warnings,
    }
