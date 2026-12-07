"""Rule-bloat, MCP tool-bloat, and storage-bloat audits for AGY Scope."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable


ALWAYS_ON_RULES_BUDGET_TOKENS = 20_000
ALWAYS_ON_RULES_DEMOTION_WARN_TOKENS = 16_000


def audit_rule_bloat(
    workspace_path: str | None = None,
    *,
    include_plugins: bool = True,
) -> dict[str, Any]:
    """Measure always-on rule footprint against Antigravity's 20,000-token auto-demotion budget."""
    user_ws_candidates: list[Path] = [Path.home() / ".gemini" / "GEMINI.md"]
    if workspace_path:
        ws = Path(workspace_path)
        user_ws_candidates.extend([ws / "GEMINI.md", ws / "AGENTS.md"])
        rules_dir = ws / ".agents" / "rules"
        if rules_dir.is_dir():
            user_ws_candidates.extend(sorted(rules_dir.glob("*.md")))

    plugin_candidates: list[Path] = []
    if include_plugins:
        plugins_dir = Path.home() / ".gemini" / "config" / "plugins"
        if plugins_dir.is_dir():
            plugin_candidates.extend(sorted(plugins_dir.glob("*/rules/*.md")))

    seen: set[Path] = set()
    files: list[dict[str, Any]] = []
    total_chars = 0
    user_ws_chars = 0
    plugin_chars = 0

    for source, group in (("user_workspace", user_ws_candidates), ("plugin", plugin_candidates)):
        for p in group:
            if not p.is_file():
                continue
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            try:
                size = len(p.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                size = 0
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
        "files": files,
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
    plugins_dir = Path.home() / ".gemini" / "config" / "plugins"
    if plugins_dir.is_dir():
        candidates.extend(sorted(plugins_dir.glob("*/mcp_config.json")))
    if workspace_path:
        ws = Path(workspace_path)
        candidates.extend([ws / ".gemini" / "mcp_config.json", ws / ".mcp.json"])

    seen: set[Path] = set()
    servers: set[str] = set()
    eager_servers: set[str] = set()
    eager_tools: set[str] = set()
    total_chars = 0
    files: list[dict[str, Any]] = []
    for p in candidates:
        rp = p.resolve() if p.exists() else p
        if rp in seen or not p.is_file():
            continue
        seen.add(rp)
        try:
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
                        if sdef.get("eager") is True:
                            eager_servers.add(sname_str)
                            eager_tools.add(f"{sname_str}.*")
                        tools_cfg = sdef.get("tools")
                        if isinstance(tools_cfg, dict):
                            for tname, tdef in tools_cfg.items():
                                if isinstance(tdef, dict) and tdef.get("eager") is True:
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
            with tp.open("r", encoding="utf-8", errors="replace") as fh:
                chunk = fh.read(max_bytes_per_file)
        except OSError:
            continue
        for srv in servers:
            if srv in used:
                continue
            if f"mcp_{srv}_" in chunk or f"mcp__{srv}" in chunk or f'"{srv}"' in chunk:
                used.add(srv)
    return sorted(s for s in servers if s not in used)


def _dir_size_and_count(root: Path, max_entries: int = 2000) -> tuple[int, int, list[dict[str, Any]]]:
    """Return (total_bytes, item_count, top_children) safely bounded for fast local inspection."""
    if not root.is_dir():
        return 0, 0, []
    total = 0
    count = 0
    children: list[tuple[int, str]] = []
    try:
        for child in root.iterdir():
            csize = 0
            try:
                if child.is_file():
                    csize = child.stat().st_size
                    count += 1
                elif child.is_dir():
                    for sub in child.rglob("*"):
                        if count >= max_entries:
                            break
                        if sub.is_file():
                            csize += sub.stat().st_size
                            count += 1
            except OSError:
                continue
            total += csize
            children.append((csize, child.name))
    except OSError:
        return total, count, []
    children.sort(key=lambda x: x[0], reverse=True)
    top = [{"name": name, "mb": round(sz / (1024 * 1024), 2)} for sz, name in children[:3] if sz > 0]
    return total, count, top


def inspect_storage_bloat(homes_fn: Callable[[], list[Path]]) -> dict[str, Any]:
    """Inspect disk footprint of Antigravity brain, browser_recordings, and conversations (read-only)."""
    root: Path | None = None
    for cand in homes_fn():
        if cand.is_dir() and ((cand / "brain").is_dir() or (cand / "conversations").is_dir()):
            root = cand
            break
    if root is None:
        return {"found": False, "total_mb": 0.0, "areas": []}

    areas: list[dict[str, Any]] = []
    total_bytes = 0
    for name in ("brain", "browser_recordings", "conversations"):
        sz, cnt, top = _dir_size_and_count(root / name)
        total_bytes += sz
        areas.append({"name": name, "mb": round(sz / (1024 * 1024), 2), "files": cnt, "top": top})
    return {
        "found": True,
        "root": str(root),
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "areas": areas,
    }
