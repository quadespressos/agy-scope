"""Worker health and model-reliability helpers for AGY Scope.

- stalled_workers: workers whose transcript has gone quiet (stream idle timeout is 10 min).
- trivial_workers: workers that finished in under a minute with no edits (over-delegation).
- idle_budget: share of the parent's active time spent blocked on workers.
- model error rates: per-model 503 rate computed from local transcripts, cached on disk,
  used to recommend a model in capacity warnings.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import latency_breakdown as lb

STALL_S = 120.0
STALL_MAX_S = 3600.0
TRIVIAL_MAX_S = 60.0
IDLE_BUDGET_PCT = 70.0
IDLE_BUDGET_MIN_S = 300.0
ACTIVE_GAP_CAP_S = 900.0
RATES_TTL_S = 24 * 3600.0
RATES_MIN_STEPS = 100
_EDIT_NAMES = {"edit_file", "write_file", "write_to_file", "replace_file_content", "multi_replace_file_content"}
_REPORT_TOOLS = {"send_message", "post_message", "swarm_wait"}
_SWARM_TOOLS = {"post_message", "swarm_wait", "read_board", "swarm"}


def _worker_transcript(brain: Path, wid: str) -> Path:
    return brain / wid / ".system_generated" / "logs" / "transcript.jsonl"


def _tool_calls(node: dict[str, Any]) -> list[dict[str, Any]]:
    raw = node.get("tool_calls")
    if raw is None:
        raw = node.get("toolCalls")
    if not isinstance(raw, list):
        return []
    return [tc for tc in raw if isinstance(tc, dict)]


def _created_at(node: dict[str, Any]) -> Any:
    val = node.get("created_at")
    return val if val is not None else node.get("createdAt")


def _tool_names(node: dict[str, Any]) -> list[str]:
    return [str(tc.get("name")) for tc in _tool_calls(node) if tc.get("name")]


def _is_swarm_worker(nodes: list[dict[str, Any]]) -> bool:
    for n in nodes:
        if any(name in _SWARM_TOOLS for name in _tool_names(n)):
            return True
        content = str(n.get("content") or "")
        if "<swarm_worker>" in content or "[swarm]" in content:
            return True
    return False


def preload_worker_nodes(
    brain: Path, worker_ids: list[str], *, max_lines: int = 2000
) -> dict[str, list[dict[str, Any]]]:
    """Load each worker transcript at most once into a dict keyed by worker id."""
    out: dict[str, list[dict[str, Any]]] = {}
    for wid in worker_ids:
        if wid not in out:
            out[wid] = lb.load_nodes(_worker_transcript(brain, wid), max_lines=max_lines)
    return out


def worker_finished(nodes: list[dict[str, Any]]) -> bool:
    """True when the worker's last planner step has no tool calls (final answer) or it already
    sent its report (send_message/post_message/swarm_wait) and nothing but a result/ack followed."""
    last_planner = None
    for n in reversed(nodes):
        if n.get("type") == "PLANNER_RESPONSE":
            last_planner = n
            break
    if last_planner is None:
        return False
    names = _tool_names(last_planner)
    return not names or any(name in _REPORT_TOOLS for name in names)


def _delivered_report(nodes: list[dict[str, Any]]) -> bool:
    return any(
        name in _REPORT_TOOLS
        for n in nodes
        if n.get("type") == "PLANNER_RESPONSE"
        for name in _tool_names(n)
    )


def stalled_workers(
    brain: Path,
    worker_ids: list[str],
    *,
    now: float | None = None,
    reported: set[str] | None = None,
    worker_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> str | None:
    now = time.time() if now is None else now
    stalled: list[tuple[str, float, bool]] = []
    for wid in dict.fromkeys(worker_ids):
        if reported and wid in reported:
            continue
        p = _worker_transcript(brain, wid)
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if STALL_S <= age <= STALL_MAX_S:
            nodes = (
                worker_nodes[wid]
                if worker_nodes is not None and wid in worker_nodes
                else lb.load_nodes(p, max_lines=2000)
            )
            if worker_finished(nodes):
                continue  # completed and reported; quiet is expected
            stalled.append((wid, age, _is_swarm_worker(nodes)))
    if not stalled:
        return None
    wid, age, is_swarm = max(stalled, key=lambda x: x[1])
    check_hint = (
        "check it with swarm/read_board or message it before waiting longer."
        if is_swarm
        else "check it with manage_subagents or message it before waiting longer."
    )
    return (
        f"Stalled worker: {len(stalled)} worker transcript(s) quiet for over {int(STALL_S // 60)} min "
        f"(longest {wid[:8]}, {int(age // 60)}m{int(age % 60)}s). The stream timeout is 10 min; "
        f"{check_hint}"
    )


TRIVIAL_MAX_TOOL_CALLS = 2


def trivial_workers(
    brain: Path,
    worker_ids: list[str],
    *,
    reported: set[str] | None = None,
    worker_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> str | None:
    """Fast no-edit workers. Read-only research that delivered a real report (more than
    TRIVIAL_MAX_TOOL_CALLS tool calls) is legitimate and not counted."""
    trivial: list[str] = []
    for wid in dict.fromkeys(worker_ids):
        nodes = (
            worker_nodes[wid]
            if worker_nodes is not None and wid in worker_nodes
            else lb.load_nodes(_worker_transcript(brain, wid), max_lines=2000)
        )
        if len(nodes) < 3:
            continue
        t0 = lb._parse_ts(_created_at(nodes[0]))
        t1 = lb._parse_ts(_created_at(nodes[-1]))
        if t0 is None or t1 is None or t1 - t0 > TRIVIAL_MAX_S:
            continue
        edits = sum(1 for n in nodes for tc in _tool_calls(n) if tc.get("name") in _EDIT_NAMES)
        if edits:
            continue
        calls = sum(len(_tool_names(n)) for n in nodes)
        legit_research = _delivered_report(nodes) or bool(reported and wid in reported)
        if legit_research and calls > TRIVIAL_MAX_TOOL_CALLS:
            continue
        trivial.append(wid[:8])
    if len(trivial) < 2:
        return None
    return (
        f"Trivial workers: {len(trivial)} workers ({', '.join(trivial[:4])}) finished in under "
        f"{int(TRIVIAL_MAX_S)}s with no edits. Startup cost likely exceeded the work; do small lookups inline."
    )


THRASH_MIN_EDITS = 12
THRASH_MIN_CALLS = 25


def loop_thrash_workers(
    brain: Path,
    worker_ids: list[str],
    *,
    reported: set[str] | None = None,
    worker_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> str | None:
    """Detect active workers with high edit/tool churn that haven't finished or reported yet."""
    thrashing: list[tuple[str, int, int]] = []
    for wid in dict.fromkeys(worker_ids):
        if reported and wid in reported:
            continue
        nodes = (
            worker_nodes[wid]
            if worker_nodes is not None and wid in worker_nodes
            else lb.load_nodes(_worker_transcript(brain, wid), max_lines=2000)
        )
        if not nodes or worker_finished(nodes):
            continue
        edits = 0
        calls = 0
        for n in nodes:
            for tc in _tool_calls(n):
                calls += 1
                if tc.get("name") in _EDIT_NAMES:
                    edits += 1
        if edits >= THRASH_MIN_EDITS and calls >= THRASH_MIN_CALLS:
            thrashing.append((wid[:8], edits, calls))
    if not thrashing:
        return None
    sample = ", ".join(f"{w} ({e} edits/{c} calls)" for w, e, c in thrashing[:3])
    return (
        f"Loop thrash: {len(thrashing)} worker(s) ({sample}) have high edit churn without finishing. "
        f"Check if they are stuck in a noisy inner loop and consider reverting or resetting."
    )


def idle_budget(events: dict[str, Any]) -> str | None:
    """events from fanout_detectors.extract_events; idle = launch -> next worker message."""
    launches = events["launch_nodes"]
    msgs = sorted(ts for ts, _ in events["worker_msgs"])
    if not launches or not msgs:
        return None
    intervals: list[tuple[float, float]] = []
    for ln in launches:
        nxt = next((m for m in msgs if m >= ln["ts"]), None)
        if nxt is not None:
            end_ts = min(nxt, ln["ts"] + ACTIVE_GAP_CAP_S)
            if end_ts > ln["ts"]:
                intervals.append((ln["ts"], end_ts))
    intervals.sort()
    merged: list[list[float]] = []
    for start_ts, end_ts in intervals:
        if merged and start_ts <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end_ts)
        else:
            merged.append([start_ts, end_ts])
    idle = sum(end_ts - start_ts for start_ts, end_ts in merged)
    all_ts = sorted([ln["ts"] for ln in launches] + msgs)
    active = sum(min(b - a, ACTIVE_GAP_CAP_S) for a, b in zip(all_ts, all_ts[1:]))
    if active <= 0 or idle < IDLE_BUDGET_MIN_S:
        return None
    pct = 100.0 * min(idle, active) / active
    if pct < IDLE_BUDGET_PCT:
        return None
    return (
        f"Idle budget: the parent spent about {int(pct)}% of its active time ({int(idle // 60)} min) blocked on "
        f"workers. Overlap other work while they run, or split into smaller parallel pieces."
    )


# ---- per-model reliability -------------------------------------------------

_EFFORT_SUFFIX_RE = re.compile(r"[-_](?:xhigh|minimal|medium|high|low)$", re.IGNORECASE)


def _normalize_model_name(model: str) -> str:
    """Strip trailing effort/thinking suffixes so capacity errors join to step counts."""
    return _EFFORT_SUFFIX_RE.sub("", (model or "").strip())


def compute_model_error_rates(
    brain: Path,
    *,
    max_bytes: int = 12 * 1024 * 1024,
    max_files: int | None = None,
) -> dict[str, dict[str, Any]]:
    """Per-model capacity-error rates from local transcripts.

    Two kinds of model call are counted:
    - planner turns: PLANNER_RESPONSE steps (by `model`) and ERROR_MESSAGE capacity errors (failed turns);
    - tool backends: a tool such as search_web or generate_image calls its own model (search_web uses
      gemini-3.5-flash-lite). Its 503s land on the GENERIC tool step, so the model never has planner steps.
      Each such error is matched to its tool call by position (the GENERIC steps after a planner step follow
      its tool_calls order), and every call of that tool counts as an attempt on the backend model.

    `steps` = planner steps + backend tool calls, `errors` = planner + tool errors, so errors never exceed
    attempts and per100 stays coherent. planner_steps/tool_calls/tool_errors/tools/attempts break it down;
    recommend_model only considers planner_steps (a tool backend is not a selectable model).
    """
    planner_steps: dict[str, int] = {}
    planner_errors: dict[str, int] = {}
    tool_call_counts: dict[str, int] = {}
    tool_errors: dict[tuple[str, str], int] = {}
    candidates: list[tuple[float, Path]] = []
    for tp in brain.glob("*/.system_generated/logs/transcript.jsonl"):
        try:
            st = tp.stat()
            if st.st_size > max_bytes:
                continue
            candidates.append((st.st_mtime, tp))
        except OSError:
            continue
    if max_files is not None and len(candidates) > max_files:
        candidates.sort(key=lambda item: item[0], reverse=True)
        candidates = candidates[:max_files]
    for _, tp in candidates:
        pending_tools: list[str] = []
        for node in lb.load_nodes(tp):
            ntype = node.get("type")
            if ntype == "PLANNER_RESPONSE":
                pending_tools = _tool_names(node)
                for name in pending_tools:
                    tool_call_counts[name] = tool_call_counts.get(name, 0) + 1
                if node.get("model"):
                    m = _normalize_model_name(str(node["model"]))
                    if m:
                        planner_steps[m] = planner_steps.get(m, 0) + 1
                continue
            tool_name = ""
            if ntype == "GENERIC":
                tool_name = pending_tools.pop(0) if pending_tools else ""
            perr = lb.parse_error(node)
            if not perr or not perr["capacity"]:
                continue
            em = _normalize_model_name(str(perr["model"]))
            if not em:
                continue
            if ntype == "ERROR_MESSAGE":
                planner_errors[em] = planner_errors.get(em, 0) + 1
            else:
                key = (em, tool_name or "unknown")
                tool_errors[key] = tool_errors.get(key, 0) + 1
    backend_tools: dict[str, set[str]] = {}
    for (em, tname) in tool_errors:
        backend_tools.setdefault(em, set()).add(tname)
    out: dict[str, dict[str, Any]] = {}
    for model in sorted(planner_steps.keys() | planner_errors.keys() | backend_tools.keys()):
        ps_n = planner_steps.get(model, 0)
        pe = planner_errors.get(model, 0)
        tools = sorted(backend_tools.get(model, set()))
        te = sum(tool_errors.get((model, t), 0) for t in tools)
        # Every failed tool step is itself a tool call; an unmatched one ("unknown") still counts once.
        tc = max(sum(tool_call_counts.get(t, 0) for t in tools if t != "unknown"), te)
        n = ps_n + tc
        e = pe + te
        rec: dict[str, Any] = {
            "steps": n,
            "errors": e,
            "per100": round(100.0 * e / n, 2) if n else (100.0 if e else 0.0),
            "planner_steps": ps_n,
            "attempts": ps_n + pe + tc,
        }
        if tools:
            rec["tool_calls"] = tc
            rec["tool_errors"] = te
            rec["tools"] = tools
        out[model] = rec
    return out


def rates_cache_path(home: Path) -> Path:
    return home / "agy_scope_model_error_rates.json"


def load_rates(home: Path, *, now: float | None = None) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return (rates, stale). stale=True when missing or older than TTL."""
    now = time.time() if now is None else now
    p = rates_cache_path(home)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, True
    # A truncated/hand-edited cache ([] or {"computed_at": null}) must read as stale, not raise.
    if not isinstance(data, dict):
        return {}, True
    rates = data.get("rates")
    if not isinstance(rates, dict):
        rates = {}
    computed_at = data.get("computed_at")
    try:
        computed = float(computed_at) if not isinstance(computed_at, bool) else 0.0
    except (TypeError, ValueError):
        computed = 0.0
    if computed != computed:  # NaN
        computed = 0.0
    # A computed_at in the future (clock stepped back, copied profile) is not "fresh forever".
    stale = (now - computed) > RATES_TTL_S or computed > now + 300.0
    return rates, stale


def save_rates(home: Path, rates: dict[str, dict[str, Any]]) -> None:
    p = rates_cache_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        import subagent_ledger as _sl

        lock_ctx = _sl.file_lock(str(p) + ".lock")
        replace_fn = _sl.replace_with_retry
    except Exception:
        from contextlib import nullcontext

        lock_ctx = nullcontext()
        replace_fn = os.replace

    tmp_path: str | None = None
    try:
        with lock_ctx:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(p.parent),
                prefix=f".{p.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = fh.name
                fh.write(json.dumps({"computed_at": time.time(), "rates": rates}, indent=2))
            replace_fn(tmp_path, p)
            tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def recommend_model(rates: dict[str, dict[str, Any]], *, avoid: str = "") -> str | None:
    """Best (lowest per100) model with enough samples, excluding the failing one."""
    norm_avoid = _normalize_model_name(avoid)

    def _num(v: Any) -> float | None:
        if isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f == f else None  # drop NaN

    cands: list[tuple[float, float, str, Any]] = []
    if not isinstance(rates, dict):
        return None
    for m, r in rates.items():
        if not isinstance(m, str) or not isinstance(r, dict):
            continue
        # Tool-backend models (search_web's flash-lite) have planner_steps 0: not a planner choice.
        steps = _num(r.get("planner_steps", r.get("steps")))
        per100 = _num(r.get("per100"))
        if steps is None or per100 is None or steps < RATES_MIN_STEPS:
            continue
        if _normalize_model_name(m) == norm_avoid or m.startswith("claude-opus"):
            continue
        cands.append((per100, -steps, m, r.get("per100")))
    if not cands:
        return None
    cands.sort(key=lambda c: (c[0], c[1], c[2]))
    _, _, model, raw_per100 = cands[0]
    return f"{model} ({raw_per100} errors per 100 steps)"


def _antigravity_home() -> Path | None:
    import transcript_metrics as tm

    for h in tm.candidate_antigravity_homes():
        if (h / "brain").is_dir():
            return h
    return None


def refresh_rates(*, max_files: int | None = None) -> dict[str, dict[str, Any]]:
    home = _antigravity_home()
    if home is None:
        return {}
    rates = compute_model_error_rates(home / "brain", max_files=max_files)
    save_rates(home, rates)
    return rates


if __name__ == "__main__":
    import sys

    if "--refresh" in sys.argv:
        print(json.dumps(refresh_rates(), indent=2))
