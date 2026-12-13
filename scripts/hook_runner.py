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
import threading
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pane_state as ps  # noqa: E402
import server_stamp as ss  # noqa: E402
import storage_and_bloat as sb
import subagent_ledger as sl  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402

# Long-running servers/watchers that should run with IsDaemon=true. `vite` alone (or `vite dev/serve/preview`,
# `npx vite --port 3000`) is a server; `vite build` / `vite optimize` are one-shot. `go run` is omitted because
# most `go run` invocations are one-shot programs.
_DAEMON_CMD_RE = re.compile(
    r"\b(npm\s+run\s+dev|pnpm\s+(?:run\s+)?dev|yarn\s+(?:run\s+)?dev|bun\s+(?:run\s+)?dev|"
    r"next\s+dev|(?<![\w.@/-])(?<!install\s)(?<!add\s)vite(?![\w.-])(?!\s+(?:build|optimize)\b)|"
    r"astro\s+dev|nuxt\s+dev|turbo\s+dev|"
    r"uvicorn\b|gunicorn\b|fastapi\s+dev|flask\s+run|python3?\s+-m\s+http\.server|"
    r"nodemon\b|cargo\s+watch|redis-server\b|supabase\s+start|"
    r"docker(?:\s+compose|-compose)\s+up(?![^|;&]*\s(?:-d|--detach)\b)|ngrok\b|cloudflared\b|"
    r"tail\s+-[a-zA-Z]*[fF]|(?:webpack|tsc|pytest|vitest|jest)\b.*--watch)",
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
# Tool names each handler acts on. hooks.json matchers must list exactly these (tests enforce the sync) so
# the host never spawns Python for a tool the handler ignores.
PRE_TOOL_USE_TOOLS = frozenset(_EDIT_TOOLS | _PLAN_MODE_TOOLS | _READ_TOOLS | {"run_command", "invoke_subagent", "swarm"})
POST_TOOL_USE_TOOLS = frozenset(_EDIT_TOOLS | _PLAN_MODE_TOOLS | _READ_TOOLS | {"run_command", "manage_subagents", "swarm"})
# Free-text args: only unwrap a JSON string layer, never coerce '123' / 'true' / '{...}' content to non-strings.
_TEXT_ARG_KEYS = frozenset(
    {
        "Content", "content", "CodeContent", "ReplacementContent", "Replacement", "TargetContent",
        "CommandLine", "command", "Instruction", "Description", "Prompt", "brief", "message", "Message",
    }
)
_LIST_ARG_KEYS = frozenset({"ConversationIds", "ReplacementChunks", "Edits", "Paths"})
_SLICE_ARG_KEYS = ("ByteOffset", "byteOffset", "Offset", "offset", "Limit", "limit", "MaxBytes", "maxBytes")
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


def _single_alert_sig(alert: str) -> str:
    """Normalize volatile counters in a single alert so unchanged advisories don't re-inject every turn."""
    return _NUM_NORM_RE.sub("#", alert.strip().lower())


def _pre_invocation_alert_sig(alerts: list[str]) -> str:
    """Normalize volatile counters in alerts so unchanged advisories don't re-inject every turn."""
    norm = sorted(_single_alert_sig(a) for a in alerts if a)
    return "|".join(norm)


def _entry_ts(entry: Any) -> float:
    if not isinstance(entry, dict):
        return 0.0
    try:
        return float(entry.get("ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _should_suppress_repeated_pre_invocation(
    conv_id: str | None,
    alerts: list[str],
    *,
    max_alerts: int | None = None,
    overflow_out: list[str] | None = None,
) -> bool:
    """Deduplicate non-critical PreInvocation alerts per-alert within TTL to avoid permanent history bloat.

    Mutates ``alerts`` in-place to remove alerts that were already emitted within the TTL window,
    returning True only when no alerts remain to emit. With ``max_alerts`` the survivors are then
    prioritized and capped (dedup runs first so a capped-out alert is never marked as seen); alerts that
    did not fit are appended to ``overflow_out``.
    """
    if not alerts:
        return False
    if not conv_id:
        if max_alerts is not None:
            shown = _prioritize_alerts([a for a in alerts if a], max_alerts=max_alerts)
            if overflow_out is not None:
                overflow_out.extend(a for a in alerts if a and a not in shown)
            alerts[:] = shown
        return False
    state_file = _companion_state_dir() / "pre_invocation_dedup.json"
    now = time.time()
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    with sl.file_lock(str(state_file) + ".lock"):
        data: dict[str, Any] = {}
        try:
            if state_file.is_file() and not state_file.is_symlink():
                raw = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
                if isinstance(raw, dict):
                    data = raw
        except Exception:
            data = {}

        entry = data.get(str(conv_id))
        seen_alerts: dict[str, float] = {}
        prev_seen: dict[str, float] = {}
        if isinstance(entry, dict) and isinstance(entry.get("alerts"), dict):
            for k, v in entry["alerts"].items():
                try:
                    ts = float(v)
                except (TypeError, ValueError):
                    continue
                if 0.0 <= (now - ts) < _PRE_INVOCATION_DEDUP_TTL_SEC:
                    seen_alerts[str(k)] = ts
        prev_seen = dict(seen_alerts)

        kept: list[str] = []
        for alert in alerts:
            if not alert:
                continue
            # Always allow urgent/critical compaction/EOF/loop alerts and pane-open reminders through.
            if alert.startswith(("CRITICAL", "URGENT:", "Runaway", "Open AGY Scope:")):
                kept.append(alert)
                continue
            sig = _single_alert_sig(alert)
            prev_ts = seen_alerts.get(sig)
            if prev_ts is not None and 0.0 <= (now - prev_ts) < _PRE_INVOCATION_DEDUP_TTL_SEC:
                continue
            kept.append(alert)
            seen_alerts[sig] = now

        if max_alerts is not None:
            shown = _prioritize_alerts(kept, max_alerts=max_alerts)
            overflow = [a for a in kept if a not in shown]
            if overflow_out is not None:
                overflow_out.extend(overflow)
            # Only alerts that were actually emitted count as "seen"; capped-out ones stay eligible next turn.
            for a in overflow:
                sig = _single_alert_sig(a)
                if seen_alerts.get(sig) == now:
                    prev = prev_seen.get(sig)
                    if prev is None:
                        seen_alerts.pop(sig, None)
                    else:
                        seen_alerts[sig] = prev
            kept = shown
        alerts[:] = kept
        data[str(conv_id)] = {"alerts": seen_alerts, "ts": now}
        # Bound map size to prevent unbounded growth.
        if len(data) > 64:
            oldest = sorted(data.items(), key=lambda kv: _entry_ts(kv[1]))[: len(data) - 64]
            for k, _ in oldest:
                data.pop(k, None)
        try:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            tm._atomic_write_json(state_file, data)
        except Exception:
            pass
    return len(kept) == 0


def _check_whole_file_read(tool_name: str, args: dict[str, Any], workspace: str | None = None) -> str | None:
    """Return a concise reason if read_file/view_file requests an oversized or un-sliced read.

    Fails open: a path that cannot be resolved/stat'd (empty, missing, unreadable) is allowed, and any
    offset/limit-style argument (ByteOffset, Offset, Limit, ...) counts as an already-sliced read.
    """
    start_line = args.get("StartLine")
    end_line = args.get("EndLine")
    if start_line is None or end_line is None:
        if any(args.get(k) is not None and args.get(k) != "" and args.get(k) is not False for k in _SLICE_ARG_KEYS):
            return None
        raw_path = str(
            args.get("Path") or args.get("AbsolutePath") or args.get("TargetFile") or args.get("file_path") or ""
        ).strip()
        if not raw_path:
            return None
        p = Path(os.path.expanduser(raw_path))
        if not p.is_absolute() and workspace:
            p = Path(os.path.expanduser(workspace)) / p
        if p.suffix.lower() in _MEDIA_READ_EXTS:
            return None
        try:
            if not p.is_file():
                return None
            if p.stat().st_size <= 16384:
                with p.open("r", encoding="utf-8", errors="replace") as fh:
                    line_count = sum(1 for _ in zip(range(201), fh))
                if line_count <= 200:
                    return None
        except OSError:
            return None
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
    "Output spike:",
    "Spinning / no-progress rewrites:",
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
    # Fan-out:/Straggler: stay critical (they matter mid-turn while the parent waits); fanout_detectors bounds
    # both to recent launches so stale history no longer bypasses the invocationNum filter.
    "Fan-out:",
    "Churn:",
    "Idle budget:",
    "Subagent/swarm on Claude",
)

_MAX_PRE_INVOCATION_ALERTS = 6
_FANOUT_MAX_LINES = 5000
# Set to 1 to never spawn the background `worker_health.py --refresh` (tests, metered environments).
_NO_BACKGROUND_REFRESH_ENV = "AGY_SCOPE_NO_BACKGROUND_REFRESH"
_ALERT_PRIORITY_TIERS: tuple[tuple[str, ...], ...] = (
    ("Open AGY Scope:", "CRITICAL SILENT BLOAT:", "URGENT:"),
    ("Stalled worker:", "Loop thrash:", "Swarm worker thrashing:", "Capacity fan-out:", "Capacity:", "Straggler:"),
    ("Prefix invalidation:", "Cache-miss streak:"),
    ("Tool thrashing:", "Identical tool-call", "ReAct error cascade:", "Swarm/loop ping-pong:", "Spinning / no-progress rewrites:", "Runaway-loop"),
    ("Context rot risk:", "Tool-output bloat:", "Context spike", "Output spike:"),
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


_EMIT_LOCK = threading.Lock()
_EMITTED = [False]


def _emit(payload: dict[str, Any]) -> None:
    """Write one JSON line; at most once per process so a watchdog fallback never doubles the output."""
    with _EMIT_LOCK:
        if _EMITTED[0]:
            return
        _EMITTED[0] = True
        sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
        sys.stdout.flush()


def _resolve_win_wsl_path(p: Path) -> str:
    resolved = str(p.resolve())
    if resolved.startswith("/mnt/") and len(resolved) >= 7 and resolved[5].isalpha() and resolved[6] == "/":
        drive = resolved[5].upper()
        rest = resolved[6:].replace("/", "\\")
        return f"{drive}:{rest}"
    distro = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"
    return f"\\\\wsl.localhost\\{distro}" + resolved.replace("/", "\\")


def _companion_state_dir() -> Path:
    """Return the Antigravity home directory used for companion PID/stamp/state files.

    An existing home belongs to the IDE and is left untouched; only a directory this plugin creates
    itself is made user-private (0700).
    """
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
        created = not state_dir.exists()
        state_dir.mkdir(parents=True, exist_ok=True)
        if created:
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
        import shutil

        win_node_cmd = shutil.which("node.exe")
        win_node = Path(win_node_cmd) if win_node_cmd else Path("/mnt/c/Program Files/nodejs/node.exe")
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
                            "STOP: This subagent was previously killed via manage_subagents or swarm and appears "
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
    auto_open_enabled = os.environ.get("AGY_SCOPE_AUTO_OPEN", "1").strip().lower() not in ("0", "false", "no", "off")
    if not is_sub and auto_open_enabled:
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
        deferred_tools = tool_bloat.get("deferred_tools") or []
        lazy_count = int(tool_bloat.get("lazy_server_count") or max(0, len(srv_names) - len(tool_bloat.get("eager_servers") or [])))
        idle_srvs = sb.find_idle_mcp_servers(srv_names, tm.candidate_antigravity_homes)
        idle_srv_set = set(idle_srvs)
        idle_eager = [t for t in eager_tools if t.split(".", 1)[0] in idle_srv_set]
        if eager_tools:
            if idle_eager:
                idle_eager_str = f"{', '.join(idle_eager[:4])}{'...' if len(idle_eager) > 4 else ''}"
                advice = (
                    f'move rarely-used/idle tools ({idle_eager_str}) off `"eager": true` '
                    '(or set `"defer_loading": true`) and reserve eager loading for tools called nearly every turn.'
                )
            else:
                advice = (
                    'move rarely-used tools off `"eager": true` (or set `"defer_loading": true`); '
                    'reserve eager loading for tools called nearly every turn.'
                )
            eager_preview = f" Eager tools (full schema every turn): {', '.join(eager_tools[:6])}{'...' if len(eager_tools) > 6 else ''} — {advice}"
        else:
            eager_preview = f" All {lazy_count} server(s) are lazy-loaded/deferred by default (name-list overhead only)."
        if deferred_tools:
            eager_preview += f" Deferred tools (`defer_loading: true`): {len(deferred_tools)}."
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


def _pop_pending_warning_items(conv_id: Any) -> list[tuple[str, str]]:
    """Pop queued warnings as (category, message) pairs so undelivered ones can be re-queued."""
    if not conv_id or not hasattr(tl, "pop_pending_warnings"):
        return []
    try:
        raw = tl.pop_pending_warnings(str(conv_id)) or []
        out: list[tuple[str, str]] = []
        for item in raw:
            if isinstance(item, dict):
                msg = str(item.get("message") or "").strip()
                cat = str(item.get("category") or "general")
            else:
                msg = str(item or "").strip()
                cat = "general"
            if msg:
                out.append((cat, msg))
        return out
    except Exception:
        return []


def _pop_pending_warnings(conv_id: Any) -> list[str]:
    return [msg for _, msg in _pop_pending_warning_items(conv_id)]


def _queue_warning(conv_id: Any, category: str, message: str) -> None:
    if not conv_id or not hasattr(tl, "queue_pending_warning"):
        return
    try:
        tl.queue_pending_warning(str(conv_id), category, message)
    except Exception:
        pass


def _check_swarm_worker_health(
    conv_id: str | None,
    tpath: str | None,
    *,
    swarm_members: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """O(1) check of active swarm worker telemetry from pattern_state_path()."""
    if not conv_id:
        return []
    try:
        if swarm_members is None:
            _, members = tm.extract_swarm_members_from_transcript(
                transcript_path=tpath, conversation_id=conv_id
            )
        else:
            members = swarm_members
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
    with sl.file_lock(str(stamp) + ".lock"):
        try:
            if stamp.is_symlink():
                stamp.unlink()
        except OSError:
            return False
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


_SUBAGENT_HINTS = (
    "invoke_subagent",
    "manage_subagents",
    "swarm",
    "sender=",
    "Created the following subagent",
)
_SUBAGENT_NESTED_KEYS = ("tool_calls", "toolCalls", "toolCall", "tool_call", "args", "result", "output")


def _subagent_text_of(node: dict[str, Any]) -> str | None:
    """Cheap pre-filter: return searchable text for nodes that mention subagent tools, else None.

    Avoids json.dumps of every node (planner nodes carry large thinking/content fields): only top-level
    strings and the small tool-call containers are inspected.
    """
    parts: list[str] = []
    for key, val in node.items():
        if isinstance(val, str):
            parts.append(val)
        elif key in _SUBAGENT_NESTED_KEYS and isinstance(val, (dict, list)):
            try:
                parts.append(json.dumps(val, ensure_ascii=True))
            except (TypeError, ValueError):
                continue
    text = "\n".join(parts)
    if not any(h in text for h in _SUBAGENT_HINTS):
        return None
    return text


def _extract_subagent_ids_from_nodes(
    nodes: list[dict[str, Any]],
    *,
    conversation_id: str | None = None,
    swarm_members: dict[str, dict[str, Any]] | None = None,
    max_nodes: int = 400,
) -> list[str]:
    """Extract child subagent/swarm conversation IDs from already-loaded nodes without re-reading disk."""
    found: list[str] = []
    seen: set[str] = set()
    if swarm_members:
        for cid in swarm_members:
            if cid != conversation_id and cid not in seen:
                seen.add(cid)
                found.append(cid)
    for node in reversed(nodes[-max_nodes:]):
        if not isinstance(node, dict):
            continue
        raw_str = _subagent_text_of(node)
        if raw_str is not None:
            for match in tm._SUBAGENT_ID_RE.findall(raw_str):
                if match != conversation_id and match not in seen:
                    seen.add(match)
                    found.append(match)
            if "sender=" in raw_str:
                for match in tm._SUBAGENT_SENDER_RE.findall(raw_str):
                    if match != conversation_id and match not in seen:
                        seen.add(match)
                        found.append(match)
    return found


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
                            "STOP: This subagent was previously killed via manage_subagents or swarm and appears "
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
    has_subagents = has_swarm or (
        (not is_sub)
        and bool(
            tm.extract_subagent_ids_from_transcript(
                transcript_path=tpath,
                conversation_id=conv_id,
                max_nodes=200,
            )
        )
    )

    metrics = tm.analyze_transcript(
        transcript_path=tpath,
        conversation_id=conv_id,
        use_cooldowns=True,
        include_live_idle_gap=True,
        include_subagents=has_subagents,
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
    _pending = _pop_pending_warning_items(conv_id)
    alerts.extend(msg for _, msg in _pending)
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
    _swarm_members: dict[str, dict[str, Any]] = {}
    if has_swarm:
        try:
            _, _swarm_members = tm.extract_swarm_members_from_transcript(
                transcript_path=tpath, conversation_id=conv_id
            )
        except Exception:
            _swarm_members = {}
        alerts.extend(
            _check_swarm_worker_health(
                str(conv_id) if conv_id else None,
                str(tpath) if tpath else None,
                swarm_members=_swarm_members,
            )
        )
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

        _resolved_tp = metrics.get("transcript_path")
        _cap_path = Path(str(_resolved_tp)) if _resolved_tp and Path(str(_resolved_tp)).is_file() else tm.find_transcript_path(
            conversation_id=str(conv_id) if conv_id else None,
            transcript_path=str(tpath) if tpath else None,
        )
        if _cap_path is not None:
            _all_nodes: list[dict[str, Any]] | None = None
            if not is_sub:
                try:
                    if _cap_path.stat().st_size <= 8 * 1024 * 1024:
                        # Fan-out detectors only look at recent launches; bound the json parse to the tail.
                        _all_nodes = lb.load_nodes(_cap_path, max_lines=_FANOUT_MAX_LINES)
                except OSError:
                    pass
            _cap_nodes = _all_nodes[-300:] if _all_nodes is not None else lb.load_nodes(_cap_path, max_lines=300)
            _rec = None
            try:
                _home = wh._antigravity_home()
                if _home is not None:
                    _rates, _stale = wh.load_rates(_home)
                    if (
                        _stale
                        and os.environ.get(_NO_BACKGROUND_REFRESH_ENV, "").strip().lower() not in ("1", "true", "yes", "on")
                        and _should_spawn_rates_refresh(_home)
                    ):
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

                _board_events: list[tuple[float, str]] = []
                if has_swarm and _swarm_members:
                    _name_to_cid = {
                        str(info.get("name") or "").strip(): cid
                        for cid, info in _swarm_members.items()
                        if isinstance(info, dict) and info.get("name")
                    }
                    _bstats = tm.extract_swarm_board_stats(
                        transcript_path=tpath,
                        conversation_id=str(conv_id) if conv_id else None,
                    )
                    for _bts, _bag in _bstats.get("board_events") or []:
                        _bcid = _name_to_cid.get(_bag)
                        if _bcid:
                            _board_events.append((_bts, _bcid))
                _events = fd.extract_events(_all_nodes, board_events=_board_events or None)
                alerts.extend(fd.fanout_alerts(_all_nodes, events=_events))
                _ib = wh.idle_budget(_events)
                if _ib:
                    alerts.append(_ib)
                if has_swarm or _events["launch_nodes"] or _events["worker_msgs"] or _events["churn"]:
                    _wids = _extract_subagent_ids_from_nodes(
                        _all_nodes,
                        conversation_id=str(conv_id) if conv_id else None,
                        swarm_members=_swarm_members,
                    )
                    _brain = _cap_path.parents[3] if len(_cap_path.parents) > 3 else None
                    if _wids and _brain is not None:
                        _reported = {w for _, w in _events["worker_msgs"]}
                        _worker_nodes = wh.preload_worker_nodes(_brain, _wids)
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
    # Dedup first, then prioritize/cap, so items past the cap are not lost behind already-seen ones.
    _eligible = set(alerts)
    _overflow: list[str] = []
    suppressed = (not alerts) or _should_suppress_repeated_pre_invocation(
        str(conv_id) if conv_id else None,
        alerts,
        max_alerts=_MAX_PRE_INVOCATION_ALERTS,
        overflow_out=_overflow,
    )
    # Popped pending warnings filtered out by invocationNum or capped out are re-queued, not lost
    # (ones dropped by dedup were already shown within the TTL).
    if _pending:
        _overflow_set = set(_overflow)
        for cat, msg in _pending:
            if msg not in _eligible or msg in _overflow_set:
                _queue_warning(conv_id, cat, msg)
    if suppressed:
        return {}
    body = "\n".join(f"- {a}" for a in alerts)
    header_parts = [
        f"Context: {metrics.get('total_context_tokens', 0):,} tokens",
        f"Cache hit: {metrics.get('cache_hit_pct', 0.0)}%",
        f"Model: {metrics.get('model') or 'unknown'}",
    ]
    if metrics.get("durable_ssd_hit"):
        header_parts.append("SSD restore: durable_ssd_hit")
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
    msg_text = f"<agy-scope>\n{header}\n{body}\n</agy-scope>"
    if os.environ.get("AGY_SCOPE_USER_ONLY") == "1":
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {"user_markdown": f"**AGY Scope** `{header}`\n{body}"},
                    }
                }
            ]
        }
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg_text
                }
            }
        ]
    }


def _decode_arg_value(key: str, val: Any) -> Any:
    """Undo Antigravity's per-arg JSON encoding ('"kill"' -> 'kill', 'true' -> True, '10' -> 10).

    Free-text keys only ever lose one string layer; list-valued keys may decode to lists. Anything that
    does not parse (or would turn into an unexpected container) is returned unchanged.
    """
    if not isinstance(val, str):
        return val
    raw = val.strip()
    if not raw:
        return val
    try:
        dec = json.loads(raw)
    except ValueError:
        return val
    if isinstance(dec, str):
        return dec
    if key in _TEXT_ARG_KEYS:
        return val
    if dec is None or isinstance(dec, (bool, int, float)):
        return dec
    if isinstance(dec, list) and key in _LIST_ARG_KEYS:
        return dec
    return val


def _decode_args(args: dict[str, Any]) -> dict[str, Any]:
    return {str(k): _decode_arg_value(str(k), v) for k, v in args.items()}


def _arg_bool(val: Any) -> bool:
    """Parse booleans that may arrive as True, 'true', '"false"', 1, ... ('false' is False, unlike bool('false'))."""
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().strip('"').strip().lower() in ("true", "1", "yes", "on")
    return False


def _extract_tool_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return (tool_name, args) with every arg value JSON-decoded once, centrally."""
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or payload.get("tool_name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else payload.get("tool_input") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    return tool_name, _decode_args(args)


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
        args.get("CodeContent")
        or args.get("Content")
        or args.get("content")
        or args.get("Replacement")
        or args.get("ReplacementContent")
        or ""
    )


def _tool_call_key(payload: dict[str, Any], tool_name: str, conv_id: Any) -> str:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tc_id = str(tc.get("id") or "").strip()
    if tc_id:
        return tc_id
    # No call id: disambiguate parallel calls of the same tool by their (decoded) args.
    _, args = _extract_tool_call(payload)
    digest = hashlib.sha1(
        json.dumps(args, sort_keys=True, default=str).encode("utf-8", errors="replace")
    ).hexdigest()[:12]
    return f"{conv_id or ''}:{tool_name}:{digest}"


_INFLIGHT_TTL_S = 3600.0
_INFLIGHT_MAX_ENTRIES = 64
_TIMINGS_KEEP_LINES = 200
_TIMINGS_TRIM_BYTES = 64 * 1024


def _load_inflight(p: Path) -> dict[str, list[float]]:
    """Load {key: [start_ts, ...]} (FIFO per key); accepts the legacy {key: start_ts} format."""
    try:
        raw = json.loads(p.read_text(encoding="utf-8", errors="replace")) if p.is_file() else {}
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    out: dict[str, list[float]] = {}
    for k, v in raw.items():
        vals = v if isinstance(v, list) else [v]
        keep = [float(t) for t in vals if isinstance(t, (int, float)) and not isinstance(t, bool) and (now - t) < _INFLIGHT_TTL_S]
        if keep:
            out[str(k)] = keep
    return out


def _record_inflight_tool_start(payload: dict[str, Any], tool_name: str, conv_id: Any) -> None:
    """Record a tool start under an inter-process lock + atomic replace (parallel PreToolUse calls)."""
    if not tool_name or tool_name not in POST_TOOL_USE_TOOLS:
        return  # PostToolUse never fires for it, so the entry could never be consumed
    key = _tool_call_key(payload, tool_name, conv_id)
    p = _companion_state_dir() / "inflight_tools.json"
    if p.is_symlink():
        return
    try:
        with sl.file_lock(str(p) + ".lock"):
            data = _load_inflight(p)
            data.setdefault(key, []).append(time.time())
            total = sum(len(v) for v in data.values())
            while total > _INFLIGHT_MAX_ENTRIES and data:
                oldest_k = min(data, key=lambda k: data[k][0])
                data[oldest_k].pop(0)
                if not data[oldest_k]:
                    data.pop(oldest_k)
                total -= 1
            tm._atomic_write_json(p, data, prefix=".agy_inflight_")
    except OSError:
        pass


def _append_tool_timing(timings_p: Path, rec: str) -> None:
    """Append-only (O_APPEND) under the lock; trim to the last N lines atomically once the file grows."""
    if timings_p.is_symlink():
        return
    try:
        with sl.file_lock(str(timings_p) + ".lock"):
            fd = os.open(str(timings_p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(rec + "\n")
            if timings_p.stat().st_size > _TIMINGS_TRIM_BYTES:
                lines = timings_p.read_text(encoding="utf-8", errors="replace").splitlines()[-_TIMINGS_KEEP_LINES:]
                tmp = timings_p.with_name(f".{timings_p.name}.{os.getpid()}.tmp")
                try:
                    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    sl.replace_with_retry(tmp, timings_p)
                finally:
                    try:
                        if tmp.exists():
                            tmp.unlink()
                    except OSError:
                        pass
    except OSError:
        pass


def _consume_inflight_tool_duration(payload: dict[str, Any], tool_name: str, conv_id: Any) -> float | None:
    if not tool_name:
        return None
    state_dir = _companion_state_dir()
    p = state_dir / "inflight_tools.json"
    if p.is_symlink() or not p.is_file():
        return None
    key = _tool_call_key(payload, tool_name, conv_id)
    start_ts: float | None = None
    try:
        with sl.file_lock(str(p) + ".lock"):
            data = _load_inflight(p)
            starts = data.get(key)
            if not starts:
                return None
            start_ts = starts.pop(0)
            if not starts:
                data.pop(key, None)
            tm._atomic_write_json(p, data, prefix=".agy_inflight_")
    except OSError:
        return None
    if start_ts is None:
        return None
    duration_ms = round(max(0.0, (time.time() - float(start_ts)) * 1000.0), 1)
    rec = json.dumps(
        {
            "ts": round(time.time(), 3),
            "conv_id": str(conv_id or ""),
            "tool": tool_name,
            "duration_ms": duration_ms,
        },
        ensure_ascii=True,
    )
    _append_tool_timing(state_dir / "tool_timings.jsonl", rec)
    return duration_ms


_LOOP_STREAK_DENY = 4
_LOOP_TRANSCRIPT_TAIL_LINES = 200


def _transcript_tool_names_tail(payload: dict[str, Any], conv_id: Any) -> list[str] | None:
    """Ordered tool-call names from the transcript tail (every tool, not only hook-matched ones), or None."""
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    try:
        import fanout_detectors as fd
        import latency_breakdown as lb

        path = tm.find_transcript_path(
            conversation_id=str(conv_id) if conv_id else None,
            transcript_path=str(tpath) if tpath else None,
        )
        if path is None:
            return None
        names: list[str] = []
        for node in lb.load_nodes(path, max_lines=_LOOP_TRANSCRIPT_TAIL_LINES):
            for tc in fd._tool_calls(node):
                name = str(tc.get("name") or "")
                if name:
                    names.append(name)
        return names or None
    except Exception:
        return None


def _loop_confirmed_by_transcript(payload: dict[str, Any], conv_id: Any, tool_name: str) -> bool:
    """The hook only sees matched tools, so `run_command X; grep_search; run_command X` looks identical to
    the streak counter. Confirm against the transcript: the trailing tool calls must all be ``tool_name``
    (no other tool in between). Without a readable transcript, trust the streak counter."""
    names = _transcript_tool_names_tail(payload, conv_id)
    if names is None:
        return True
    run = 0
    for name in reversed(names):
        if name != tool_name:
            break
        run += 1
    return run >= _LOOP_STREAK_DENY - 1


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
        return dict(_KILLED_SUBAGENT_DENY)

    if conv_id and tool_name and os.environ.get("AGY_ALLOW_LOOP") != "1":
        raw_sig = f"{tool_name}:{json.dumps(args, sort_keys=True, default=str)[:512]}"
        sig = hashlib.sha1(raw_sig.encode("utf-8", errors="replace")).hexdigest()
        try:
            streak = tl.record_and_check_tool_streak(str(conv_id), sig)
            if streak >= _LOOP_STREAK_DENY and _loop_confirmed_by_transcript(payload, conv_id, tool_name):
                try:
                    tl.record_guardrail_block("tool_loop", 4000)
                except Exception:
                    pass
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
            tool_name in {"write_file", "write_to_file"}
            and _arg_bool(args.get("Overwrite", args.get("overwrite")))
            and not _arg_bool(args.get("Append", args.get("append")))
            and os.environ.get("AGY_ALLOW_FULL_OVERWRITE") != "1"
        ):
            target_path = str(
                args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("file_path") or ""
            )
            if target_path and not os.path.isabs(os.path.expanduser(target_path)) and _workspace_path(payload):
                target_path = os.path.join(_workspace_path(payload), target_path)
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
            read_reason = _check_whole_file_read(tool_name, args, _workspace_path(payload))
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
        if not _arg_bool(args.get("IsDaemon")) and _DAEMON_CMD_RE.search(cmd):
            if os.environ.get("AGY_SCOPE_AUTO_DAEMON") == "1":
                _record_inflight_tool_start(payload, tool_name, conv_id)
                return {"decision": "allow", "overwrite": {"IsDaemon": True}}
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

    _record_inflight_tool_start(payload, tool_name, conv_id)
    return {}


def handle_post_tool_use(payload: dict[str, Any]) -> dict[str, Any]:
    tool_name, args = _extract_tool_call(payload)
    conv_id = payload.get("conversationId") or payload.get("conversation_id")
    tpath = payload.get("transcriptPath") or payload.get("transcript_path")
    _consume_inflight_tool_duration(payload, tool_name, conv_id)

    if tool_name == "manage_subagents":
        action = str(args.get("Action") or args.get("action") or "").strip().lower()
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
                    cid
                    for cid, info in swarm_members.items()
                    if info.get("name") == target_name
                    or str(info.get("name") or "").startswith(f"{target_name}-")
                ]
                if killed_ids:
                    tm.record_killed_subagents(killed_ids)

    elif tool_name == "run_command":
        if not _arg_bool(args.get("IsDaemon")):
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
                elif (
                    os.environ.get("AGY_ALLOW_NOISY_CMD") != "1"
                    and _NOISY_CMD_RE.search(cmd)
                    and not _PIPE_FILTER_RE.search(cmd)
                ):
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
        if os.environ.get("AGY_ALLOW_WHOLE_READ") != "1":
            read_warn = _check_whole_file_read(tool_name, args, _workspace_path(payload))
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
        _model = str(metrics.get("model") or "unknown")
        _recent = metrics.get("recent_turns")
        tl.record_new_turns(
            conv_id,
            _recent if isinstance(_recent, list) else [],
            fallback_model=_model,
        )
        tl.record_model_ceiling_observation(
            _model,
            tm._safe_int(metrics.get("total_context_tokens")),
            pre_compaction_tokens=metrics.get("pre_compaction_tokens"),
            conversation_id=conv_id,
            compaction_key=str(metrics.get("compaction_event_key") or ""),
        )
    return {}


_PRETOOL_DECISIONS = {"ask", "force_ask", "deny"}
_PRETOOL_WATCHDOG_S = 3.5
_EVENT_WATCHDOG_S = 4.0
_KILL_SWITCH_FILE = "hooks_disabled"
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# This plugin's own hook machinery: blocking edits to these can lock the user out of the fix. Only these exact
# paths qualify (any other project's hooks.json is an ordinary file).
_SELF_PROTECT_FILES = (_PLUGIN_ROOT / "hooks.json", _PLUGIN_ROOT / "scripts" / "hook_runner.py")


def _pretool_kill_switch_active() -> bool:
    if os.environ.get("AGY_HOOKS_DISABLED") == "1":
        return True
    try:
        for home in tm.candidate_antigravity_homes():
            if (home / _KILL_SWITCH_FILE).exists():
                return True
        return False
    except OSError:
        return False


def _is_self_protected_edit(tool_name: str, args: dict[str, Any], workspace: str | None = None) -> bool:
    if tool_name not in _EDIT_TOOLS:
        return False
    target = str(args.get("Path") or args.get("path") or args.get("file_path") or args.get("TargetFile") or "").strip()
    if not target:
        return False
    try:
        p = Path(os.path.expanduser(target))
        if not p.is_absolute():
            if not workspace:
                return False
            p = Path(os.path.expanduser(workspace)) / p
        resolved = p.resolve()
        return any(resolved == f.resolve() for f in _SELF_PROTECT_FILES)
    except (OSError, RuntimeError, ValueError):
        return False


def sanitize_pre_tool_use_response(resp: Any) -> dict[str, Any]:
    """Antigravity reads `{}`, empty stdout-on-error and reason-less denials as `denied by pre-tool hook:` (empty reason).

    No opinion -> {} here, which the caller turns into NO stdout. Non-empty results always carry a reason.
    """
    if not isinstance(resp, dict) or not resp:
        return {}
    decision = str(resp.get("decision") or "").strip().lower()
    overwrite = resp.get("overwrite")
    if decision == "allow" and isinstance(overwrite, dict) and overwrite:
        return {"decision": "allow", "overwrite": overwrite}
    if decision not in _PRETOOL_DECISIONS:
        return {}
    reason = str(resp.get("reason") or "").strip() or f"AGY Scope flagged this tool call ({decision})."
    out: dict[str, Any] = {"decision": decision, "reason": reason}
    if isinstance(overwrite, dict) and overwrite:
        out["overwrite"] = overwrite
    return out


_KILLED_SUBAGENT_DENY = {
    "decision": "deny",
    "reason": (
        "AGY Scope: This subagent was previously killed via manage_subagents or swarm. "
        "Blocking tool execution to prevent auto-resume quota burn (#208251)."
    ),
}


def _start_watchdog(seconds: float, fallback: dict[str, Any] | None):
    """Exit 0 before the host's 5 s hook timeout, printing ``fallback`` (if any) unless output was already sent."""
    def _fire() -> None:
        try:
            with _EMIT_LOCK:
                if fallback is not None and not _EMITTED[0]:
                    sys.stdout.write(json.dumps(fallback, ensure_ascii=True) + "\n")
                    sys.stdout.flush()
                _EMITTED[0] = True
        except BaseException:  # noqa: BLE001
            pass
        os._exit(0)

    watchdog = threading.Timer(seconds, _fire)
    watchdog.daemon = True
    watchdog.start()
    return watchdog


def _run_pre_tool_use() -> None:
    """PreToolUse entrypoint: exit 0 within the host's 5 s timeout and print nothing unless blocking with a reason."""
    # stdin that never closes would otherwise hang past the host timeout, which surfaces as an empty-reason deny
    watchdog = _start_watchdog(_PRETOOL_WATCHDOG_S, None)
    try:
        payload = _read_stdin_json()
        payload = payload if isinstance(payload, dict) else {}
        tool_name, args = _extract_tool_call(payload)
        if _pretool_kill_switch_active():
            return
        if _is_self_protected_edit(tool_name, args, _workspace_path(payload)):
            # Never block repairs to the plugin's own hooks, but a killed subagent stays blocked regardless.
            conv_id = payload.get("conversationId") or payload.get("conversation_id")
            if tm.is_killed_subagent(conv_id):
                _emit(dict(_KILLED_SUBAGENT_DENY))
            return
        resp = sanitize_pre_tool_use_response(handle_pre_tool_use(payload))
        if resp:
            _emit(resp)
    except BaseException:  # noqa: BLE001 - a guard bug must never brick the agent loop
        pass
    finally:
        watchdog.cancel()


def main() -> None:
    _ensure_utf8_stdio()
    with _EMIT_LOCK:
        _EMITTED[0] = False
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if _pretool_kill_switch_active():
            if event == "PreToolUse":
                return
            if event == "Stop":
                _emit({"decision": "allow"})
            else:
                _emit({})
            return
        if event == "PreToolUse":
            _run_pre_tool_use()
            return
        watchdog = _start_watchdog(_EVENT_WATCHDOG_S, {"decision": "allow"} if event == "Stop" else {})
        try:
            _dispatch_event(event)
        finally:
            watchdog.cancel()
    except Exception as exc:  # noqa: BLE001 - fail-open so a hook bug never crashes Antigravity
        try:
            import diagnostics as _diag

            _diag.record_error(f"hook:{event or 'unknown'}", exc)
        except Exception:
            pass
        if event != "PreToolUse":
            try:
                _emit({"decision": "allow"} if event == "Stop" else {})
            except Exception:
                pass


def _dispatch_event(event: str) -> None:
    payload = _read_stdin_json()

    if event == "SessionStart":
        _emit(handle_session_start(payload))
    elif event == "PreInvocation":
        _emit(handle_pre_invocation(payload))
    elif event == "PostInvocation":
        _emit(handle_post_invocation(payload))
    elif event == "PostToolUse":
        _emit(handle_post_tool_use(payload))
    elif event == "Stop":
        try:
            import quota_collector as qc

            qc.poll_and_record_quota(min_poll_interval_s=15.0, timeout_s=0.5)
        except Exception:
            pass
        _emit({"decision": "allow"})
    else:
        _emit({})


if __name__ == "__main__":
    main()
