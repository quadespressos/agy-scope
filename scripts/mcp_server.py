"""Stdio MCP server for AGY Scope."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import sqlite3
import sys
import tempfile
import threading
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
_MODEL_RATES_REFRESH_COOLDOWN_S = 60.0
_MODEL_RATES_MAX_FILES = 150
_last_rates_refresh: float = float("-inf")
_SUBAGENT_IDS_CACHE: dict[tuple[str, int, int, str], list[str]] = {}
_SWARM_MEMBERS_CACHE: dict[tuple[str, int, int, str], dict[str, Any]] = {}
_HANDOFF_CACHE: dict[tuple[str, int, str], dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
_PREFS_LOCK = threading.Lock()
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
_STRING_ARGS = (
    "conversation_id",
    "transcript_path",
    "goal_summary",
    "etag",
    "idempotency_key",
    "detail",
    "workspace_path",
    "user_note",
)
_BOOL_ARGS = ("include_subagents", "refresh", "confirm", "include_handoff")
_MAX_STRING_ARG_LEN = 16_384
# JSON-RPC error codes (MCP uses -32002 for an unknown resource URI).
_ERR_PARSE = -32700
_ERR_INVALID_REQUEST = -32600
_ERR_METHOD_NOT_FOUND = -32601
_ERR_INVALID_PARAMS = -32602
_ERR_INTERNAL = -32603
_ERR_RESOURCE_NOT_FOUND = -32002
# Stream the JSON-RPC responses go to while main() runs; sys.stdout is redirected to stderr meanwhile
# so a stray print() in any imported module can never corrupt the protocol stream.
_PROTOCOL_OUT: Any = None


class ToolArgumentError(ValueError):
    """Invalid tool arguments; surfaced as an isError tool result."""


class UnknownToolError(KeyError):
    """Tool name not in TOOLS; surfaced as JSON-RPC -32602."""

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
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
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
                "detail": {"type": "string", "enum": ["summary", "full"], "description": "Response verbosity: 'summary' (compact) or 'full'."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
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
                "detail": {"type": "string", "enum": ["summary", "full"], "description": "Response verbosity: 'summary' (compact) or 'full'."},
                "goal_summary": {"type": "string", "description": "Current objective and next concrete step."},
                "files_touched": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Key file paths modified or under investigation.",
                },
                "idempotency_key": {"type": "string", "description": "Optional deduplication key for repeated calls."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_learned_insights",
        "description": (
            "Return empirical per-model cache-hit rates, uncached token burn, and learned "
            "KV-cache TTL gap thresholds accumulated from local turn history."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_weekly_report",
        "description": (
            "Generate a local usage report over the last N days (default 7) with sessions, turns, "
            "cache-hit rate, estimated spend, cache savings, per-model breakdown, top sessions, and "
            "period-over-period deltas."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 90,
                    "description": "Lookback window in days (1-90, default 7).",
                },
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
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
                "include_subagents": {"type": "boolean", "description": "Include child subagent capacity errors."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "get_model_error_rates",
        "description": (
            "Per-model HTTP 503 capacity-error rates (errors per 100 planner steps) computed from local "
            "transcripts, with a recommended lowest-error model for workers. Pass refresh=true to recompute."
        ),
        "inputSchema": {"type": "object", "properties": {"refresh": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "reset_killed_subagents_ledger",
        "description": "Clear the local killed-subagents ledger. Requires confirm=true; only call when the user explicitly asks.",
        "inputSchema": {"type": "object", "properties": {"confirm": {"type": "boolean"}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
    },
    {
        "name": "inspect_storage_bloat",
        "description": "Read-only disk usage audit of Antigravity brain, browser_recordings, and conversations directories.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "app_prepare_clean_handoff",
        "description": "UI helper: generate a compact clean session handoff summary for the handoff modal.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string"},
                "transcript_path": {"type": "string"},
                "goal_summary": {"type": "string"},
                "files_touched": {"type": "array", "items": {"type": "string"}},
                "idempotency_key": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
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
                "workspace_path": {"type": "string"},
                "etag": {"type": "string"},
                "include_handoff": {"type": "boolean", "description": "Return clean-handoff markdown instead of the dashboard (fallback when app_prepare_clean_handoff is host-disabled)."},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
    {
        "name": "app_get_diagnostics",
        "description": "UI helper: build a sanitized diagnostic bundle and pre-filled GitHub Issue URL with recent scrubbed errors.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conversation_id": {"type": "string"},
                "transcript_path": {"type": "string"},
                "user_note": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
    {
        "name": "app_get_ui_prefs",
        "description": "UI helper: load persisted AGY Scope panel preferences (theme, scope, view mode).",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
    {
        "name": "app_set_ui_prefs",
        "description": "UI helper: persist AGY Scope panel preferences (theme, scope, view mode).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prefs": {"type": "object", "description": "Preference key/value pairs to merge."}
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "_meta": {"ui": {"resourceUri": APP_URI, "visibility": ["app"]}},
    },
]


def json_safe(obj: Any) -> Any:
    """Replace non-finite floats (NaN/Infinity) with None; json.dumps would emit invalid JSON for them."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    return obj


def dumps_strict(obj: Any) -> str:
    """Spec-valid JSON (never NaN/Infinity tokens), ASCII-only."""
    try:
        return json.dumps(obj, ensure_ascii=True, allow_nan=False)
    except ValueError:
        return json.dumps(json_safe(obj), ensure_ascii=True, allow_nan=False)


def _send(payload: Any) -> None:
    out = _PROTOCOL_OUT if _PROTOCOL_OUT is not None else sys.stdout
    out.write(dumps_strict(payload) + "\n")
    out.flush()


_INFLIGHT: dict[str, tuple[threading.Event, list[Any]]] = {}
_INFLIGHT_LOCK = threading.Lock()


def _single_flight(key: str, fn: Any) -> Any:
    """Coalesce concurrent identical computations: one leader runs fn(), followers wait for its result.

    Concurrent filesystem scans in threads convoy on the GIL (4 parallel storage scans took ~40x one scan),
    so sidecar polls + MCP calls arriving together must share one computation instead of racing.
    """
    with _INFLIGHT_LOCK:
        slot = _INFLIGHT.get(key)
        leader = slot is None
        if slot is None:
            slot = (threading.Event(), [])
            _INFLIGHT[key] = slot
    event, box = slot
    if not leader:
        event.wait()
        if box and box[0] == "ok":
            return box[1]
        if box and box[0] == "err":
            raise box[1]
        return fn()
    try:
        res = fn()
        box[:] = ["ok", res]
        return res
    except BaseException as exc:
        box[:] = ["err", exc]
        raise
    finally:
        with _INFLIGHT_LOCK:
            _INFLIGHT.pop(key, None)
        event.set()


def _ui_prefs_path() -> Path:
    plugin_data = os.environ.get("PLUGIN_DATA")
    base = Path(plugin_data).expanduser() if plugin_data else (Path.home() / ".gemini" / "agy-scope")
    return base / "ui_prefs.json"


def _load_ui_prefs() -> dict[str, Any]:
    p = _ui_prefs_path()
    try:
        if p.is_symlink() or not p.is_file():
            return {}
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_ui_prefs(updates: dict[str, Any]) -> dict[str, Any]:
    p = _ui_prefs_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_symlink():
        raise ValueError("Refusing to write ui_prefs.json through symlink.")
    with _PREFS_LOCK:
        import subagent_ledger as _sl

        with _sl.file_lock(str(p) + ".lock"):
            current = _load_ui_prefs()
            for k, v in updates.items():
                if isinstance(k, str) and len(k) <= 64 and isinstance(v, (str, int, float, bool, type(None))):
                    current[k] = v
            fd, tmp_name = tempfile.mkstemp(prefix="ui_prefs_", suffix=".tmp", dir=str(p.parent))
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(current, ensure_ascii=True))
                _sl.replace_with_retry(tmp_name, p)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            return current


def _load_token_saver_summary() -> dict[str, Any] | None:
    env_p = os.environ.get("AGY_TOKEN_SAVER_METRICS")
    cand = Path(env_p).expanduser() if env_p else (Path.home() / ".gemini" / "config" / "plugins" / "antigravity-token-saver" / "metrics.jsonl")
    if cand.is_symlink() or not cand.is_file():
        return None
    runs = 0
    tokens_saved = 0
    try:
        with cand.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= 2000:
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    runs += 1
                    tokens_saved += tm._safe_int(rec.get("tokens_saved") or rec.get("estimated_tokens_saved"))
    except OSError:
        return None
    return {"runs": runs, "tokens_saved": tokens_saved} if runs > 0 else None


def _load_measured_tool_timings(conversation_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    for home in tm.candidate_antigravity_homes():
        cand = home / "tool_timings.jsonl"
        if cand.is_dir() or cand.is_symlink() or not cand.is_file():
            continue
        out: list[dict[str, Any]] = []
        try:
            for line in cand.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if conversation_id and rec.get("conv_id") and rec.get("conv_id") != conversation_id:
                    continue
                out.append(rec)
        except OSError:
            continue
        if out:
            return out[-limit:]
    return []


def _get_cached_storage_bloat() -> dict[str, Any]:
    def _fresh() -> dict[str, Any] | None:
        with _CACHE_LOCK:
            if _storage_cache is not None and (time.monotonic() - _storage_cache[0]) < _STORAGE_CACHE_TTL_S:
                return _storage_cache[1]
        return None

    def _compute() -> dict[str, Any]:
        global _storage_cache
        hit = _fresh()
        if hit is not None:
            return hit
        data = tm.inspect_storage_bloat()
        with _CACHE_LOCK:
            _storage_cache = (time.monotonic(), data)
        return data

    hit = _fresh()
    if hit is not None:
        return hit
    return _single_flight("storage_bloat", _compute)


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


def _first_file_sig(rel_paths: tuple[str, ...], *, bucket_s: int = 0) -> str:
    for root in tm.candidate_antigravity_homes():
        for rel in rel_paths:
            cand = root / rel
            try:
                if cand.is_file() and not cand.is_symlink():
                    st = cand.stat()
                    if bucket_s > 0:
                        return f"{int(st.st_mtime // bucket_s)}:{st.st_size // 16384}"
                    return f"{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                continue
    return "0"


_TELEMETRY_REPORT_CACHE: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = {}


def _telemetry_db_sig() -> tuple[str, str]:
    db_p = tl.default_db_path()
    db_wal = Path(f"{db_p}-wal")
    db_main_mtime = db_p.stat().st_mtime_ns if db_p.is_file() else 0
    db_wal_sig = f"{db_wal.stat().st_mtime_ns}:{db_wal.stat().st_size}" if db_wal.is_file() else "0"
    return str(db_p), f"{db_main_mtime}:{db_wal_sig}"


def _get_cached_telemetry_reports() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    db_key, db_sig = _telemetry_db_sig()
    cache_key = f"{db_key}:{db_sig}"
    with _CACHE_LOCK:
        hit = _TELEMETRY_REPORT_CACHE.get(cache_key)
    if hit is not None:
        return hit

    def _compute() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        with _CACHE_LOCK:
            again = _TELEMETRY_REPORT_CACHE.get(cache_key)
        if again is not None:
            return again
        insights = tl.get_learned_insights()
        daily_trends = tl.get_daily_trends(days=7)
        weekly_report = tl.get_weekly_report(days=7)
        res = (insights, daily_trends, weekly_report)
        with _CACHE_LOCK:
            if len(_TELEMETRY_REPORT_CACHE) > 8:
                _TELEMETRY_REPORT_CACHE.clear()
            _TELEMETRY_REPORT_CACHE[cache_key] = res
        return res

    return _single_flight(f"telemetry:{cache_key}", _compute)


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
        _, db_mtime = _telemetry_db_sig()
        swarm_sig = "0"
        m_sig = "0"
        members: dict[str, Any] = {}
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
                    m_sig = f"{mst.st_mtime_ns}:{mst.st_size}"
                    mem_cache_key = (str(path), st.st_mtime_ns, st.st_size, m_sig)
                    with _CACHE_LOCK:
                        cached_members = _SWARM_MEMBERS_CACHE.get(mem_cache_key)
                    if cached_members is None:
                        _, members = tm.extract_swarm_members_from_transcript(
                            transcript_path=path,
                            conversation_id=args.get("conversation_id") or conv_id,
                        )
                        with _CACHE_LOCK:
                            _SWARM_MEMBERS_CACHE[mem_cache_key] = members
                            if len(_SWARM_MEMBERS_CACHE) > 64:
                                _SWARM_MEMBERS_CACHE.pop(next(iter(_SWARM_MEMBERS_CACHE)))
                    else:
                        members = cached_members
                except OSError:
                    m_sig = "merr"
        sub_cache_key = (str(path), st.st_mtime_ns, st.st_size, m_sig)
        with _CACHE_LOCK:
            child_ids = _SUBAGENT_IDS_CACHE.get(sub_cache_key)
        if child_ids is None:
            child_ids = tm.extract_subagent_ids_from_transcript(
                transcript_path=path,
                conversation_id=args.get("conversation_id") or conv_id,
                max_nodes=4000,
                swarm_members=members,
            )[:24]
            with _CACHE_LOCK:
                _SUBAGENT_IDS_CACHE[sub_cache_key] = child_ids
                if len(_SUBAGENT_IDS_CACHE) > 64:
                    _SUBAGENT_IDS_CACHE.pop(next(iter(_SUBAGENT_IDS_CACHE)))
        if members or child_ids or m_sig != "0":
            child_max_mtime = 0
            child_total_size = 0
            for cid in child_ids:
                cpath = tm.find_transcript_path(conversation_id=cid, auto_discover=False)
                if cpath is not None:
                    try:
                        cst = cpath.stat()
                        if cst.st_mtime_ns > child_max_mtime:
                            child_max_mtime = cst.st_mtime_ns
                        child_total_size += cst.st_size
                    except OSError:
                        pass
            swarm_sig = f"{m_sig}:{len(child_ids)}:{child_max_mtime}:{child_total_size}"
        quota_sig = _first_file_sig((qc.QUOTA_SNAPSHOTS_FILENAME,))
        active_sig = _first_file_sig(("agy_scope_active_session.json",))
        ls_log_sig = _first_file_sig(
            ("language_server.log", "logs/language_server.log", "daemon/language_server.log"),
            bucket_s=30,
        )
        return f"{st.st_mtime_ns}:{st.st_size}:{conv_id}:{db_mtime}:{swarm_sig}:{quota_sig}:{active_sig}:{ls_log_sig}"
    except OSError:
        return "err"


def _plugin_version() -> str:
    import update_check

    return update_check.installed_version()


def _plugin_update_info() -> dict[str, Any]:
    """Installed version plus cached update status for the dashboard (local reads only, no network)."""
    try:
        import update_check

        status = update_check.cached_status() or {}
        return {
            "version": update_check.installed_version(),
            "latest": status.get("latest"),
            "update_available": bool(status.get("update_available")),
            "notice": update_check.update_notice(),
        }
    except Exception:
        return {"version": None, "latest": None, "update_available": False, "notice": None}


def _build_dashboard_payload(args: dict[str, Any]) -> dict[str, Any]:
    """Coalesces concurrent identical dashboard builds; each caller still gets its own etag check."""
    key_args = {k: args.get(k) for k in ("conversation_id", "transcript_path", "workspace_path")}
    key = "dashboard:" + json.dumps(key_args, sort_keys=True, default=str)
    client_etag = args.get("etag")
    payload = _single_flight(key, lambda: _build_dashboard_payload_uncoalesced({**key_args, "etag": client_etag}))
    if client_etag and payload.get("etag") == client_etag:
        return {"unchanged": True, "etag": client_etag}
    if payload.get("unchanged"):
        # Leader short-circuited on its etag but this caller's etag differs: build for real.
        return _build_dashboard_payload_uncoalesced({**key_args, "etag": client_etag})
    return payload


def _build_dashboard_payload_uncoalesced(args: dict[str, Any]) -> dict[str, Any]:
    try:
        poll_interval = 2.0 if not args.get("etag") else 15.0
        qc.poll_and_record_quota(min_poll_interval_s=poll_interval, timeout_s=0.4)
    except Exception:
        pass
    etag = _compute_etag(args)
    if args.get("etag") and args.get("etag") == etag:
        return {"unchanged": True, "etag": etag}
    metrics = tm.analyze_transcript(
        transcript_path=args.get("transcript_path"),
        conversation_id=args.get("conversation_id"),
        auto_discover=True,
    )
    insights, daily_trends, weekly_report = _get_cached_telemetry_reports()
    storage = _get_cached_storage_bloat()
    conversations = tm.list_recent_conversations(limit=15)
    active_session = None
    if not args.get("workspace_path"):
        active_session = tm._read_active_session_file()
    ws_path = (
        args.get("workspace_path")
        or (active_session.get("workspace_path") if active_session else None)
        or os.getcwd()
    )
    rule_bloat = tm.audit_rule_bloat(workspace_path=ws_path)
    ls_diagnostics = qc.scan_language_server_log()
    top_context_eaters = tm.compute_top_context_eaters(metrics.get("path")) if metrics.get("found") else []
    token_saver = _load_token_saver_summary()
    # Keep the etag signed *before* the build: re-signing here could pair a newer transcript's etag with
    # older metrics and pin the client to stale data. The cost is one extra rebuild on the next poll.
    return {
        "etag": etag,
        "metrics": metrics,
        "insights": insights,
        "daily_trends": daily_trends,
        "weekly_report": weekly_report,
        "storage": storage,
        "rule_bloat": rule_bloat,
        "conversations": conversations,
        "ls_diagnostics": ls_diagnostics,
        "top_context_eaters": top_context_eaters,
        "token_saver": token_saver,
        "plugin": _plugin_update_info(),
    }


def _validate_tool_args(args: dict[str, Any]) -> None:
    for key in _STRING_ARGS:
        val = args.get(key)
        if val is None:
            continue
        if not isinstance(val, str):
            raise ToolArgumentError(f"Invalid {key}: expected a string.")
        if len(val) > _MAX_STRING_ARG_LEN:
            raise ToolArgumentError(f"Invalid {key}: too long.")
    conv_id = args.get("conversation_id")
    if conv_id and not tm._VALID_CONV_ID_RE.match(conv_id):
        raise ToolArgumentError("Invalid conversation_id: expected an Antigravity conversation UUID.")
    files = args.get("files_touched")
    if files is not None and (
        not isinstance(files, list) or len(files) > 500 or not all(isinstance(f, str) for f in files)
    ):
        raise ToolArgumentError("Invalid files_touched: expected a list of strings.")
    prefs = args.get("prefs")
    if prefs is not None and not isinstance(prefs, dict):
        raise ToolArgumentError("Invalid prefs: expected an object.")
    for key in _BOOL_ARGS:
        val = args.get(key)
        if val is not None and not isinstance(val, bool):
            # A string like "false" is truthy; never silently flip a boolean flag.
            raise ToolArgumentError(f"Invalid {key}: expected a boolean.")
    days = args.get("days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int)):
        raise ToolArgumentError("Invalid days: expected an integer between 1 and 90.")


def _clean_file_entry(raw: Any) -> str:
    """Normalize a handoff file path: transcripts often keep tool args JSON-encoded, i.e. wrapped in quotes."""
    s = str(raw or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'`":
        s = s[1:-1].strip()
    return s


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


_TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


def call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """MCP tools/call entry point: unknown tools raise UnknownToolError; failures become isError results."""
    if name not in _TOOL_NAMES:
        raise UnknownToolError(name)
    try:
        _validate_tool_args(args)
        return _handle_tool_call(name, args)
    except Exception as exc:  # noqa: BLE001 - tool failures are reported in-band per MCP spec
        try:
            import diagnostics as _diag

            _diag.record_error(f"mcp:{name}", exc)
        except Exception:
            pass
        return _tool_error(f"{name} failed: {exc}")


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
        files = []
        for f in raw_files if isinstance(raw_files, list) else []:
            cleaned = tm.redact_secrets(_clean_file_entry(f))
            if cleaned and cleaned not in files:
                files.append(cleaned)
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
        # An explicit idempotency_key replays the first result; otherwise dedupe on the rendered content so a
        # repeat call with different files_touched / diagnostics never returns a stale handoff.
        explicit_idem = safe_args.get("idempotency_key")
        idem_key = f"idem:{explicit_idem}" if explicit_idem else f"content:{handoff}"
        cache_key = (session_id, ctx, hashlib.sha256(idem_key.encode("utf-8", errors="replace")).hexdigest()[:16])
        with _CACHE_LOCK:
            cached_handoff = _HANDOFF_CACHE.get(cache_key)
        if cached_handoff is not None:
            return {
                "content": [{"type": "text", "text": cached_handoff["handoff_markdown"]}],
                "structuredContent": {**cached_handoff, "deduplicated": True},
            }
        if name == "app_prepare_clean_handoff":
            active_session = tm._read_active_session_file()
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
        with _CACHE_LOCK:
            _HANDOFF_CACHE[cache_key] = structured
            if len(_HANDOFF_CACHE) > 64:
                _HANDOFF_CACHE.pop(next(iter(_HANDOFF_CACHE)))
        return {
            "content": [{"type": "text", "text": handoff}],
            "structuredContent": structured,
        }

    if name == "app_get_diagnostics":
        import diagnostics as _diag

        conv_id = safe_args.get("conversation_id")
        t_path = safe_args.get("transcript_path")
        user_note = str(safe_args.get("user_note") or "")
        metrics = None
        if conv_id or t_path:
            try:
                metrics = tm.analyze_transcript(
                    transcript_path=t_path,
                    conversation_id=conv_id,
                    include_subagents=False,
                    include_quota=False,
                )
            except Exception as exc:
                _diag.record_error("mcp:app_get_diagnostics", exc)
        bundle = _diag.build_diagnostic_bundle(metrics, user_note=user_note)
        return {
            "content": [{"type": "text", "text": bundle["markdown"]}],
            "structuredContent": bundle,
        }

    if name == "get_learned_insights":
        insights = tl.get_learned_insights()
        ts_savings = _load_token_saver_summary()
        if ts_savings:
            insights["token_saver"] = ts_savings
        return {"content": [{"type": "text", "text": json.dumps(insights, indent=2, ensure_ascii=True)}]}

    if name == "get_weekly_report":
        raw_days = safe_args.get("days", 7)
        if isinstance(raw_days, bool) or not isinstance(raw_days, int):
            raise ToolArgumentError("Invalid days: expected an integer between 1 and 90.")
        report = tl.get_weekly_report(days=raw_days)
        return {
            "content": [{"type": "text", "text": report["markdown"]}],
            "structuredContent": report,
        }

    if name == "app_get_ui_prefs":
        prefs = _load_ui_prefs()
        return {"content": [{"type": "text", "text": "OK"}], "structuredContent": {"prefs": prefs}}

    if name == "app_set_ui_prefs":
        raw_prefs = safe_args.get("prefs")
        prefs = _save_ui_prefs(raw_prefs if isinstance(raw_prefs, dict) else {})
        return {"content": [{"type": "text", "text": "OK"}], "structuredContent": {"prefs": prefs}}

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
        measured = _load_measured_tool_timings(safe_args.get("conversation_id"))
        if measured:
            result["measured_tool_timings"] = measured
        if safe_args.get("include_subagents", True):
            child_ids = tm.extract_subagent_ids_from_transcript(
                transcript_path=lpath,
                conversation_id=safe_args.get("conversation_id"),
                max_nodes=4000,
            )[:24]
            if child_ids:
                sub_cap: dict[str, int] = {}
                sub_retry: dict[str, int] = {}
                sub_wall_s = 0
                sub_retry_s = 0
                sub_count = 0
                for cid in child_ids:
                    cpath = tm.find_transcript_path(conversation_id=cid, auto_discover=False)
                    if cpath is None:
                        continue
                    c_res = lb.analyze_latency(lb.load_nodes(cpath))
                    sub_count += 1
                    sub_wall_s += int(c_res.get("wall_s") or 0)
                    c_secs = c_res.get("seconds_by_category") or {}
                    sub_retry_s += int(c_secs.get("error_retry") or 0)
                    for m, cnt in (c_res.get("capacity_errors_by_model") or {}).items():
                        sub_cap[m] = sub_cap.get(m, 0) + int(cnt)
                    for m, sec in (c_res.get("error_retry_s_by_model") or {}).items():
                        sub_retry[m] = sub_retry.get(m, 0) + int(sec)
                result["subagent_latency_summary"] = {
                    "subagent_count": sub_count,
                    "wall_s": sub_wall_s,
                    "error_retry_s": sub_retry_s,
                }
                if sub_cap:
                    result["subagent_capacity_errors_by_model"] = sub_cap
                    result["subagent_error_retry_s_by_model"] = sub_retry
        return {
            "content": [{"type": "text", "text": lb.format_report(result)}],
            "structuredContent": result,
        }

    if name == "get_model_error_rates":
        global _last_rates_refresh
        home = wh._antigravity_home()
        if home is None:
            return {"content": [{"type": "text", "text": "No Antigravity brain directory found."}]}
        rates, stale = wh.load_rates(home)
        now_mono = time.monotonic()
        wants_refresh = bool(safe_args.get("refresh"))
        with _CACHE_LOCK:
            can_refresh = (now_mono - _last_rates_refresh) >= _MODEL_RATES_REFRESH_COOLDOWN_S
            if (stale or wants_refresh) and can_refresh:
                _last_rates_refresh = now_mono
                do_refresh = True
            else:
                do_refresh = False
        # Cooldown always applies: an empty-but-fresh cache ({} rates, recent computed_at) is valid,
        # and a missing/stale cache must not trigger a 150-transcript rescan on every call.
        if do_refresh:
            rates = wh.refresh_rates(max_files=_MODEL_RATES_MAX_FILES)
        payload = {"rates": rates, "recommended": wh.recommend_model(rates)}
        return {
            "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=True)}],
            "structuredContent": payload,
        }

    if name == "reset_killed_subagents_ledger":
        if safe_args.get("confirm") is not True:
            return _tool_error("Refused: pass confirm=true (user must explicitly request clearing the ledger).")
        p = tm._ledger_path()
        try:
            import subagent_ledger as _sl

            with _sl.file_lock(str(p) + ".lock"):
                if p.exists():
                    p.unlink()
            with _CACHE_LOCK:
                _SUBAGENT_IDS_CACHE.clear()
        except OSError as exc:
            return _tool_error(f"Failed to clear killed-subagents ledger: {exc}")
        return {"content": [{"type": "text", "text": "Cleared killed-subagents ledger."}]}

    if name == "inspect_storage_bloat":
        storage = _get_cached_storage_bloat()
        return {
            "content": [{"type": "text", "text": json.dumps(storage, indent=2, ensure_ascii=True)}],
            "structuredContent": storage,
        }

    raise ValueError(f"Unknown tool: {name}")


def negotiate_protocol_version(requested: Any) -> str:
    """Echo the client's protocolVersion only if supported; otherwise offer our latest."""
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return LATEST_PROTOCOL_VERSION


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _valid_request_id(req_id: Any) -> bool:
    if isinstance(req_id, bool):
        return False
    if isinstance(req_id, float):
        return math.isfinite(req_id)
    return isinstance(req_id, (str, int))


def _dispatch(method: str, params: dict[str, Any]) -> Any:
    """Return a result object, or raise _RpcError for protocol-level failures."""
    if method == "initialize":
        return {
            "protocolVersion": negotiate_protocol_version(params.get("protocolVersion")),
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "agy-scope", "version": _plugin_version()},
            "instructions": (
                "AGY Scope monitors live context window usage, KV-cache hit rates, "
                "inter-turn idle gaps, runaway tool loops, and estimated USD cost. "
                "Use open_agy_scope to open the side-pane dashboard, get_context_health to inspect "
                "metrics inline, and prepare_clean_handoff before forced compaction."
            ),
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name:
            raise _RpcError(_ERR_INVALID_PARAMS, "Invalid params: missing tool name")
        raw_args = params.get("arguments")
        if raw_args is None:
            tool_args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            raise _RpcError(_ERR_INVALID_PARAMS, "Invalid params: arguments must be an object")
        try:
            return call_tool(tool_name, tool_args)
        except UnknownToolError:
            raise _RpcError(_ERR_INVALID_PARAMS, f"Unknown tool: {tool_name[:128]}") from None
    if method == "resources/list":
        return {
            "resources": [
                {
                    "uri": APP_URI,
                    "name": "AGY Scope",
                    "mimeType": "text/html;profile=mcp-app",
                    "_meta": {"ui": {"prefersBorder": False}},
                }
            ]
        }
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        uri = params.get("uri")
        if uri != APP_URI:
            raise _RpcError(_ERR_RESOURCE_NOT_FOUND, f"Resource not found: {str(uri)[:256]}")
        override_html = os.environ.get("AGY_SCOPE_APP_HTML")
        html_path = Path(override_html).expanduser() if override_html else VIEWER_HTML_PATH
        html = html_path.read_text(encoding="utf-8")
        return {
            "contents": [
                {
                    "uri": APP_URI,
                    "mimeType": "text/html;profile=mcp-app",
                    "text": html,
                    "_meta": {"ui": {"prefersBorder": False}},
                }
            ]
        }
    raise _RpcError(_ERR_METHOD_NOT_FOUND, f"Method not found: {method[:128]}")


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def handle_message(req: Any) -> dict[str, Any] | None:
    """Handle one decoded JSON-RPC message; returns the response, or None for notifications."""
    if not isinstance(req, dict):
        return _rpc_error(None, _ERR_INVALID_REQUEST, "Invalid Request")
    req_id = req.get("id")
    method = req.get("method")
    if req_id is None:
        # Notification (or id-less request): never answered.
        return None
    if not _valid_request_id(req_id):
        return _rpc_error(None, _ERR_INVALID_REQUEST, "Invalid Request: id must be a string or number")
    if not isinstance(method, str) or not method:
        return _rpc_error(req_id, _ERR_INVALID_REQUEST, "Invalid Request: method must be a non-empty string")
    raw_params = req.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _rpc_error(req_id, _ERR_INVALID_PARAMS, "Invalid params: expected object")
    try:
        result = _dispatch(method, params)
    except _RpcError as exc:
        return _rpc_error(req_id, exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001 - never let one request kill the server
        return _rpc_error(req_id, _ERR_INTERNAL, f"Internal error: {exc}"[:2000])
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _handle_line(raw: str) -> Any:
    try:
        req = json.loads(raw)
    except Exception:  # JSONDecodeError, RecursionError on absurd nesting, ...
        return _rpc_error(None, _ERR_PARSE, "Parse error")
    if isinstance(req, list):
        # JSON-RPC batch (MCP 2025-03-26); later revisions dropped batching but answering is harmless.
        if not req:
            return _rpc_error(None, _ERR_INVALID_REQUEST, "Invalid Request")
        responses = [r for r in (handle_message(item) for item in req[:256]) if r is not None]
        return responses or None
    return handle_message(req)


def main() -> int:
    global _PROTOCOL_OUT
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
    _PROTOCOL_OUT = sys.stdout
    try:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            with contextlib.redirect_stdout(sys.stderr):
                response = _handle_line(raw)
            if response is not None:
                _send(response)
    finally:
        _PROTOCOL_OUT = None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
