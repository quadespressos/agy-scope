"""Subagent / swarm fan-out detectors over a parent transcript.jsonl.

Stdlib only. Heuristic: warnings, never kills.
- serial_fanout: independent workers launched one per planner step with the parent idle between.
- straggler: one worker far slower than its siblings (finished or still outstanding).
- capacity_under_fanout: repeated HTTP 503 capacity errors shortly after launching workers.
- churn: repeated swarm add/kill actions in a short window.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from typing import Any

import latency_breakdown as lb

SERIAL_IDLE_S = 60.0
SERIAL_MIN_LAUNCHES = 2
SERIAL_WINDOW_S = 7200.0  # only launches this recent count; older fan-out is history, not actionable
STRAGGLER_RATIO = 3.0
STRAGGLER_MIN_EXTRA_S = 300.0
STRAGGLER_MIN_WORKERS = 3
STRAGGLER_MAX_AGE_S = 7200.0  # a batch older than this is abandoned, not "still waiting"
STRAGGLER_FINISHED_RECENT_S = 900.0  # a finished-batch straggler is history once its last report is this old
BATCH_WINDOW_S = 120.0
CAPACITY_AFTER_LAUNCH_S = 900.0
CAPACITY_MIN_ERRORS = 3
CHURN_WINDOW_S = 1800.0
CHURN_MIN_KILLS = 2
CHURN_MIN_TOTAL = 4

_SENDER_RE = re.compile(r"\[Message\][^\n]*?sender=([0-9a-f\-]{36})")
_SEARCH_429_RE = re.compile(r"(?:HTTP\s*429|RESOURCE_EXHAUSTED|Resource has been exhausted)", re.IGNORECASE)


def _unquote(val: Any) -> str:
    """Tool args in the transcript are JSON-encoded strings; decode one layer when possible."""
    if isinstance(val, str):
        try:
            dec = json.loads(val)
            return dec if isinstance(dec, str) else val
        except ValueError:
            return val
    return str(val)


def _tool_calls(node: dict[str, Any]) -> list[dict[str, Any]]:
    raw = node.get("tool_calls")
    if raw is None:
        raw = node.get("toolCalls")
    if not isinstance(raw, list):
        return []
    return [tc for tc in raw if isinstance(tc, dict)]


def _tool_args(tc: dict[str, Any]) -> dict[str, Any]:
    raw = tc.get("args")
    if raw is None:
        raw = tc.get("arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _created_at(node: dict[str, Any]) -> Any:
    val = node.get("created_at")
    return val if val is not None else node.get("createdAt")


def _launches_in(node: dict[str, Any]) -> tuple[int, int, int]:
    """Return (launches, swarm_adds, swarm_kills) for a planner node."""
    launches = adds = kills = 0
    for tc in _tool_calls(node):
        name = tc.get("name")
        if name in ("invoke_subagent", "run_workflow"):
            launches += 1
        elif name == "swarm":
            args = _tool_args(tc)
            action = _unquote(args.get("action"))
            if action == "add":
                batch_n = 1
                tasks = args.get("tasks")
                if isinstance(tasks, str):
                    try:
                        tasks = json.loads(tasks)
                    except ValueError:
                        tasks = None
                if isinstance(tasks, list) and tasks:
                    batch_n = len(tasks)
                else:
                    try:
                        n_val = int(_unquote(args.get("n") or 1) or 1)
                        if n_val > 1:
                            batch_n = n_val
                    except (TypeError, ValueError):
                        pass
                launches += batch_n
                adds += batch_n
            elif action == "kill":
                kills += 1
    return launches, adds, kills


def _worker_kills_in(node: dict[str, Any]) -> int:
    """Number of workers killed by a planner node (swarm kill + manage_subagents kill); -1 means kill_all."""
    killed = 0
    for tc in _tool_calls(node):
        name = tc.get("name")
        args = _tool_args(tc)
        if name == "swarm" and _unquote(args.get("action")) == "kill":
            killed += 1
        elif name == "manage_subagents":
            action = _unquote(args.get("Action") or args.get("action")).lower()
            if action == "kill_all":
                return -1
            if action == "kill":
                ids = args.get("ConversationIds")
                if isinstance(ids, str):
                    try:
                        ids = json.loads(ids)
                    except ValueError:
                        ids = None
                n = len([x for x in ids if x]) if isinstance(ids, list) else 0
                if args.get("ConversationId"):
                    n += 1
                killed += max(n, 1)
    return killed


def extract_events(
    nodes: list[dict[str, Any]],
    *,
    board_events: list[tuple[float, str]] | None = None,
) -> dict[str, Any]:
    launch_nodes: list[dict[str, Any]] = []
    churn_events: list[tuple[float, str]] = []
    worker_msgs: list[tuple[float, str]] = []
    kill_events: list[tuple[float, int]] = []
    user_turns: list[float] = []
    for node in nodes:
        ts = lb._parse_ts(_created_at(node))
        if ts is None:
            continue
        ntype = node.get("type")
        if ntype == "PLANNER_RESPONSE":
            n, adds, kills = _launches_in(node)
            k = _worker_kills_in(node)
            if n:
                step = node.get("step_index")
                if step is None:
                    step = node.get("stepIndex")
                # `replaces`: the same step killed a worker, i.e. a kill-and-relaunch retry, not new parallel work.
                launch_nodes.append({"ts": ts, "step": step, "count": n, "replaces": bool(k)})
            for _ in range(adds):
                churn_events.append((ts, "add"))
            for _ in range(kills):
                churn_events.append((ts, "kill"))
            if k:
                kill_events.append((ts, k))
        elif ntype in ("SYSTEM_MESSAGE", "USER_INPUT", "USER_EXPLICIT"):
            m = _SENDER_RE.search(str(node.get("content") or ""))
            if m:
                worker_msgs.append((ts, m.group(1)))
            elif ntype in ("USER_INPUT", "USER_EXPLICIT"):
                user_turns.append(ts)
    if board_events:
        worker_msgs.extend(board_events)
        worker_msgs.sort(key=lambda item: item[0])
    return {
        "launch_nodes": launch_nodes,
        "churn": churn_events,
        "worker_msgs": worker_msgs,
        "kills": kill_events,
        "user_turns": user_turns,
    }


def serial_fanout(events: dict[str, Any], *, now: float | None = None) -> str | None:
    now = time.time() if now is None else now
    # Only the current user request counts: launches answering separate user messages (each a new task) are
    # not parallelizable, and a run from an earlier request is history.
    turns = [t for t in events.get("user_turns") or [] if t <= now]
    turn_start = max(turns) if turns else float("-inf")
    launches = [
        ln for ln in events["launch_nodes"] if now - ln["ts"] <= SERIAL_WINDOW_S and ln["ts"] >= turn_start
    ]
    run: list[dict[str, Any]] = []
    best: list[dict[str, Any]] = []
    for cur in launches:
        if cur["count"] != 1 or cur.get("replaces"):
            run = []
            continue
        if run and cur["ts"] - run[-1]["ts"] < SERIAL_IDLE_S:
            run = [cur]
            continue
        run.append(cur)
        if len(run) > len(best):
            best = list(run)
    if len(best) < SERIAL_MIN_LAUNCHES:
        return None
    span = int(best[-1]["ts"] - best[0]["ts"])
    return (
        f"Fan-out: {len(best)} workers were launched one per planner step (steps "
        f"{', '.join(str(b['step']) for b in best[:5])}) with the parent idle between them over "
        f"{span}s. Launch independent workers together in one step to run them in parallel."
    )


def straggler(events: dict[str, Any], *, now: float | None = None) -> str | None:
    now = time.time() if now is None else now
    launches = events["launch_nodes"]
    msgs = events["worker_msgs"]
    if not launches:
        return None
    # Use the latest batch of launches.
    batch: list[dict[str, Any]] = [launches[-1]]
    for ln in reversed(launches[:-1]):
        if batch[0]["ts"] - ln["ts"] <= BATCH_WINDOW_S:
            batch.insert(0, ln)
        else:
            break
    start = batch[0]["ts"]
    expected = sum(b["count"] for b in batch)
    first_msg: dict[str, float] = {}
    for ts, sender in msgs:
        if ts >= start and sender not in first_msg:
            first_msg[sender] = ts
    durations = sorted(ts - start for ts in first_msg.values())
    if len(durations) < STRAGGLER_MIN_WORKERS - 1 or expected < STRAGGLER_MIN_WORKERS:
        return None
    killed = 0
    for ts, k in events.get("kills") or []:
        if ts >= start:
            if k < 0:  # kill_all: nothing is outstanding any more
                killed = expected
                break
            killed += k
    med = statistics.median(durations)
    outstanding = max(0, expected - len(durations) - killed)
    waiting = now - start
    if waiting > STRAGGLER_MAX_AGE_S:
        return None
    if outstanding > 0 and waiting > STRAGGLER_RATIO * max(med, 1.0) and waiting - med >= STRAGGLER_MIN_EXTRA_S:
        return (
            f"Straggler: {outstanding} of {expected} workers have not reported after {int(waiting // 60)} min, "
            f"while the others finished in a median {int(med // 60)} min. The parent is blocked on the slowest "
            f"worker; check it, set a timeout, or proceed without it."
        )
    if (
        outstanding == 0
        and durations[-1] > STRAGGLER_RATIO * max(med, 1.0)
        and durations[-1] - med >= STRAGGLER_MIN_EXTRA_S
        and now - (start + durations[-1]) <= STRAGGLER_FINISHED_RECENT_S
    ):
        return (
            f"Straggler: the slowest worker took {int(durations[-1] // 60)} min vs a median {int(med // 60)} min "
            f"across {len(durations)} workers. Give long tasks a smaller scope or a timeout."
        )
    return None


def capacity_under_fanout(
    nodes: list[dict[str, Any]], events: dict[str, Any], *, now: float | None = None
) -> str | None:
    now = time.time() if now is None else now
    launches = events["launch_nodes"]
    if not launches:
        return None
    last_launch = launches[-1]["ts"]
    if now - last_launch > CAPACITY_AFTER_LAUNCH_S:
        return None
    errs = 0
    models: dict[str, int] = {}
    for node in nodes:
        perr = lb.parse_error(node)
        if not perr or not perr["capacity"]:
            continue
        ts = lb._parse_ts(_created_at(node))
        if ts is not None and ts >= last_launch - 60:
            errs += 1
            models[perr["model"]] = models.get(perr["model"], 0) + 1
    if errs < CAPACITY_MIN_ERRORS:
        return None
    worst = max(models, key=lambda m: models[m])
    return (
        f"Capacity fan-out: {errs} HTTP 503 capacity errors since workers were launched ({worst} worst). "
        f"Each retry stalls about 60s per worker. Reduce the number of parallel workers or move them to a "
        f"model that is not failing."
    )


def search_fanout(
    nodes: list[dict[str, Any]], events: dict[str, Any], *, now: float | None = None
) -> str | None:
    """Warn when parallel worker launches trigger HTTP 429 rate-limit bursts on search_web."""
    now = time.time() if now is None else now
    launches = events["launch_nodes"]
    if not launches:
        return None
    last_launch = launches[-1]["ts"]
    if now - last_launch > CAPACITY_AFTER_LAUNCH_S:
        return None
    errs = 0
    for node in nodes:
        ntype = str(node.get("type") or "")
        if ntype not in ("TOOL_RESPONSE", "TOOL_RESULT", "GENERIC") and "tool" not in ntype.lower():
            continue
        tname = str(node.get("tool_name") or node.get("toolName") or node.get("name") or "").strip()
        text = str(node.get("content") or node.get("text") or node.get("output") or node.get("error") or "")
        if (tname == "search_web" or (not tname and "search_web" in text.lower())) and _SEARCH_429_RE.search(text):
            ts = lb._parse_ts(_created_at(node))
            if ts is None or ts >= last_launch - 60:
                errs += 1
    if errs < CAPACITY_MIN_ERRORS:
        return None
    return (
        f"Search fan-out: {errs} HTTP 429 rate-limit errors on search_web since workers were launched. "
        f"Grounding with Google Search has a separate per-minute/daily quota; serialize or throttle parallel search_web calls."
    )


def churn(events: dict[str, Any], *, now: float | None = None) -> str | None:
    now = time.time() if now is None else now
    recent = [(ts, kind) for ts, kind in events["churn"] if now - ts <= CHURN_WINDOW_S]
    kills = sum(1 for _, k in recent if k == "kill")
    if kills >= CHURN_MIN_KILLS and len(recent) >= CHURN_MIN_TOTAL:
        return (
            f"Churn: {len(recent)} swarm add/kill actions ({kills} kills) in the last "
            f"{int(CHURN_WINDOW_S // 60)} min. Killed workers can auto-resume after a restart; "
            f"settle the plan before adding more workers."
        )
    return None


def fanout_alerts(
    nodes: list[dict[str, Any]], *, now: float | None = None, events: dict[str, Any] | None = None
) -> list[str]:
    events = events if events is not None else extract_events(nodes)
    out = [
        serial_fanout(events, now=now),
        straggler(events, now=now),
        capacity_under_fanout(nodes, events, now=now),
        search_fanout(nodes, events, now=now),
        churn(events, now=now),
    ]
    return [a for a in out if a]
