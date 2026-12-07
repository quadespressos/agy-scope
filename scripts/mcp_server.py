"""Stdio MCP server for AGY Scope."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import latency_breakdown as lb  # noqa: E402
import pane_state as ps  # noqa: E402
import quota_collector as qc  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import worker_health as wh  # noqa: E402
import transcript_metrics as tm  # noqa: E402

APP_URI = "ui://agy-scope/viewer.html"
VIEWER_HTML_PATH = Path(__file__).resolve().parent.parent / "ui" / "viewer.html"
_STORAGE_CACHE_TTL_S = 60.0
_storage_cache: tuple[float, dict[str, Any]] | None = None
_HANDOFF_CACHE: dict[tuple[str, int, str], dict[str, Any]] = {}

TOOLS = [
    {
        "name": "open_agy_scope",
        "title": "AGY Scope",
        "description": (
            "Open the interactive AGY Scope side-pane panel showing live context budget, "
            "KV-cache hit rate, session & per-turn USD cost, cache savings, and 1-click clean handoffs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Optional Antigravity conversation UUID."},
                "transcript_path": {"type": "string", "description": "Optional explicit path to transcript.jsonl."},
            },
        },
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "AGY Scope"},
                    {"type": "global", "title": "AGY Scope"},
                ]
            },
        },
    },
    {
        "name": "get_context_health",
        "description": (
            "Inspect live context token count, KV cache hit rate, cache-miss attribution, "
            "tool-ROI thrashing, tool-output bloat / context-rot ratios, inter-turn cache-TTL gaps, "
            "and runaway-loop status from transcript.jsonl."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Antigravity conversation UUID."},
                "transcript_path": {"type": "string", "description": "Optional explicit path to transcript.jsonl."},
            },
        },
    },
    {
        "name": "prepare_clean_handoff",
        "description": (
            "Generate a concise, structured handoff prompt before forced compaction "
            "(128K Flash / 512K Gemini 4 / 200K Claude & GPT) or after a cache-miss streak "
            "so you can continue in a fresh session cleanly."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string", "description": "Antigravity conversation UUID."},
                "transcript_path": {"type": "string", "description": "Optional explicit path to transcript.jsonl."},
                "goal_summary": {"type": "string", "description": "Current objective and next concrete step."},
                "files_touched": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Key file paths modified or under investigation.",
                },
            },
        },
    },
    {
        "name": "get_learned_insights",
        "description": (
            "Return empirical per-model cache-hit rates, uncached token burn, and learned "
            "KV-cache TTL gap thresholds accumulated from local turn history."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_latency_breakdown",
        "description": (
            "Split a conversation's wall time into model thinking, tool time, error/retry and system time, "
            "list HTTP 503 capacity errors per model with time lost to retries, and flag slow tool calls. "
            "Use to diagnose why a run or subagent was slow."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string"},
                "transcript_path": {"type": "string"},
            },
        },
    },
    {
        "name": "get_model_error_rates",
        "description": (
            "Per-model HTTP 503 capacity-error rates (errors per 100 planner steps) computed from local "
            "transcripts, with a recommended lowest-error model for workers. Pass refresh=true to recompute."
        ),
        "inputSchema": {"type": "object", "properties": {"refresh": {"type": "boolean"}}},
    },
    {
        "name": "reset_killed_subagents_ledger",
        "description": "Clear the local killed-subagents ledger. Requires confirm=true; only call when the user explicitly asks.",
        "inputSchema": {"type": "object", "properties": {"confirm": {"type": "boolean"}}},
    },
    {
        "name": "inspect_storage_bloat",
        "description": "Read-only disk usage audit of Antigravity brain, browser_recordings, and conversations directories.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "app_prepare_clean_handoff",
        "description": "UI helper: generate a compact clean session handoff summary for the handoff modal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string"},
                "transcript_path": {"type": "string"},
            },
        },
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
    {
        "name": "app_get_dashboard",
        "description": "UI helper: return live context health, recent turns, USD cost, learned insights, and recent conversations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string"},
                "transcript_path": {"type": "string"},
                "etag": {"type": "string"},
                "include_handoff": {"type": "boolean", "description": "Return clean-handoff markdown instead of the dashboard (fallback when app_prepare_clean_handoff is host-disabled)."},
            },
        },
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
]


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _get_cached_storage_bloat() -> dict[str, Any]:
    global _storage_cache
    now = time.monotonic()
    if _storage_cache is not None and (now - _storage_cache[0]) < _STORAGE_CACHE_TTL_S:
        return _storage_cache[1]
    data = tm.inspect_storage_bloat()
    _storage_cache = (now, data)
    return data


def _validate_transcript_path(raw_path: Any) -> str | None:
    if not raw_path:
        return None
    s = str(raw_path).strip()
    if not s:
        return None
    if "\x00" in s:
        raise ValueError("Invalid transcript_path: null byte in path.")
    raw_p = Path(s).expanduser()
    if raw_p.is_symlink():
        raise ValueError("Invalid transcript_path: symlinks are not allowed.")
    p = raw_p.resolve()
    if p.is_symlink() or p.name != "transcript.jsonl":
        raise ValueError(
            "Invalid transcript_path: must be named transcript.jsonl and reside under Antigravity home."
        )
    allowed_roots: list[Path] = []
    for home in tm.candidate_antigravity_homes():
        try:
            allowed_roots.append(home.expanduser().resolve())
        except Exception:
            pass
    for root in allowed_roots:
        try:
            if p.is_relative_to(root):
                return str(p)
        except ValueError:
            continue
    raise ValueError(
        "Invalid transcript_path: must be named transcript.jsonl and reside under Antigravity home."
    )


def _save_handoff_to_mem(
    *,
    session_id: str,
    project: str,
    goal: str,
    handoff: str,
    files: list[str],
    ctx: int,
    hit: float,
) -> None:
    """Persist app_prepare_clean_handoff summary into antigravity-mem mem.db if present."""
    db_path = tm.resolve_mem_db_path()
    if db_path is None or db_path.is_symlink() or not db_path.is_file():
        return
    safe_goal = tm.redact_secrets(goal)
    safe_handoff = tm.redact_secrets(handoff)
    safe_files = [tm.redact_secrets(str(f)) for f in files if f]
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=0.5)
        content_hash = hashlib.sha256(safe_handoff.encode("utf-8", errors="replace")).hexdigest()[:16]
        existing = conn.execute(
            "SELECT 1 FROM observations WHERE session_id = ? AND content_hash = ? LIMIT 1",
            (session_id, content_hash),
        ).fetchone()
        if existing is not None:
            return
        title = f"Session handoff: {safe_goal[:100]}" if safe_goal else "Session handoff"
        subtitle = f"Context {ctx:,} tokens | Cache {hit}%"
        conn.execute(
            """
            INSERT INTO observations (
                session_id, project, obs_type, title, subtitle, narrative,
                files_json, concepts_json, content_hash, created_at
            ) VALUES (?, ?, 'discovery', ?, ?, ?, ?, '["handoff", "agy-scope"]', ?, ?)
            """,
            (
                session_id,
                project or "default",
                title,
                subtitle,
                safe_handoff,
                json.dumps(safe_files),
                content_hash,
                int(time.time()),
            ),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _compute_etag(args: dict[str, Any]) -> str:
    path = tm.find_transcript_path(
        conversation_id=args.get("conversation_id"),
        transcript_path=args.get("transcript_path"),
        auto_discover=True,
    )
    if path is None:
        return "none"
    try:
        st = path.stat()
        conv_id = path.parents[2].name if len(path.parents) >= 3 else path.name
        db_p = tl.default_db_path()
        db_mtime = db_p.stat().st_mtime_ns if db_p.is_file() else 0
        swarm_sig = "0"
        if len(path.parents) >= 2:
            swarm_dir = path.parents[1] / "swarm"
            members_file = swarm_dir / "members.json"
            if (
                not swarm_dir.is_symlink()
                and not members_file.is_symlink()
                and members_file.is_file()
                and members_file.resolve().is_relative_to(path.parents[1].resolve())
            ):
                try:
                    mst = members_file.stat()
                    _, members = tm.extract_swarm_members_from_transcript(
                        transcript_path=path,
                        conversation_id=args.get("conversation_id") or conv_id,
                    )
                    child_max_mtime = 0
                    child_total_size = 0
                    for cid in members:
                        cpath = tm.find_transcript_path(conversation_id=cid, auto_discover=False)
                        if cpath is not None:
                            try:
                                cst = cpath.stat()
                                if cst.st_mtime_ns > child_max_mtime:
                                    child_max_mtime = cst.st_mtime_ns
                                child_total_size += cst.st_size
                            except OSError:
                                pass
                    swarm_sig = f"{mst.st_mtime_ns}:{mst.st_size}:{len(members)}:{child_max_mtime}:{child_total_size}"
                except OSError:
                    swarm_sig = "merr"
        return f"{st.st_mtime_ns}:{st.st_size}:{conv_id}:{db_mtime}:{swarm_sig}"
    except OSError:
        return "err"


def _build_dashboard_payload(args: dict[str, Any]) -> dict[str, Any]:
    etag = _compute_etag(args)
    if args.get("etag") and args.get("etag") == etag:
        return {"unchanged": True, "etag": etag}
    metrics = tm.analyze_transcript(
        transcript_path=args.get("transcript_path"),
        conversation_id=args.get("conversation_id"),
        auto_discover=True,
    )
    insights = tl.get_learned_insights()
    daily_trends = tl.get_daily_trends(days=7)
    storage = _get_cached_storage_bloat()
    active_session = tm.get_active_session()
    ws_path = (
        args.get("workspace_path")
        or (active_session.get("workspace_path") if active_session else None)
        or os.getcwd()
    )
    rule_bloat = tm.audit_rule_bloat(workspace_path=ws_path)
    conversations = tm.list_recent_conversations(limit=15)
    ls_diagnostics = qc.scan_language_server_log()
    top_context_eaters = tm.compute_top_context_eaters(metrics.get("path")) if metrics.get("found") else []
    return {
        "etag": etag,
        "metrics": metrics,
        "insights": insights,
        "daily_trends": daily_trends,
        "storage": storage,
        "rule_bloat": rule_bloat,
        "conversations": conversations,
        "ls_diagnostics": ls_diagnostics,
        "top_context_eaters": top_context_eaters,
    }


def _handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    validated_tpath = _validate_transcript_path(args.get("transcript_path")) if args.get("transcript_path") else None
    safe_args = {**args, "transcript_path": validated_tpath} if validated_tpath is not None else dict(args)

    if name == "open_agy_scope" and safe_args.get("conversation_id"):
        ps.mark_opened(str(safe_args["conversation_id"]))

    if name == "app_get_dashboard" and safe_args.get("include_handoff"):
        hargs = {k: v for k, v in safe_args.items() if k in ("conversation_id", "transcript_path") and v}
        return _handle_tool_call("prepare_clean_handoff", hargs)

    if name in ("open_agy_scope", "app_get_dashboard"):
        payload = _build_dashboard_payload(safe_args)
        if payload.get("unchanged"):
            return {
                "content": [{"type": "text", "text": "Unchanged"}],
                "structuredContent": payload,
            }
        m = payload["metrics"]
        cost_val = (
            m.get("combined_session_cost_usd", m.get("session_cost_usd", 0.0))
            if tm._safe_int(m.get("subagent_count")) > 0
            else m.get("session_cost_usd", 0.0)
        )
        swarm_cnt = tm._safe_int(m.get("swarm_member_count"))
        swarm_tag = f" | Swarm {swarm_cnt} ({tm._safe_int(m.get('swarm_active_count'))} working)" if swarm_cnt > 0 else ""
        q_mult = float(m.get("quota_reach_multiplier") or 1.0)
        q_tag = f", {q_mult:.1f}x quota" if q_mult >= 1.05 else ""
        summary = (
            f"AGY Scope: {m.get('total_context_tokens', 0):,} tokens | "
            f"Cache {m.get('cache_hit_pct', 0.0)}% | "
            f"Session ${cost_val:.4f} "
            f"(saved ${m.get('session_cache_savings_usd', 0.0):.4f}{q_tag}){swarm_tag}"
            if m.get("found") and m.get("has_planner_data", True)
            else "AGY Scope: No active transcript.jsonl found yet."
        )
        return {
            "content": [{"type": "text", "text": summary}],
            "structuredContent": payload,
        }

    if name == "get_context_health":
        tpath = validated_tpath
        conv_id = safe_args.get("conversation_id")
        metrics = tm.analyze_transcript(
            transcript_path=tpath,
            conversation_id=conv_id,
            auto_discover=not tpath and not conv_id,
        )
        if not metrics.get("found"):
            return {
                "content": [
                    {
                        "type": "text",
                        "text": "transcript.jsonl not found. Pass conversation_id or transcript_path.",
                    }
                ]
            }
        if metrics.get("has_planner_data"):
            try:
                tm.write_pattern_state(metrics)
            except Exception:
                pass
        detail = str(safe_args.get("detail") or "summary").strip().lower()
        if detail == "full":
            text_out = json.dumps(metrics, indent=2, ensure_ascii=True)
        else:
            ctx = int(metrics.get("total_context_tokens") or 0)
            ceil = int(metrics.get("compaction_ceiling") or 200_000)
            pct = round((ctx / max(1, ceil)) * 100.0, 1)
            cache = metrics.get("cache_hit_pct", 0.0)
            cost = float(metrics.get("session_cost_usd") or 0.0)
            saved = float(metrics.get("session_cache_savings_usd") or 0.0)
            model = metrics.get("model") or "unknown"
            alerts = metrics.get("alerts") or []
            lines = [
                f"AGY Scope: {ctx:,} / {ceil:,} tokens ({pct}%) | Cache hit: {cache}% | Model: {model}",
                f"Session cost: ${cost:.4f} (saved ${saved:.4f}) | Turns: {metrics.get('turn_count', 0)}",
            ]
            if alerts:
                lines.append("Alerts:")
                for a in alerts[:5]:
                    lines.append(f"- {a}")
                if len(alerts) > 5:
                    lines.append(f"- (+{len(alerts) - 5} more; pass detail='full' for full JSON)")
            text_out = "\n".join(lines)
        return {
            "content": [{"type": "text", "text": text_out}],
            "structuredContent": metrics,
        }

    if name in ("prepare_clean_handoff", "app_prepare_clean_handoff"):
        tpath = validated_tpath
        conv_id = safe_args.get("conversation_id")
        metrics = tm.analyze_transcript(transcript_path=tpath, conversation_id=conv_id, auto_discover=True)
        extracted = tm.extract_handoff_context(transcript_path=tpath, conversation_id=conv_id)
        if not conv_id and metrics.get("conversation_id"):
            discovered_path = metrics.get("path")
            try:
                discovered_valid = _validate_transcript_path(discovered_path) if discovered_path else tpath
            except ValueError:
                discovered_valid = tpath
            extracted = tm.extract_handoff_context(
                transcript_path=discovered_valid,
                conversation_id=metrics.get("conversation_id"),
            )
        raw_goal = str(safe_args.get("goal_summary") or extracted.get("goal_summary") or "Continue current task cleanly.").strip()
        goal = tm.redact_secrets(raw_goal)
        raw_files = safe_args.get("files_touched") or extracted.get("files_touched") or []
        files = [tm.redact_secrets(str(f)) for f in raw_files if f] if isinstance(raw_files, list) else []
        files_md = "\n".join(f"- `{f}`" for f in files) if files else "- (none listed)"
        ctx = tm._safe_int(metrics.get("total_context_tokens"))
        hit = tm._safe_float(metrics.get("cache_hit_pct"))
        diag_parts: list[str] = []
        cma = metrics.get("cache_miss_attribution") if isinstance(metrics.get("cache_miss_attribution"), dict) else None
        if cma and cma.get("cause") and (cma.get("is_latest_turn") or tm._safe_int(metrics.get("zero_cache_streak")) >= 2):
            diag_parts.append(f"cache miss={cma['cause']}")
        troi = metrics.get("tool_roi_summary") if isinstance(metrics.get("tool_roi_summary"), dict) else None
        if troi and troi.get("thrashing_detected"):
            diag_parts.append("tool thrashing detected")
        crot = metrics.get("context_rot") if isinstance(metrics.get("context_rot"), dict) else None
        if crot and (crot.get("bloat_detected") or tm._safe_float(crot.get("tool_output_ratio_pct")) >= 40.0):
            diag_parts.append(
                f"tool bloat={tm._safe_float(crot.get('tool_output_ratio_pct')):.0f}% "
                f"(rot {tm._safe_float(crot.get('pct')):.0f}%, RULER={crot.get('ruler_risk', 'low')})"
            )
        diag_line = f"- **Diagnostics:** {'; '.join(diag_parts)}\n" if diag_parts else ""
        handoff = tm.redact_secrets(
            "## Clean Session Handoff\n"
            f"- **Previous Context:** {ctx:,} tokens (Cache hit: {hit}%)\n"
            f"{diag_line}"
            f"- **Goal / Next Step:** {goal}\n"
            f"- **Key Files:**\n{files_md}\n\n"
            "Start a new conversation and paste this summary as your first prompt."
        )
        session_id = str(conv_id or metrics.get("conversation_id") or "")
        idem_key = str(safe_args.get("idempotency_key") or goal)
        cache_key = (session_id, ctx, hashlib.sha256(idem_key.encode("utf-8", errors="replace")).hexdigest()[:16])
        cached_handoff = _HANDOFF_CACHE.get(cache_key)
        if cached_handoff is not None:
            return {
                "content": [{"type": "text", "text": cached_handoff["handoff_markdown"]}],
                "structuredContent": {**cached_handoff, "deduplicated": True},
            }
        if name == "app_prepare_clean_handoff":
            active_session = tm.get_active_session()
            ws_path = (active_session.get("workspace_path") if active_session else None) or os.getcwd()
            project = Path(ws_path).name or "default"
            _save_handoff_to_mem(
                session_id=session_id,
                project=project,
                goal=goal,
                handoff=handoff,
                files=files,
                ctx=ctx,
                hit=hit,
            )
        structured = {
            "handoff_markdown": handoff,
            "total_context_tokens": ctx,
            "cache_hit_pct": hit,
            "context_health_summary": metrics.get("context_health_summary"),
            "deduplicated": False,
        }
        _HANDOFF_CACHE[cache_key] = structured
        if len(_HANDOFF_CACHE) > 64:
            _HANDOFF_CACHE.pop(next(iter(_HANDOFF_CACHE)))
        return {
            "content": [{"type": "text", "text": handoff}],
            "structuredContent": structured,
        }

    if name == "get_learned_insights":
        insights = tl.get_learned_insights()
        return {"content": [{"type": "text", "text": json.dumps(insights, indent=2, ensure_ascii=True)}]}

    if name == "get_latency_breakdown":
        lpath = tm.find_transcript_path(
            conversation_id=safe_args.get("conversation_id"),
            transcript_path=validated_tpath,
            auto_discover=True,
        )
        if lpath is None:
            return {"content": [{"type": "text", "text": "No transcript.jsonl found."}]}
        lnodes = lb.load_nodes(lpath)
        result = lb.analyze_latency(lnodes)
        result["slow_tool_calls"] = lb.slow_tool_calls(lnodes)
        return {
            "content": [{"type": "text", "text": lb.format_report(result)}],
            "structuredContent": result,
        }

    if name == "get_model_error_rates":
        home = wh._antigravity_home()
        if home is None:
            return {"content": [{"type": "text", "text": "No Antigravity brain directory found."}]}
        rates, stale = wh.load_rates(home)
        if safe_args.get("refresh") or not rates or stale:
            rates = wh.refresh_rates()
        payload = {"rates": rates, "recommended": wh.recommend_model(rates)}
        return {
            "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=True)}],
            "structuredContent": payload,
        }

    if name == "reset_killed_subagents_ledger":
        if safe_args.get("confirm") is not True:
            return {"content": [{"type": "text", "text": "Refused: pass confirm=true (user must explicitly request clearing the ledger)."}]}
        p = tm._ledger_path()
        try:
            if p.exists():
                p.unlink()
        except OSError as exc:
            return {"content": [{"type": "text", "text": f"Failed to clear killed-subagents ledger: {exc}"}]}
        return {"content": [{"type": "text", "text": "Cleared killed-subagents ledger."}]}

    if name == "inspect_storage_bloat":
        storage = tm.inspect_storage_bloat()
        return {
            "content": [{"type": "text", "text": json.dumps(storage, indent=2, ensure_ascii=True)}],
            "structuredContent": storage,
        }

    raise ValueError(f"Unknown tool: {name}")


def main() -> int:
    try:
        import server_stamp

        server_stamp.write_stamp()
    except Exception:
        pass
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except Exception:
            continue
        if not isinstance(req, dict):
            continue
        req_id = req.get("id")
        method = req.get("method")
        if req_id is None:
            continue
        raw_params = req.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: expected object"},
                }
            )
            continue
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "agy-scope", "version": "0.2.0"},
                    "instructions": (
                        "AGY Scope monitors live context window usage, KV-cache hit rates, "
                        "inter-turn idle gaps, runaway tool loops, and estimated USD cost. "
                        "Use open_agy_scope to open the side-pane dashboard, get_context_health to inspect "
                        "metrics inline, and prepare_clean_handoff before forced compaction."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name:
                    _send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32602, "message": "Invalid params: missing tool name"},
                        }
                    )
                    continue
                raw_args = params.get("arguments")
                if raw_args is None:
                    tool_args: dict[str, Any] = {}
                elif isinstance(raw_args, dict):
                    tool_args = raw_args
                else:
                    _send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32602, "message": "Invalid params: arguments must be an object"},
                        }
                    )
                    continue
                result = _handle_tool_call(tool_name, tool_args)
            elif method == "resources/list":
                result = {
                    "resources": [
                        {
                            "uri": APP_URI,
                            "name": "AGY Scope",
                            "mimeType": "text/html;profile=mcp-app",
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                }
            elif method == "resources/read":
                uri = params.get("uri")
                if uri != APP_URI:
                    raise ValueError(f"Unknown resource URI: {uri}")
                html = VIEWER_HTML_PATH.read_text(encoding="utf-8")
                result = {
                    "contents": [
                        {
                            "uri": APP_URI,
                            "mimeType": "text/html;profile=mcp-app",
                            "text": html,
                            "_meta": {"ui": {"prefersBorder": False}},
                        }
                    ]
                }
            else:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not found: {method}"},
                    }
                )
                continue
            _send({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
