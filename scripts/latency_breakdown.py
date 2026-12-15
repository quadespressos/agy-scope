"""Latency breakdown and model-capacity (HTTP 503) tracking from transcript.jsonl.

Stdlib only (plus transcript_metrics for the shared tail reader and timestamp parser, imported lazily
so hot hook paths that only need network_hang_risk() do not pay for loading it).
Pure functions over parsed nodes so they are easy to test.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

_CAPACITY_RE = re.compile(r"No capacity available for model ([\w.\-]+)")
_HTTP_RE = re.compile(r"HTTP (\d{3})")
_RETRY_RE = re.compile(r"attempt (\d+)")

# Gaps longer than this between two consecutive steps are reported individually.
LONG_GAP_S = 60.0
# A run_command-style step slower than this gets flagged as likely un-backgrounded.
SLOW_TOOL_S = 60.0
# Rolling window for the live PreInvocation capacity warning.
CAPACITY_WINDOW_S = 600.0
CAPACITY_WARN_COUNT = 3
# Thresholds for disaggregated prefill-bound vs. decode-bound vs. tiered-rehydration classification.
PREFILL_BOUND_INPUT_TOKENS = 15_000
DECODE_BOUND_OUTPUT_TOKENS = 1_500
REHYDRATION_CACHE_TOKENS = 15_000
REHYDRATION_MIN_GAP_S = 300.0
# No single model/tool/system gap is plausibly longer than this: a longer gap is the session sitting
# idle (laptop asleep, user away, agent finished without a USER_INPUT step) and is counted as user_idle
# so wall-clock idle never inflates model or system time.
MAX_ACTIVE_GAP_S = 1800.0

# Real transcripts mark user turns as type USER_INPUT with source USER_EXPLICIT; older fixtures and
# exports use type USER_EXPLICIT. Both are user turns.
_USER_TYPES = frozenset({"USER_INPUT", "USER_EXPLICIT"})

_CATEGORY = {
    "PLANNER_RESPONSE": "model_thinking",
    # Gap after a user turn = time until the model's first step (prompt processing / first token).
    "USER_INPUT": "model_thinking",
    "USER_EXPLICIT": "model_thinking",
    "GENERIC": "tool_time",
    "ERROR_MESSAGE": "error_retry",
    "SYSTEM_MESSAGE": "system",
}


def _parse_ts(value: Any) -> float | None:
    """Epoch seconds for an ISO/epoch timestamp (naive ISO is UTC); see transcript_metrics.parse_timestamp."""
    import transcript_metrics as tm

    return tm.parse_timestamp(value)


def _safe_int(value: Any) -> int:
    import transcript_metrics as tm

    return tm._safe_int(value)


def is_user_turn(node: dict[str, Any]) -> bool:
    """True for a real user message (type USER_INPUT/USER_EXPLICIT, or source USER_EXPLICIT on a non-system step)."""
    ntype = node.get("type")
    if ntype in _USER_TYPES:
        return True
    return node.get("source") == "USER_EXPLICIT" and ntype not in ("SYSTEM_MESSAGE", "CHECKPOINT", "ERROR_MESSAGE")


def load_nodes(path: str | Path, *, max_lines: int = 20000) -> list[dict[str, Any]]:
    """Load up to the most recent max_lines JSON objects from a transcript, oldest first.

    Reads backward from EOF in bounded chunks, so a small max_lines on a huge transcript stays cheap.
    """
    nodes: list[dict[str, Any]] = []
    if max_lines <= 0:
        return nodes
    import transcript_metrics as tm

    try:
        p = Path(path)
        if p.is_symlink():
            p = p.resolve()
        for node in tm.iter_jsonl_backward(p):
            nodes.append(node)
            if len(nodes) >= max_lines:
                break
    except OSError:
        return []
    nodes.reverse()
    return nodes


def parse_error(node: dict[str, Any]) -> dict[str, Any] | None:
    """Return {model, http, attempt, capacity, timeout} for an API error node, else None.

    ERROR_MESSAGE nodes are read from `error` (or `content`). Other step types (e.g. a GENERIC step with
    status ERROR whose model call hit "No capacity available ... HTTP 503") are read from their `error`
    field only, and only when it names an HTTP/capacity failure; their `content` is tool/model text that
    may merely quote such a message.
    """
    ntype = node.get("type")
    if ntype == "ERROR_MESSAGE":
        text = str(node.get("error") or node.get("content") or "")
    else:
        err = node.get("error")
        if not isinstance(err, str) or not err:
            return None
        if not (_CAPACITY_RE.search(err) or _HTTP_RE.search(err)):
            return None
        text = err
    cap = _CAPACITY_RE.search(text)
    http = _HTTP_RE.search(text)
    att = _RETRY_RE.search(text)
    return {
        "model": cap.group(1) if cap else "unknown",
        "http": int(http.group(1)) if http else None,
        "attempt": int(att.group(1)) if att else None,
        "capacity": bool(cap),
        "timeout": "timeout" in text.lower() or "deadline" in text.lower(),
    }


def _node_token_counts(node: dict[str, Any]) -> tuple[int, int, int]:
    """Return (input_tokens, cache_read_tokens, output_tokens) for a transcript node."""
    usage = node.get("usage") if isinstance(node.get("usage"), dict) else {}
    inp = _safe_int(node.get("input_tokens") if "input_tokens" in node else usage.get("input_tokens"))
    cached = _safe_int(
        node.get("cache_read_tokens") if "cache_read_tokens" in node else usage.get("cache_read_tokens")
    )
    out = _safe_int(node.get("output_tokens") if "output_tokens" in node else usage.get("output_tokens"))
    return inp, cached, out


def analyze_latency(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Split wall-clock time between consecutive steps by the type of the earlier step.

    The gap that ends at a user turn is user think/idle time, whatever came before it. Any other gap longer
    than MAX_ACTIVE_GAP_S is also idle (user_idle), never model/tool/system time.
    """
    import transcript_metrics as tm

    parse_ts = tm.parse_timestamp
    totals: Counter[str] = Counter()
    long_gaps: list[dict[str, Any]] = []
    errors_by_model: Counter[str] = Counter()
    error_time_by_model: Counter[str] = Counter()
    timeouts = 0
    prefill_turns = 0
    prefill_s = 0.0
    decode_turns = 0
    decode_s = 0.0
    rehydration_hits = 0
    last_planner_ts: float | None = None
    idle_gaps = 0
    first_ts = last_ts = None
    prev_ts: float | None = None
    prev: dict[str, Any] | None = None

    for node in nodes:
        raw_ts = parse_ts(node.get("created_at") or node.get("createdAt"))
        if raw_ts is None:
            continue
        # Clamp to a monotonic clock: transcripts interleave out-of-order steps (parallel tool calls,
        # subagent results). Measuring the next gap from an earlier out-of-order timestamp would count the
        # same wall-clock span twice, so category seconds summed to more than wall_s (pct > 100%).
        ts = raw_ts if prev_ts is None else max(raw_ts, prev_ts)
        if first_ts is None:
            first_ts = ts
        last_ts = ts
        if prev is not None and prev_ts is not None:
            gap = max(0.0, ts - prev_ts)
            if is_user_turn(node) or gap > MAX_ACTIVE_GAP_S:
                cat = "user_idle"
                if gap > MAX_ACTIVE_GAP_S:
                    idle_gaps += 1
            else:
                cat = _CATEGORY.get(str(prev.get("type")), "other")
            totals[cat] += gap
            if prev.get("type") == "PLANNER_RESPONSE" and cat != "user_idle":
                inp, cached, out = _node_token_counts(prev)
                if inp >= PREFILL_BOUND_INPUT_TOKENS and inp > out * 4:
                    prefill_turns += 1
                    prefill_s += gap
                elif out >= DECODE_BOUND_OUTPUT_TOKENS and inp < PREFILL_BOUND_INPUT_TOKENS:
                    decode_turns += 1
                    decode_s += gap
                planner_gap = (prev_ts - last_planner_ts) if last_planner_ts is not None else 0.0
                if cached >= REHYDRATION_CACHE_TOKENS and planner_gap > REHYDRATION_MIN_GAP_S and inp < 5_000:
                    rehydration_hits += 1
            if prev.get("type") == "PLANNER_RESPONSE":
                last_planner_ts = prev_ts
            perr = parse_error(prev)
            if perr and (perr["capacity"] or perr["http"] in (429, 503, 529)):
                errors_by_model[perr["model"]] += 1
                if cat != "user_idle":
                    error_time_by_model[perr["model"]] += gap
                timeouts += 1 if perr["timeout"] else 0
            if gap >= LONG_GAP_S:
                long_gaps.append(
                    {
                        "gap_s": round(gap),
                        "after_step": prev.get("step_index"),
                        "after_type": prev.get("type"),
                        "category": cat,
                    }
                )
        prev, prev_ts = node, ts

    # The final node is not attributed (no following timestamp); count its error if any.
    if prev is not None:
        perr = parse_error(prev)
        if perr and (perr["capacity"] or perr["http"] in (429, 503, 529)):
            errors_by_model[perr["model"]] += 1
            timeouts += 1 if perr["timeout"] else 0

    wall = (last_ts - first_ts) if first_ts is not None and last_ts is not None else 0.0
    if prefill_s > decode_s * 1.5 and prefill_turns > 0:
        dominant = "prefill"
    elif decode_s > prefill_s * 1.5 and decode_turns > 0:
        dominant = "decode"
    else:
        dominant = "balanced"
    return {
        "wall_s": round(wall),
        "seconds_by_category": {k: round(v) for k, v in totals.items()},
        "pct_by_category": {k: round(100.0 * v / wall, 1) for k, v in totals.items()} if wall > 0 else {},
        "capacity_errors_by_model": dict(errors_by_model),
        "error_retry_s_by_model": {k: round(v) for k, v in error_time_by_model.items()},
        "timeouts": timeouts,
        "idle_gaps": idle_gaps,
        "long_gaps": long_gaps[:25],
        "inference_profile": {
            "prefill_bound_turns": prefill_turns,
            "prefill_bound_s": round(prefill_s, 1),
            "decode_bound_turns": decode_turns,
            "decode_bound_s": round(decode_s, 1),
            "rehydration_hits": rehydration_hits,
            "dominant_bottleneck": dominant,
        },
    }


def recent_capacity_errors(
    nodes: list[dict[str, Any]], *, now: float | None = None, window_s: float = CAPACITY_WINDOW_S
) -> dict[str, dict[str, Any]]:
    """Per-model capacity-error counts inside the last window_s seconds."""
    now = time.time() if now is None else now
    out: dict[str, dict[str, Any]] = {}
    for node in nodes:
        perr = parse_error(node)
        if not perr or not perr["capacity"]:
            continue
        ts = _parse_ts(node.get("created_at") or node.get("createdAt"))
        if ts is None or now - ts > window_s:
            continue
        rec = out.setdefault(perr["model"], {"count": 0, "max_attempt": 0})
        rec["count"] += 1
        rec["max_attempt"] = max(rec["max_attempt"], perr["attempt"] or 0)
    return out


def capacity_warning(
    nodes: list[dict[str, Any]],
    *,
    now: float | None = None,
    current_model: str = "",
    recommendation: str | None = None,
) -> str | None:
    """One-line PreInvocation alert when a model is repeatedly out of capacity."""
    recent = recent_capacity_errors(nodes, now=now)
    bad = {m: r for m, r in recent.items() if r["count"] >= CAPACITY_WARN_COUNT}
    if not bad:
        return None
    worst, rec = max(bad.items(), key=lambda kv: kv[1]["count"])
    mins = int(CAPACITY_WINDOW_S // 60)
    tail = f" Lowest local error rate: {recommendation}." if recommendation else ""
    return (
        f"Capacity: {worst} returned {rec['count']} HTTP 503s in the last {mins} min "
        f"(each retry stalls about 60s). Consider a different model for workers and fewer "
        f"parallel subagents.{tail}"
    )


def slow_tool_calls(nodes: list[dict[str, Any]], *, threshold_s: float = SLOW_TOOL_S) -> list[dict[str, Any]]:
    """GENERIC steps followed by a gap >= threshold_s (approximation of tool duration)."""
    out: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    prev_ts: float | None = None
    for node in nodes:
        ts = _parse_ts(node.get("created_at") or node.get("createdAt"))
        if ts is None:
            continue
        if prev is not None and prev_ts is not None and prev.get("type") == "GENERIC" and not is_user_turn(node):
            # A gap ending at a user turn, or longer than MAX_ACTIVE_GAP_S, is idle time, not tool time.
            if threshold_s <= ts - prev_ts <= MAX_ACTIVE_GAP_S:
                out.append({"step": prev.get("step_index"), "seconds": round(ts - prev_ts)})
        prev, prev_ts = node, ts
    return out


def format_report(result: dict[str, Any]) -> str:
    lines = [f"Wall time: {result['wall_s']}s"]
    secs = result["seconds_by_category"]
    pct = result["pct_by_category"]
    for cat in sorted(secs, key=lambda c: -secs[c]):
        lines.append(f"  {cat}: {secs[cat]}s ({pct.get(cat, 0)}%)")
    if result["capacity_errors_by_model"]:
        lines.append("Capacity/API errors by model:")
        for m, n in sorted(result["capacity_errors_by_model"].items(), key=lambda kv: -kv[1]):
            lines.append(f"  {m}: {n} errors, {result['error_retry_s_by_model'].get(m, 0)}s in retries")
    sub_cap = result.get("subagent_capacity_errors_by_model") or {}
    if sub_cap:
        sub_retry = result.get("subagent_error_retry_s_by_model") or {}
        lines.append("Subagent capacity/API errors by model:")
        for m, n in sorted(sub_cap.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {m}: {n} errors, {sub_retry.get(m, 0)}s in retries")
    if result["long_gaps"]:
        lines.append(f"Gaps >= {int(LONG_GAP_S)}s: {len(result['long_gaps'])}")
    slow = result.get("slow_tool_calls") or []
    if slow:
        sample = ", ".join(f"step {s.get('step')} ({s.get('seconds')}s)" for s in slow[:5])
        lines.append(f"Slow tool calls (>= {int(SLOW_TOOL_S)}s): {len(slow)} ({sample})")
    prof = result.get("inference_profile") or {}
    if prof.get("prefill_bound_turns") or prof.get("decode_bound_turns") or prof.get("rehydration_hits"):
        lines.append(
            f"Inference profile ({prof.get('dominant_bottleneck', 'balanced')}): "
            f"{prof.get('prefill_bound_turns', 0)} prefill-bound ({prof.get('prefill_bound_s', 0)}s), "
            f"{prof.get('decode_bound_turns', 0)} decode-bound ({prof.get('decode_bound_s', 0)}s), "
            f"{prof.get('rehydration_hits', 0)} tiered-cache rehydration hits"
        )
    return "\n".join(lines)


_NET_CMD_RE = re.compile(
    r"(?:^|[;&|(\n]\s*)(?:(?:sudo|env|nohup|nice)\s+(?:\S+=\S+\s+)*)*"
    r"(curl|wget|ping|traceroute|mtr|speedtest(?:-cli)?|nslookup|dig|"
    r"pip3?\s+download|pip3?\s+install|npm\s+(?:install|i|ci)|git\s+(?:clone|fetch|pull)|"
    r"ip\s+-6\s+route|iperf3?)\b",
    re.IGNORECASE,
)
_NET_TIMEOUT_RE = re.compile(
    r"(?:^|[;&|(\s])timeout\s+\S+|--max-time\b|--connect-timeout\b|\s-m\s*\d|\s-W\s*\d|\s-c\s*\d|"
    r"--timeout\b|--read-timeout\b|--tries\b",
    re.IGNORECASE,
)


def network_hang_risk(command: str, *, is_daemon: bool = False) -> str | None:
    """Advisory when a network command has no timeout and is not backgrounded.

    Slow log evidence: network probes ran 60s to 216s per call.
    """
    if is_daemon or not command:
        return None
    m = _NET_CMD_RE.search(command)
    if not m or _NET_TIMEOUT_RE.search(command):
        return None
    tool = " ".join(m.group(1).split())
    return (
        f"Network timeout: '{tool}' ran without a timeout and without IsDaemon. Network commands in this log "
        f"stalled for 60-216s. Prefix with `timeout 30` (or --max-time / -m), or run with IsDaemon: true."
    )
