"""Lifecycle hook runner for AGY Scope.

Enforces UTF-8/ASCII-safe JSON stdout (prevents cp949 hangs on Windows) and
never returns decision=allow from PreToolUse.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pane_state as ps  # noqa: E402
import server_stamp as ss  # noqa: E402
import storage_and_bloat as sb
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402

_DAEMON_CMD_RE = re.compile(
    r"\b(npm\s+run\s+dev|pnpm\s+dev|yarn\s+dev|bun\s+(?:run\s+)?dev|"
    r"next\s+dev|vite(?:\s|$)|astro\s+dev|nuxt\s+dev|turbo\s+dev|"
    r"uvicorn\b|gunicorn\b|fastapi\s+dev|flask\s+run|python3?\s+-m\s+http\.server|"
    r"nodemon\b|cargo\s+watch|go\s+run\b|redis-server\b|supabase\s+start|"
    r"docker(?:\s+compose|-compose)\s+up|ngrok\b|cloudflared\b|"
    r"tail\s+-f|(?:webpack|tsc|pytest|vitest|jest)\b.*--watch)\b",
    re.IGNORECASE,
)

_EDIT_TOOLS = {
    "write_to_file",
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
}
_READ_TOOLS = {"read_file", "view_file"}
_PLAN_MODE_TOOLS = {"enter_plan_mode", "exit_plan_mode"}
_NOISY_CMD_RE = re.compile(r"\b(pytest|vitest|jest|tsc|npm\s+test|git\s+log)\b", re.IGNORECASE)
_PIPE_FILTER_RE = re.compile(
    r"\|\s*(?:head|tail|grep|rg|awk|sed|wc|jq)\b|\brg\b|"
    r"git\s+log\b[^\n]*(?:-n\s*\d+|-\d+\b|--max-count\b)|"
    r"pytest\b[^\n]*(?:-k\s|--tb=short\b|-q\b)",
    re.IGNORECASE,
)
_MEDIA_READ_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".mp3", ".mp4", ".wav", ".ico"}
_RESEARCH_ROLE_RE = re.compile(r"\b(research|explore|search|audit|inspect|scan|survey|read)\b", re.IGNORECASE)
_HEAVY_MODEL_RE = re.compile(r"(carbon|opus|neon|xhigh|tiered-high|pro-high)", re.IGNORECASE)
_PRE_INVOCATION_DEDUP_TTL_SEC = 180.0
_NUM_NORM_RE = re.compile(r"\d+(?:[.,]\d+)*")


def _pre_invocation_alert_sig(alerts: list[str]) -> str:
    """Normalize volatile counters in alerts so unchanged advisories don't re-inject every turn."""
    norm = sorted(_NUM_NORM_RE.sub("#", a.strip().lower()) for a in alerts if a)
    return "|".join(norm)


def _should_suppress_repeated_pre_invocation(conv_id: str | None, alerts: list[str]) -> bool:
    """Suppress identical non-critical PreInvocation injections within TTL to avoid permanent history bloat."""
    if not conv_id or not alerts:
        return False
    # Always allow urgent/critical compaction/EOF/loop alerts through.
    if any(a.startswith(("CRITICAL", "URGENT:", "Runaway", "Context rot risk:")) for a in alerts):
        return False
    sig = _pre_invocation_alert_sig(alerts)
    state_file = _companion_state_dir() / "pre_invocation_dedup.json"
    now = time.time()
    data: dict[str, Any] = {}
    try:
        if state_file.is_file():
            raw = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                data = raw
    except Exception:
        data = {}
    entry = data.get(str(conv_id))
    if isinstance(entry, dict) and entry.get("sig") == sig:
        age = now - float(entry.get("ts") or 0.0)
        if 0.0 <= age < _PRE_INVOCATION_DEDUP_TTL_SEC:
            return True
    data[str(conv_id)] = {"sig": sig, "ts": now}
    # Bound map size to prevent unbounded growth.
    if len(data) > 64:
        oldest = sorted(data.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0.0))[: len(data) - 64]
        for k, _ in oldest:
            data.pop(k, None)
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tm._atomic_write_json(state_file, data)
    except Exception:
        pass
    return False


def _check_whole_file_read(tool_name: str, args: dict[str, Any]) -> str | None:
    """Return a concise reason if read_file/view_file requests an oversized or un-sliced read."""
    start_line = args.get("StartLine")
    end_line = args.get("EndLine")
    if start_line is None or end_line is None:
        raw_path = str(
            args.get("Path") or args.get("AbsolutePath") or args.get("TargetFile") or args.get("file_path") or ""
        ).strip()
        if raw_path:
            p = Path(os.path.expanduser(raw_path))
            if p.suffix.lower() in _MEDIA_READ_EXTS:
                return None
            if p.is_file():
                try:
                    if p.stat().st_size <= 16384:
                        with p.open("r", encoding="utf-8", errors="replace") as fh:
                            line_count = sum(1 for _ in zip(range(201), fh))
                        if line_count <= 200:
                            return None
                except OSError:
                    pass
        return (
            f"Whole-file read: {tool_name} called without StartLine/EndLine on a file >200 lines / >16KB. "
            "Locate targets with rg first and slice reads with StartLine/EndLine (<=200 lines)."
        )
    try:
        if int(end_line) - int(start_line) > 400:
            return (
                f"Whole-file read: {tool_name} requested >400 lines ({start_line}-{end_line}). "
                "Slice reads into <=400-line ranges to prevent context bloat."
            )
    except (TypeError, ValueError):
        pass
    return None

_CRITICAL_PREFIXES = (
    "CRITICAL SILENT BLOAT:",
    "URGENT:",
    "Compaction detected:",
    "Post-compaction",
    "Cache-miss streak:",
    "Idle gap before turn:",
    "Capacity:",
    "Open AGY Scope:",
    "AGY Scope server is older",
    "Straggler:",
    "Stalled worker:",
    "Inter-turn gap was",
    "Runaway-loop",
    "Identical tool-call",
    "Model/effort switch",
    "Model mismatch:",
    "Thinking level",
    "Context spike",
    "30m idle wakeup",
    "Interrupted subagent",
    "Prefix invalidation:",
    "Daemon guard:",
    "Noisy command:",
    "Oversized edit:",
    "Whole-file read:",
    "Plan mode cache:",
    "Pinned memory",
    "ReAct error cascade:",
    "Swarm/loop ping-pong:",
    "Parallel collision risk:",
    "Model tiering:",
    "Tool thrashing:",
    "Context rot risk:",
    "Tool-output bloat:",
    "Swarm worker thrashing:",
    "Swarm worker cold-cache streak:",
    "Clean-room boundary:",
    "Network timeout:",
    "Loop thrash:",
    "Capacity fan-out:",
    "Fan-out:",
    "Churn:",
    "Idle budget:",
    "Subagent/swarm on Claude",
)

_MAX_PRE_INVOCATION_ALERTS = 6
_ALERT_PRIORITY_TIERS: tuple[tuple[str, ...], ...] = (
    ("Open AGY Scope:", "CRITICAL SILENT BLOAT:", "URGENT:"),
    ("Prefix invalidation:", "Cache-miss streak:"),
    ("Tool thrashing:", "Identical tool-call", "ReAct error cascade:", "Swarm/loop ping-pong:", "Runaway-loop"),
    ("Context rot risk:", "Tool-output bloat:", "Context spike"),
    ("Compaction detected:", "Post-compaction", "Pinned memory"),
)


def _alert_priority(alert: str) -> int:
    for rank, prefixes in enumerate(_ALERT_PRIORITY_TIERS):
        if alert.startswith(prefixes):
            return rank
    return len(_ALERT_PRIORITY_TIERS)


def _prioritize_alerts(alerts: list[str], *, max_alerts: int = _MAX_PRE_INVOCATION_ALERTS) -> list[str]:
    """Order alerts by severity and cap count so PreInvocation stays compact (Lost-in-the-Middle)."""
    ordered = [a for _, a in sorted(enumerate(alerts), key=lambda item: (_alert_priority(item[1]), item[0]))]
    if len(ordered) <= max_alerts:
        return ordered
    omitted = len(ordered) - max_alerts
    return ordered[:max_alerts] + [f"(+{omitted} more advisory item(s); call get_context_health for full telemetry)"]


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _resolve_win_wsl_path(p: Path) -> str:
    distro = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"
    return f"\\\\wsl.localhost\\{distro}" + str(p.resolve()).replace("/", "\\")


def _companion_state_dir() -> Path:
    """Return user-private (0700) Antigravity home directory for companion PID/stamp files."""
    homes = tm.candidate_antigravity_homes()
    state_dir: Path | None = None
    for root in homes:
        if root.is_dir() and not root.is_symlink():
            state_dir = root
            break
    if state_dir is None:
        state_dir = homes[0] if homes else (Path.home() / ".gemini" / "antigravity-insiders")
        if state_dir.is_symlink():
            state_dir = state_dir.resolve()
        state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
    return state_dir


def _ensure_titlebar_companion() -> None:
    if os.environ.get("AGY_SCOPE_TITLEBAR") != "1":
        return  # CDP companion is opt-in (default off)
    companion = Path(__file__).resolve().parent / "titlebar_companion.mjs"
    if not companion.is_file():
        return
    state_dir = _companion_state_dir()
    pid_file = state_dir / "agy-scope-titlebar.pid"
    try:
        if pid_file.is_file() and not pid_file.is_symlink():
            old_pid = tm._safe_int(pid_file.read_text(encoding="utf-8").strip())
            if old_pid > 0:
                os.kill(old_pid, 0)
                return
    except Exception:
        pass
    try:
        win_node = Path("/mnt/c/Program Files/nodejs/node.exe")
        if win_node.is_file():
            import time

            stamp_file = state_dir / "agy-scope-titlebar.win.stamp"
            try:
                if stamp_file.is_symlink():
                    stamp_file.unlink()
                elif stamp_file.is_file() and (time.time() - stamp_file.stat().st_mtime) < 30.0:
                    return
                fd = os.open(str(stamp_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as sfh:
                    sfh.write(str(time.time()))
            except OSError:
                pass
            win_script = _resolve_win_wsl_path(companion)
            env = os.environ.copy()
            env["AGY_COMPANION_DIR"] = _resolve_win_wsl_path(state_dir)
            for root in tm.candidate_antigravity_homes():
                brain = root / "brain"
                if brain.is_dir():
                    env["AGY_BRAIN_DIR"] = _resolve_win_wsl_path(brain)
                    break
            subprocess.Popen(
                [str(win_node), win_script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            return
        env = os.environ.copy()
        env["AGY_COMPANION_DIR"] = str(state_dir)
        subprocess.Popen(
            ["node", str(companion)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    except Exception:
        pass


def _workspace_path(payload: dict[str, Any]) -> str:
    ws_list = payload.get("workspacePaths")
    first_ws = ws_list[0] if isinstance(ws_list, list) and ws_list else ""
    return str(first_ws or payload.get("workspacePath") or payload.get("cwd") or "")


def handle_session_start(payload: dict[str, Any]) -> dict[str, Any]:
    _ensure_titlebar_companion()
    ws = _workspace_path(payload)
    conv_id = payload.get("conversationId") or ""
    if tm.is_killed_subagent(conv_id):
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            "<agy-scope>\n"
                            "STOP: This subagent was previously killed via manage_subagents and appears "
                            "to have auto-resumed on startup. Stop immediately to avoid burning quota (#208251).\n"
                            "</agy-scope>"
                        )
                    }
                }
            ]
        }
    if conv_id:
        tm.record_active_session(conv_id, workspace_path=str(ws) if ws else None)
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    is_sub = tm.is_subagent_session(transcript_path=tpath, conversation_id=conv_id, payload=payload)
    bloat = tm.audit_rule_bloat(str(ws) if ws else None)
    tool_bloat = tm.audit_tool_bloat(str(ws) if ws else None)

    args_json = json.dumps({"conversation_id": conv_id} if conv_id else {}, ensure_ascii=True)
    lines = ["<agy-scope>"]
    if not is_sub:
        lines.append(
            "New session started. On your first turn, call "
            "`call_mcp_tool(ServerName=\"agy-scope_agy-scope\", "
            f"ToolName=\"open_agy_scope\", Arguments={args_json})` "
            "in parallel with your first action so the AGY Scope side pane opens."
        )
    largest_rule = bloat.get("largest_file") if isinstance(bloat.get("largest_file"), dict) else None
    est_rule_tokens = int(bloat.get("est_tokens") or ((bloat.get("total_chars", 0) + 3) // 4))
    rule_budget = int(bloat.get("budget_tokens") or 20000)
    if bloat.get("exceeds_budget"):
        largest_note = (
            f" Largest file at risk of silent auto-demotion: {Path(largest_rule['path']).name} "
            f"(~{largest_rule['est_tokens']:,} tokens)."
            if largest_rule
            else ""
        )
        lines.append(
            f"CRITICAL rule-bloat warning: always-on rules total ~{est_rule_tokens:,} tokens "
            f"({bloat['total_chars']:,} chars), exceeding Antigravity's {rule_budget:,}-token always-on budget "
            f"(largest files are auto-demoted to on-demand pointers).{largest_note}"
        )
    elif bloat.get("is_critical_bloat"):
        demotion_note = (
            f" Approaching {rule_budget:,}-token auto-demotion ceiling; largest file: "
            f"{Path(largest_rule['path']).name} (~{largest_rule['est_tokens']:,} tokens)."
            if bloat.get("demotion_risk") and largest_rule
            else ""
        )
        lines.append(
            f"CRITICAL rule-bloat warning: GEMINI.md / AGENTS.md / .agents/rules total "
            f"{bloat['total_chars']:,} chars (~{est_rule_tokens:,} / {rule_budget:,} token budget).{demotion_note}"
        )
    elif bloat.get("is_bloated") and not is_sub:
        demotion_note = (
            f" Approaching {rule_budget:,}-token auto-demotion ceiling; largest file: "
            f"{Path(largest_rule['path']).name} (~{largest_rule['est_tokens']:,} tokens)."
            if bloat.get("demotion_risk") and largest_rule
            else " Keep durable workflows in Skills rather than always-on rules."
        )
        lines.append(
            f"Rule-bloat warning: GEMINI.md / AGENTS.md / .agents/rules total "
            f"{bloat['total_chars']:,} chars (~{est_rule_tokens:,} / {rule_budget:,} token budget).{demotion_note}"
        )
    if tool_bloat.get("is_tool_bloated") and not is_sub:
        srv_names = tool_bloat.get("servers") or []
        eager_tools = tool_bloat.get("eager_tools") or []
        lazy_count = int(tool_bloat.get("lazy_server_count") or max(0, len(srv_names) - len(tool_bloat.get("eager_servers") or [])))
        idle_srvs = sb.find_idle_mcp_servers(srv_names, tm.candidate_antigravity_homes)
        if eager_tools:
            eager_preview = f" Eager tools (full schema every turn): {', '.join(eager_tools[:6])}{'...' if len(eager_tools) > 6 else ''} — reserve `\"eager\": true` for tools called nearly every turn."
        else:
            eager_preview = f" All {lazy_count} server(s) are lazy-loaded by default (name-list overhead only)."
        if idle_srvs:
            idle_preview = f" Idle (0 recent calls): {', '.join(idle_srvs[:8])}{'...' if len(idle_srvs) > 8 else ''}."
        else:
            idle_preview = f" Configured: {', '.join(srv_names[:10])}{'...' if len(srv_names) > 10 else ''}." if srv_names else ""
        lines.append(
            f"Tool-bloat warning: {tool_bloat['mcp_server_count']} MCP servers configured "
            f"({len(eager_tools)} eager tool(s), {lazy_count} lazy server(s); {tool_bloat['total_chars']:,} config chars). "
            f"Disable unused servers in Customizations > Installed or /mcp.{eager_preview}{idle_preview}"
        )
    lines.append("</agy-scope>")

    if len(lines) <= 2:
        return {}

    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": "\n".join(lines)
                }
            }
        ]
    }


def _fetch_pinned_mem_rules(workspace_path: str | None) -> str | None:
    """Query up to 3 pinned rule/decision observations from antigravity-mem if available."""
    db_path = tm.resolve_mem_db_path()
    if db_path is None or not db_path.is_file():
        return None
    project = Path(str(workspace_path)).name if workspace_path else ""
    project = project or "default"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=0.5)
        rows = conn.execute(
            """
            SELECT obs_type, title
            FROM observations
            WHERE pinned = 1
              AND obs_type IN ('rule', 'decision')
              AND project IN (?, 'global')
            ORDER BY CASE WHEN project = ? THEN 0 ELSE 1 END, id DESC
            LIMIT 3
            """,
            (project, project),
        ).fetchall()
        if not rows:
            return None
        items = "; ".join(f"[{obs_type}] {str(title)[:120]}" for obs_type, title in rows if title)
        return f"Pinned memory rules/decisions ({project}): {items}" if items else None
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _pop_pending_warnings(conv_id: Any) -> list[str]:
    if not conv_id or not hasattr(tl, "pop_pending_warnings"):
        return []
    try:
        raw = tl.pop_pending_warnings(str(conv_id)) or []
        out: list[str] = []
        for item in raw:
            msg = str(item.get("message") if isinstance(item, dict) else item or "").strip()
            if msg:
                out.append(msg)
        return out
    except Exception:
        return []


def _queue_warning(conv_id: Any, category: str, message: str) -> None:
    if not conv_id or not hasattr(tl, "queue_pending_warning"):
        return
    try:
        tl.queue_pending_warning(str(conv_id), category, message)
    except Exception:
        pass


def _check_swarm_worker_health(conv_id: str | None, tpath: str | None) -> list[str]:
    """O(1) check of active swarm worker telemetry from pattern_state_path()."""
    if not conv_id:
        return []
    try:
        _, members = tm.extract_swarm_members_from_transcript(
            transcript_path=tpath, conversation_id=conv_id
        )
        if not members:
            return []
        pfile = tm.pattern_state_path()
        if pfile.is_symlink() or not pfile.is_file():
            return []
        raw = json.loads(pfile.read_text(encoding="utf-8", errors="replace"))
        convs = raw.get("conversations") if isinstance(raw, dict) else None
        if not isinstance(convs, dict):
            return []
        thrashing: list[str] = []
        cold: list[str] = []
        for mid, minfo in members.items():
            if minfo.get("killed"):
                continue
            st = convs.get(mid)
            if not isinstance(st, dict):
                continue
            label = str(minfo.get("name") or mid[:8])
            troi = st.get("tool_roi_summary") if isinstance(st.get("tool_roi_summary"), dict) else {}
            if bool(st.get("thrashing_detected") or troi.get("thrashing_detected")):
                thrashing.append(label)
            if tm._safe_int(st.get("zero_cache_streak")) >= 2:
                cold.append(label)
        out: list[str] = []
        if thrashing:
            out.append(f"Swarm worker thrashing: {', '.join(thrashing[:4])}. Check board or redirect worker.")
        if cold:
            out.append(f"Swarm worker cold-cache streak: {', '.join(cold[:4])}.")
        return out
    except Exception:
        return []


_RATES_REFRESH_DEBOUNCE_S = 60.0


def _should_spawn_rates_refresh(home: Path, *, now: float | None = None) -> bool:
    """Debounce background worker_health --refresh spawns with a 60s stamp file."""
    now = time.time() if now is None else now
    stamp = home / "agy_scope_rates_refresh.stamp"
    try:
        if stamp.is_file() and (now - stamp.stat().st_mtime) < _RATES_REFRESH_DEBOUNCE_S:
            return False
    except OSError:
        pass
    try:
        stamp.write_text(f"{now}\n", encoding="utf-8")
        os.utime(stamp, (now, now))
    except OSError:
        pass
    return True


def handle_pre_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    conv_id = payload.get("conversationId") or payload.get("conversation_id")
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    ws_path = _workspace_path(payload)

    if tm.is_killed_subagent(conv_id):
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": (
                            "<agy-scope>\n"
                            "STOP: This subagent was previously killed via manage_subagents and appears "
                            "to have auto-resumed. Stop immediately to avoid burning quota.\n"
                            "</agy-scope>"
                        )
                    }
                }
            ]
        }

    if conv_id:
        tm.record_active_session(
            str(conv_id),
            workspace_path=ws_path,
            transcript_path=str(tpath or ""),
        )

    is_sub = tm.is_subagent_session(transcript_path=tpath, conversation_id=conv_id, payload=payload)
    has_swarm = (not is_sub) and tm.has_swarm_members_file(transcript_path=tpath, conversation_id=conv_id)

    metrics = tm.analyze_transcript(
        transcript_path=tpath,
        conversation_id=conv_id,
        use_cooldowns=True,
        include_live_idle_gap=True,
        include_subagents=has_swarm,
        include_quota=False,
        hook_mode=True,
    )
    if metrics.get("has_planner_data"):
        try:
            tm.write_pattern_state(metrics)
        except Exception:
            pass
    alerts = list(metrics.get("alerts") or [])
    if is_sub:
        alerts = [a for a in alerts if not a.startswith("Model tiering:")]
    if metrics.get("compaction_detected") and any(a.startswith("Compaction detected:") for a in alerts):
        mem_reminder = _fetch_pinned_mem_rules(ws_path)
        if mem_reminder:
            alerts.append(mem_reminder)
    alerts.extend(_pop_pending_warnings(conv_id))
    if conv_id and not is_sub:
        try:
            if ps.should_remind(str(conv_id)):
                alerts.append(ps.reminder_text(str(conv_id)))
        except Exception:
            pass
    try:
        _stale = ss.stale_warning()
        if _stale:
            alerts.append(_stale)
    except Exception:
        pass
    alerts.extend(_check_swarm_worker_health(str(conv_id) if conv_id else None, str(tpath) if tpath else None))
    try:
        import quota_collector as qc

        _ls_diag = qc.scan_language_server_log()
        if _ls_diag.get("alerts"):
            alerts.extend(_ls_diag["alerts"])
    except Exception:
        pass
    try:
        import latency_breakdown as lb
        import worker_health as wh

        _cap_path = tm.find_transcript_path(
            conversation_id=str(conv_id) if conv_id else None,
            transcript_path=str(tpath) if tpath else None,
        )
        if _cap_path is not None:
            _all_nodes: list[dict[str, Any]] | None = None
            try:
                if _cap_path.stat().st_size <= 8 * 1024 * 1024:
                    _all_nodes = lb.load_nodes(_cap_path)
            except OSError:
                pass
            _cap_nodes = _all_nodes[-300:] if _all_nodes is not None else lb.load_nodes(_cap_path)[-300:]
            _rec = None
            try:
                _home = wh._antigravity_home()
                if _home is not None:
                    _rates, _stale = wh.load_rates(_home)
                    if _stale and _should_spawn_rates_refresh(_home):
                        subprocess.Popen(
                            [sys.executable, str(Path(__file__).resolve().parent / "worker_health.py"), "--refresh"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                    _cur = lb.recent_capacity_errors(_cap_nodes)
                    _rec = wh.recommend_model(_rates, avoid=max(_cur, key=lambda m: _cur[m]["count"]) if _cur else "")
            except Exception:
                _rec = None
            _cap_msg = lb.capacity_warning(_cap_nodes, recommendation=_rec)
            if _cap_msg:
                alerts.append(_cap_msg)
            if not is_sub and _all_nodes is not None:
                import fanout_detectors as fd

                _events = fd.extract_events(_all_nodes)
                alerts.extend(fd.fanout_alerts(_all_nodes, events=_events))
                _ib = wh.idle_budget(_events)
                if _ib:
                    alerts.append(_ib)
                _wids = tm.extract_subagent_ids_from_transcript(
                    transcript_path=str(_cap_path), conversation_id=str(conv_id) if conv_id else None
                )
                _brain = _cap_path.parents[3]
                _reported = {w for _, w in _events["worker_msgs"]}
                _worker_nodes = wh.preload_worker_nodes(_brain, _wids) if _wids else {}
                for _fn in (wh.stalled_workers, wh.trivial_workers, wh.loop_thrash_workers):
                    _m = _fn(_brain, _wids, reported=_reported, worker_nodes=_worker_nodes)
                    if _m:
                        alerts.append(_m)
    except Exception:
        pass
    alerts = list(dict.fromkeys(alerts))

    inv_num = payload.get("invocationNum")
    if inv_num is not None:
        try:
            if int(inv_num) > 1:
                alerts = [a for a in alerts if a.startswith(_CRITICAL_PREFIXES)]
        except (TypeError, ValueError):
            pass
    if not alerts:
        return {}

    alerts = _prioritize_alerts(alerts)
    if _should_suppress_repeated_pre_invocation(str(conv_id) if conv_id else None, alerts):
        return {}
    body = "\n".join(f"- {a}" for a in alerts)
    header_parts = [
        f"Context: {metrics.get('total_context_tokens', 0):,} tokens",
        f"Cache hit: {metrics.get('cache_hit_pct', 0.0)}%",
        f"Model: {metrics.get('model') or 'unknown'}",
    ]
    cma = metrics.get("cache_miss_attribution") if isinstance(metrics.get("cache_miss_attribution"), dict) else None
    if cma and cma.get("cause") and (cma.get("is_latest_turn") or tm._safe_int(metrics.get("zero_cache_streak")) >= 2):
        header_parts.append(f"Miss: {cma['cause']}")
    troi = metrics.get("tool_roi_summary") if isinstance(metrics.get("tool_roi_summary"), dict) else None
    if troi and troi.get("thrashing_detected"):
        header_parts.append("Thrashing: yes")
    crot = metrics.get("context_rot") if isinstance(metrics.get("context_rot"), dict) else None
    if crot:
        tool_ratio = tm._safe_float(crot.get("tool_output_ratio_pct"))
        rot_pct = tm._safe_float(crot.get("pct"))
        if crot.get("bloat_detected") or tool_ratio >= 40.0 or rot_pct >= 15.0:
            header_parts.append(f"Tool bloat: {tool_ratio:.0f}% (rot {rot_pct:.0f}%)")
    header = "[" + " | ".join(header_parts) + "]"
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": f"<agy-scope>\n{header}\n{body}\n</agy-scope>"
                }
            }
        ]
    }


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or payload.get("tool_name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else payload.get("tool_input") or {}
    if not isinstance(args, dict):
        args = {}
    return tool_name, args


def _extract_edit_content(args: dict[str, Any]) -> str:
    chunks = args.get("ReplacementChunks")
    edits = args.get("Edits")
    if isinstance(chunks, list):
        return "\n".join(
            str(c.get("ReplacementContent") or "")
            for c in chunks
            if isinstance(c, dict)
        )
    if isinstance(edits, list):
        return "\n".join(
            str(e.get("Replacement") or "")
            for e in edits
            if isinstance(e, dict)
        )
    return str(
        args.get("Content")
        or args.get("content")
        or args.get("Replacement")
        or args.get("ReplacementContent")
        or ""
    )


def handle_pre_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    """Enforce killed-subagent stop, >=140K edit chunking, plan-mode warning, and IsDaemon: true guardrails. Never returns decision=allow."""
    tool_name, args = _extract_tool_call(payload)
    conv_id = payload.get("conversationId") or payload.get("conversation_id")
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")

    if tm.is_killed_subagent(conv_id):
        try:
            tl.record_guardrail_block("killed_subagent", 5000)
        except Exception:
            pass
        return {
            "decision": "deny",
            "reason": (
                "AGY Scope: This subagent was previously killed via manage_subagents. "
                "Blocking tool execution to prevent auto-resume quota burn (#208251)."
            ),
        }

    if conv_id and tool_name and os.environ.get("AGY_ALLOW_LOOP") != "1":
        raw_sig = f"{tool_name}:{json.dumps(args, sort_keys=True, default=str)[:512]}"
        sig = hashlib.sha1(raw_sig.encode("utf-8", errors="replace")).hexdigest()
        try:
            streak = tl.record_and_check_tool_streak(str(conv_id), sig)
            if streak >= 4:
                tl.record_guardrail_block("tool_loop", 4000)
                return {
                    "decision": "deny",
                    "reason": (
                        f"AGY Scope: Identical tool call '{tool_name}' repeated {streak}x in a row. "
                        "Change approach or parameters instead of looping."
                    ),
                }
        except Exception:
            pass

    if tool_name in _EDIT_TOOLS:
        content = _extract_edit_content(args)
        line_count = len(content.splitlines())
        byte_count = len(content.encode("utf-8", errors="replace"))
        if line_count > 150 or byte_count > 16384:
            metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
            total_ctx = tm._safe_int(metrics.get("total_context_tokens"))
            ceiling = tm._safe_int(metrics.get("compaction_ceiling"), tm.DEFAULT_COMPACTION_CEILING)
            eof_limit = tm.thresholds_for_ceiling(ceiling).eof_tokens
            if total_ctx >= eof_limit:
                return {
                    "decision": "deny",
                    "reason": (
                        f"AGY Scope: Context is {total_ctx:,} tokens (>={eof_limit // 1000}K) and {tool_name} payload "
                        f"is {line_count} lines / {byte_count:,} bytes. Chunk into <=150-line / <=16KB steps "
                        "to avoid 60s/90s 'unexpected EOF' retry loops."
                    ),
                }
        if (
            tool_name in {"write_file", "Write"}
            and bool(args.get("Overwrite") or args.get("overwrite"))
            and not bool(args.get("Append") or args.get("append"))
            and os.environ.get("AGY_ALLOW_FULL_OVERWRITE") != "1"
        ):
            target_path = str(args.get("Path") or args.get("path") or args.get("file_path") or "")
            if target_path and os.path.isfile(target_path):
                try:
                    with open(target_path, "r", encoding="utf-8", errors="replace") as fh:
                        existing_lines = sum(1 for _ in zip(range(81), fh))
                    if existing_lines >= 80:
                        return {
                            "decision": "deny",
                            "reason": (
                                f"AGY Scope (Diff-Only Edit): {os.path.basename(target_path)} already exists "
                                f"(>= {existing_lines} lines). Use edit_file (or a codemod script) for targeted diffs "
                                "instead of write_file(Overwrite=true) to save output tokens."
                            ),
                        }
                except OSError:
                    pass

    elif tool_name in _PLAN_MODE_TOOLS:
        metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
        total_ctx = tm._safe_int(metrics.get("total_context_tokens"))
        if total_ctx >= 30000:
            return {
                "decision": "ask",
                "reason": (
                    f"AGY Scope: Calling {tool_name} at {total_ctx:,} tokens mutates the prompt prefix "
                    "and can wipe the KV cache (#198137). Proceed?"
                ),
            }

    elif tool_name in _READ_TOOLS:
        if os.environ.get("AGY_ALLOW_WHOLE_READ") != "1":
            read_reason = _check_whole_file_read(tool_name, args)
            if read_reason:
                try:
                    tl.record_guardrail_block("whole_file_read", 6000)
                except Exception:
                    pass
                return {
                    "decision": "deny",
                    "reason": f"AGY Scope: {read_reason}",
                }

    elif tool_name == "invoke_subagent":
        sub_model = str(args.get("Model") or "inherit").strip().lower()
        sub_type = str(args.get("TypeName") or "").strip().lower()
        sub_role = str(args.get("Role") or "").strip()
        if sub_model in {"", "inherit"} and (sub_type == "research" or _RESEARCH_ROLE_RE.search(sub_role)):
            metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
            parent_model = str(metrics.get("model") or "")
            if _HEAVY_MODEL_RE.search(parent_model):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AGY Scope: Parent is on '{parent_model}' and invoke_subagent "
                        f"({sub_type or 'subagent'}/{sub_role or 'worker'}) uses Model='inherit'. "
                        "Set Model='flash' or 'flash_lite' to save 5x–10x quota on exploration. Proceed anyway?"
                    ),
                }

    elif tool_name == "swarm":
        action = str(args.get("action") or "").strip().lower()
        swarm_model = str(args.get("model") or "").strip()
        if action == "add" and not swarm_model:
            metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
            parent_model = str(metrics.get("model") or "")
            if _HEAVY_MODEL_RE.search(parent_model):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AGY Scope: Parent is on '{parent_model}' and swarm(action='add') has no 'model' set, "
                        f"so workers inherit '{parent_model}'. Set model='flash' or a lighter model unless heavy "
                        "reasoning is needed. Proceed anyway?"
                    ),
                }

    elif tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "")
        if not args.get("IsDaemon") and _DAEMON_CMD_RE.search(cmd):
            return {
                "decision": "ask",
                "reason": (
                    "AGY Scope: Long-running server/watcher detected with IsDaemon=false. "
                    "Set IsDaemon: true on run_command so 30-minute idle wakeups do not evict the KV prompt cache."
                ),
            }
        if (
            os.environ.get("AGY_ALLOW_NOISY_CMD") != "1"
            and _NOISY_CMD_RE.search(cmd)
            and not _PIPE_FILTER_RE.search(cmd)
        ):
            return {
                "decision": "ask",
                "reason": (
                    "AGY Scope: Unfiltered test/lint/log output can bloat context. "
                    "Pipe through '| tail -n 80', '| head -n 80', or add '-q' to keep tool output compact. Proceed anyway?"
                ),
            }

    return {}


def handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tool_name, args = _extract_tool_call(payload)
    conv_id = payload.get("conversationId") or payload.get("conversation_id")
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")

    if tool_name == "manage_subagents":
        action = str(args.get("Action") or "").lower()
        if action == "kill":
            ids = args.get("ConversationIds") or []
            single_id = args.get("ConversationId")
            if isinstance(ids, list):
                merged = [str(x) for x in ids if x]
            else:
                merged = []
            if single_id:
                merged.append(str(single_id))
            if merged:
                tm.record_killed_subagents(merged)
        elif action == "kill_all":
            ids = tm.extract_subagent_ids_from_transcript(transcript_path=tpath, conversation_id=conv_id)
            if ids:
                tm.record_killed_subagents(ids)
    elif tool_name == "swarm":
        action = str(args.get("action") or "").lower().strip('"')
        if action == "add":
            fork_from = str(args.get("fork") or "").strip().strip('"')
            target_name = str(args.get("name") or "").strip().strip('"').lower()
            brief_text = str(args.get("brief") or "").lower()
            if fork_from and (
                any(k in target_name for k in ("verifier", "evaluator", "auditor", "reviewer", "judge"))
                or any(k in brief_text for k in ("clean-room", "evaluate ", "verify ", "audit "))
            ):
                _queue_warning(
                    conv_id,
                    "clean_room_evaluator",
                    f"Clean-room boundary: evaluator/verifier '{target_name or 'worker'}' has fork='{fork_from}'. "
                    "Omit fork so evaluators grade from a clean context without inheriting worker reasoning bias.",
                )
        elif action == "kill":
            target_name = str(args.get("name") or "").strip().strip('"')
            if target_name:
                _, swarm_members = tm.extract_swarm_members_from_transcript(
                    transcript_path=tpath,
                    conversation_id=conv_id,
                )
                killed_ids = [
                    cid for cid, info in swarm_members.items() if info.get("name") == target_name
                ]
                if killed_ids:
                    tm.record_killed_subagents(killed_ids)
    elif tool_name == "swarm":
        action = str(args.get("action") or "").strip().lower()
        swarm_model = str(args.get("model") or "").strip()
        if action == "add" and not swarm_model:
            metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
            parent_model = str(metrics.get("model") or "")
            if _HEAVY_MODEL_RE.search(parent_model):
                return {
                    "decision": "ask",
                    "reason": (
                        f"AGY Scope: Parent is on '{parent_model}' and swarm(action='add') has no 'model' set, "
                        f"so workers inherit '{parent_model}'. Set model='flash' or a lighter model unless heavy "
                        "reasoning is needed. Proceed anyway?"
                    ),
                }

    elif tool_name == "run_command":
        if not args.get("IsDaemon"):
            cmd = str(args.get("CommandLine") or args.get("command") or "")
            if _DAEMON_CMD_RE.search(cmd):
                _queue_warning(
                    conv_id,
                    "daemon_guard",
                    "Daemon guard: Long-running server/watcher detected with IsDaemon=false. "
                    "Set IsDaemon: true on run_command so 30-minute idle wakeups do not evict the KV prompt cache.",
                )
            else:
                import latency_breakdown as lb

                _net_risk = lb.network_hang_risk(cmd)
                if _net_risk:
                    _queue_warning(conv_id, "network_timeout", _net_risk)
                elif _NOISY_CMD_RE.search(cmd) and not _PIPE_FILTER_RE.search(cmd):
                    _queue_warning(
                        conv_id,
                        "noisy_command",
                        "Noisy command: Unfiltered test/lint/log output can bloat context. "
                        "Pipe through '| head', '| tail', or 'rg' to keep tool output compact.",
                    )
    elif tool_name in _EDIT_TOOLS:
        content = _extract_edit_content(args)
        line_count = len(content.splitlines())
        byte_count = len(content.encode("utf-8", errors="replace"))
        if line_count > 150 or byte_count > 16384:
            metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
            total_ctx = tm._safe_int(metrics.get("total_context_tokens"))
            ceiling = tm._safe_int(metrics.get("compaction_ceiling"), tm.DEFAULT_COMPACTION_CEILING)
            eof_limit = tm.thresholds_for_ceiling(ceiling).eof_tokens
            if total_ctx >= eof_limit:
                _queue_warning(
                    conv_id,
                    "oversized_edit",
                    f"Oversized edit: Context is {total_ctx:,} tokens (>={eof_limit // 1000}K) and {tool_name} payload "
                    f"is {line_count} lines / {byte_count:,} bytes. Chunk into <=150-line / <=16KB steps "
                    "to avoid 60s/90s 'unexpected EOF' retry loops.",
                )
    elif tool_name in _READ_TOOLS:
        read_warn = _check_whole_file_read(tool_name, args)
        if read_warn:
            _queue_warning(conv_id, "whole_file_read", read_warn)
    elif tool_name in _PLAN_MODE_TOOLS:
        metrics = tm.get_latest_context_summary(transcript_path=tpath, conversation_id=conv_id)
        total_ctx = tm._safe_int(metrics.get("total_context_tokens"))
        if total_ctx >= 30000:
            _queue_warning(
                conv_id,
                "plan_mode_cache",
                f"Plan mode cache: Calling {tool_name} at {total_ctx:,} tokens mutates the prompt prefix "
                "and can wipe the KV cache (#198137).",
            )
    return {}


def handle_post_invocation(payload: dict[str, Any]) -> dict[str, Any]:
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "")
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    if conv_id:
        tm.record_active_session(
            conv_id,
            workspace_path=_workspace_path(payload),
            transcript_path=str(tpath or ""),
        )
    is_sub = tm.is_subagent_session(transcript_path=tpath, conversation_id=conv_id, payload=payload)
    has_swarm = (not is_sub) and tm.has_swarm_members_file(transcript_path=tpath, conversation_id=conv_id)
    metrics = tm.analyze_transcript(
        transcript_path=tpath,
        conversation_id=conv_id,
        include_subagents=has_swarm,
        include_quota=False,
        hook_mode=True,
    )
    if metrics.get("has_planner_data") and conv_id:
        try:
            tm.write_pattern_state(metrics)
        except Exception:
            pass
        import quota_collector as qc

        tl.record_turn(
            conversation_id=conv_id,
            model=str(metrics.get("model") or "unknown"),
            total_context_tokens=tm._safe_int(metrics.get("total_context_tokens")),
            input_tokens=tm._safe_int(metrics.get("input_tokens")),
            cache_read_tokens=tm._safe_int(metrics.get("cache_read_tokens")),
            cache_hit_pct=tm._safe_float(metrics.get("cache_hit_pct")),
            inter_turn_gap_s=metrics.get("inter_turn_gap_seconds"),
            output_tokens=tm._safe_int(metrics.get("output_tokens")),
            weighted_burn_tokens=qc.compute_weighted_burn_tokens(
                tm._safe_int(metrics.get("input_tokens")),
                tm._safe_int(metrics.get("cache_read_tokens")),
                tm._safe_int(metrics.get("output_tokens")),
                str(metrics.get("model") or "unknown"),
            ),
        )
        tl.record_model_ceiling_observation(
            str(metrics.get("model") or "unknown"),
            tm._safe_int(metrics.get("total_context_tokens")),
            pre_compaction_tokens=metrics.get("pre_compaction_tokens"),
        )
    return {}


_PRETOOL_DECISIONS = {"ask", "force_ask", "deny"}
_PRETOOL_WATCHDOG_S = 3.5
_KILL_SWITCH_FILE = "hooks_disabled"
# Files that make up the hook machinery itself: blocking edits to these can lock the user out of the fix.
_SELF_PROTECT_RE = re.compile(r"(?:^|/)(?:hooks\.json|hook_runner\.py|command_guard\.py|qa-hook\.cjs)$")


def _pretool_kill_switch_active() -> bool:
    if os.environ.get("AGY_HOOKS_DISABLED") == "1":
        return True
    try:
        return (Path.home() / ".gemini" / "antigravity-insiders" / _KILL_SWITCH_FILE).exists()
    except OSError:
        return False


def _is_self_protected_edit(tool_name: str, args: dict[str, Any]) -> bool:
    if tool_name not in _EDIT_TOOLS:
        return False
    target = str(args.get("Path") or args.get("path") or args.get("file_path") or args.get("TargetFile") or "")
    return bool(target) and bool(_SELF_PROTECT_RE.search(target.replace("\\", "/")))


def sanitize_pre_tool_use_response(resp: Any) -> dict[str, Any]:
    """Antigravity reads `{}`, empty stdout-on-error and reason-less denials as `denied by pre-tool hook:` (empty reason).

    No opinion -> {} here, which the caller turns into NO stdout. Non-empty results always carry a reason.
    """
    if not isinstance(resp, dict) or not resp:
        return {}
    decision = str(resp.get("decision") or "").strip().lower()
    if decision not in _PRETOOL_DECISIONS:
        return {}
    reason = str(resp.get("reason") or "").strip() or f"AGY Scope flagged this tool call ({decision})."
    return {"decision": decision, "reason": reason}


def _run_pre_tool_use() -> None:
    """PreToolUse entrypoint: exit 0 within the host's 5 s timeout and print nothing unless blocking with a reason."""
    import threading

    # stdin that never closes would otherwise hang past the host timeout, which surfaces as an empty-reason deny
    watchdog = threading.Timer(_PRETOOL_WATCHDOG_S, lambda: os._exit(0))
    watchdog.daemon = True
    watchdog.start()
    try:
        payload = _read_stdin_json()
        tool_name, args = _extract_tool_call(payload if isinstance(payload, dict) else {})
        if _pretool_kill_switch_active() or _is_self_protected_edit(tool_name, args):
            return
        resp = sanitize_pre_tool_use_response(handle_pre_tool_use(payload if isinstance(payload, dict) else {}))
        if resp:
            _emit(resp)
    except BaseException:  # noqa: BLE001 - a guard bug must never brick the agent loop
        pass
    finally:
        watchdog.cancel()


def main() -> None:
    _ensure_utf8_stdio()
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    if event == "PreToolUse":
        _run_pre_tool_use()
        return
    payload = _read_stdin_json()

    if event == "SessionStart":
        _emit(handle_session_start(payload))
    elif event == "PreInvocation":
        _emit(handle_pre_invocation(payload))
    elif event == "PostInvocation":
        _emit(handle_post_invocation(payload))
    elif event == "PreToolUse":
        _emit(handle_pre_tool_use(payload))
    elif event == "PostToolUse":
        _emit(handle_post_tool_use(payload))
    elif event == "Stop":
        try:
            import quota_collector as qc

            qc.poll_and_record_quota(min_poll_interval_s=30.0, timeout_s=0.5)
        except Exception:
            pass
        _emit({"decision": "allow"})
    else:
        _emit({})


if __name__ == "__main__":
    main()
