"""Reproducible KPI benchmark suite for AGY Scope.

Measures:
1. kpi1_anomaly_detection_recall_fpr: Recall & FPR across synthetic transcripts.
2. kpi2_telemetry_learner_accuracy: Accuracy of adaptive TTL & milestone learning.
3. kpi3_scan_throughput_mb_s: Throughput (MB/s) scanning multi-MB transcript.jsonl.
4. kpi4_mcp_resilience: MCP JSON-RPC protocol resilience score on mcp_server.main().

Zero side effects on live state: all files and SQLite DBs live in TemporaryDirectory().
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import mcp_server  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402


def _iso(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _bench_kpi1_anomaly_detection(tmp: Path) -> dict[str, Any]:
    """Evaluate Recall and FPR across labeled synthetic transcripts."""
    db_path = tmp / "kpi1_stats.db"
    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)

    # Each case: (name, category, rows, expected_alert_substring or None for healthy)
    cases: list[tuple[str, str, list[dict[str, Any]], str | None]] = []

    # 1. Context >= 140K (90s EOF chunking risk)
    cases.append((
        "eof_140k_risk",
        "eof_140k",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 20000,
                "cache_read_tokens": 125000,
            },
        ],
        "unexpected EOF",
    ))

    # 2. Context >= 160K (URGENT compaction)
    cases.append((
        "urgent_160k_risk",
        "urgent_160k",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-flash",
                "input_tokens": 25000,
                "cache_read_tokens": 140000,
            },
        ],
        "URGENT",
    ))

    # 3. Context 120K-139K (early compact warning)
    cases.append((
        "warn_120k_risk",
        "warn_120k",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "claude-sonnet-5-5-medium",
                "input_tokens": 15000,
                "cache_read_tokens": 110000,
            },
        ],
        "Plan a /compact",
    ))

    # 4. KV cache-TTL eviction gap (>= 120s at >= 30K context)
    cases.append((
        "kv_cache_ttl_gap",
        "kv_cache_gap",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 5000,
                "cache_read_tokens": 45000,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=140)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 48000,
                "cache_read_tokens": 2000,
            },
        ],
        "Inter-turn gap",
    ))

    # 5. Zero-cache streak (>= 2 consecutive turns with cache_read_tokens=0 at >= 15K)
    cases.append((
        "zero_cache_streak",
        "zero_cache_streak",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-neon-high",
                "input_tokens": 40000,
                "cache_read_tokens": 0,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=10)),
                "model": "gemini-4-neon-high",
                "input_tokens": 42000,
                "cache_read_tokens": 0,
            },
        ],
        "Cache-miss streak",
    ))

    # 6. Runaway loop by steps since user (>= 25)
    runaway_rows: list[dict[str, Any]] = [{"type": "USER_EXPLICIT", "created_at": _iso(t0)}]
    for i in range(26):
        runaway_rows.append({
            "type": "PLANNER_RESPONSE",
            "created_at": _iso(t0 + timedelta(seconds=5 + i * 2)),
            "model": "gemini-4-hydrogen-medium",
            "input_tokens": 5000,
            "cache_read_tokens": 35000,
            "tool_calls": [{"name": "read_file", "arguments": {"Path": f"/tmp/f{i}.py"}}],
        })
    cases.append(("runaway_steps_loop", "runaway_steps", runaway_rows, "Runaway-loop warning"))

    # 7. Identical tool-call loop (>= 4 consecutive identical calls)
    cases.append((
        "identical_tool_loop",
        "identical_tool_loop",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            *[
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + timedelta(seconds=5 + i * 2)),
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 5000,
                    "cache_read_tokens": 35000,
                    "tool_calls": [{"name": "run_command", "arguments": {"CommandLine": "pytest"}}],
                }
                for i in range(4)
            ],
        ],
        "Identical tool-call loop detected",
    ))

    # 8. Model mismatch (latest USER_SETTINGS_CHANGE vs PLANNER_RESPONSE.model)
    cases.append((
        "model_mismatch",
        "model_mismatch",
        [
            {"type": "USER_SETTINGS_CHANGE", "selected_model": "claude-sonnet-5-5-medium"},
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 5000,
                "cache_read_tokens": 45000,
            },
        ],
        "Model mismatch:",
    ))

    # 9. Prefix invalidation (cached prefix drops >50% without gap, model switch, or compaction)
    cases.append((
        "prefix_invalidation",
        "prefix_invalidation",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 5000,
                "cache_read_tokens": 45000,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=10)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 45000,
                "cache_read_tokens": 5000,
            },
        ],
        "Prefix invalidation:",
    ))

    # Negative (healthy) cases — should produce 0 alerts
    cases.append((
        "healthy_normal_turn",
        "healthy",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=4)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 4000,
                "cache_read_tokens": 46000,
            },
        ],
        None,
    ))
    cases.append((
        "healthy_gap_below_30k",
        "healthy",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 2000,
                "cache_read_tokens": 18000,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=65)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 3000,
                "cache_read_tokens": 17000,
            },
        ],
        None,
    ))
    cases.append((
        "healthy_single_zero_cache_turn",
        "healthy",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=5)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 3000,
                "cache_read_tokens": 37000,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _iso(t0 + timedelta(seconds=10)),
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 40000,
                "cache_read_tokens": 0,
            },
        ],
        None,
    ))
    cases.append((
        "healthy_3_repeated_calls_below_threshold",
        "healthy",
        [
            {"type": "USER_EXPLICIT", "created_at": _iso(t0)},
            *[
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + timedelta(seconds=5 + i * 2)),
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 4000,
                    "cache_read_tokens": 36000,
                    "tool_calls": [{"name": "read_file", "arguments": {"Path": "/tmp/x.py"}}],
                }
                for i in range(3)
            ],
        ],
        None,
    ))

    tp = fp = fn = tn = 0
    per_category: dict[str, dict[str, int]] = {}

    for idx, (name, category, rows, expected_substr) in enumerate(cases):
        tpath = tmp / f"case_{idx}_{name}.jsonl"
        _write_jsonl(tpath, rows)
        res = tm.analyze_transcript(transcript_path=tpath, db_path=db_path)
        alerts = res.get("alerts") or []
        cat_stats = per_category.setdefault(category, {"tp": 0, "fp": 0, "fn": 0, "tn": 0})

        if expected_substr is not None:
            matched = any(expected_substr in a for a in alerts)
            if matched:
                tp += 1
                cat_stats["tp"] += 1
            else:
                fn += 1
                cat_stats["fn"] += 1
        else:
            if len(alerts) == 0:
                tn += 1
                cat_stats["tn"] += 1
            else:
                fp += 1
                cat_stats["fp"] += 1

    recall = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    fpr = round(fp / (fp + tn), 4) if (fp + tn) else 0.0
    precision = round(tp / (tp + fp), 4) if (tp + fp) else 0.0

    return {
        "total_cases": len(cases),
        "positive_cases": tp + fn,
        "negative_cases": tn + fp,
        "true_positives": tp,
        "false_negatives": fn,
        "false_positives": fp,
        "true_negatives": tn,
        "recall": recall,
        "fpr": fpr,
        "precision": precision,
        "per_category": per_category,
    }


def _bench_kpi2_telemetry_learner(tmp: Path) -> dict[str, Any]:
    """Evaluate telemetry_learner.py accuracy on synthetic session data."""
    db_path = tmp / "kpi2_learner.db"
    checks: list[tuple[str, bool]] = []

    # 1. Insufficient samples (< 8) -> default 120.0s
    for _ in range(5):
        tl.record_turn(
            conversation_id="c-sparse",
            model="model-sparse",
            total_context_tokens=50000,
            input_tokens=50000,
            cache_read_tokens=0,
            cache_hit_pct=0.0,
            inter_turn_gap_s=25.0,
            db_path=db_path,
        )
    checks.append(("sparse_fallback_120s", tl.learned_gap_threshold("model-sparse", db_path=db_path) == 120.0))

    # 2. Model with misses in [20, 35) bucket -> learns 20.0s
    for _ in range(9):
        tl.record_turn(
            conversation_id="c-fast-evict",
            model="model-fast-evict",
            total_context_tokens=50000,
            input_tokens=50000,
            cache_read_tokens=0,
            cache_hit_pct=0.0,
            inter_turn_gap_s=25.0,
            db_path=db_path,
        )
    checks.append(("learn_20s_bucket", tl.learned_gap_threshold("model-fast-evict", db_path=db_path) == 20.0))

    # 3. Model with hits in [20, 35) & [35, 60), misses in [60, 120) -> learns 60.0s
    for _ in range(4):
        tl.record_turn(
            conversation_id="c-60s",
            model="model-60s",
            total_context_tokens=50000,
            input_tokens=5000,
            cache_read_tokens=45000,
            cache_hit_pct=90.0,
            inter_turn_gap_s=25.0,
            db_path=db_path,
        )
        tl.record_turn(
            conversation_id="c-60s",
            model="model-60s",
            total_context_tokens=50000,
            input_tokens=5000,
            cache_read_tokens=45000,
            cache_hit_pct=90.0,
            inter_turn_gap_s=45.0,
            db_path=db_path,
        )
    for _ in range(4):
        tl.record_turn(
            conversation_id="c-60s",
            model="model-60s",
            total_context_tokens=50000,
            input_tokens=50000,
            cache_read_tokens=0,
            cache_hit_pct=0.0,
            inter_turn_gap_s=80.0,
            db_path=db_path,
        )
    checks.append(("learn_60s_bucket", tl.learned_gap_threshold("model-60s", db_path=db_path) == 60.0))

    # 4. Milestone cooldowns: 120k and 140k fire once per conversation
    m_120_first = tl.check_and_mark_milestones("conv-cool", 125000, db_path=db_path)
    m_120_second = tl.check_and_mark_milestones("conv-cool", 130000, db_path=db_path)
    m_140_first = tl.check_and_mark_milestones("conv-cool", 145000, db_path=db_path)
    m_140_second = tl.check_and_mark_milestones("conv-cool", 150000, db_path=db_path)
    checks.append((
        "milestone_cooldowns",
        m_120_first == {"show_120k": True, "show_140k": False}
        and m_120_second == {"show_120k": False, "show_140k": False}
        and m_140_first == {"show_120k": False, "show_140k": True}
        and m_140_second == {"show_120k": False, "show_140k": False},
    ))

    # 5. Compaction milestone reset and gap warning cooldown
    reset_first = tl.reset_milestones_on_compaction("conv-cool", compaction_count=1, db_path=db_path)
    reset_dup = tl.reset_milestones_on_compaction("conv-cool", compaction_count=1, db_path=db_path)
    m_after_reset = tl.check_and_mark_milestones("conv-cool", 125000, db_path=db_path)
    checks.append((
        "reset_milestones_on_compaction",
        reset_first is True
        and reset_dup is False
        and m_after_reset == {"show_120k": True, "show_140k": False},
    ))

    gap_first = tl.check_and_mark_gap_warning("conv-cool", cooldown_s=300.0, now_ts=1000.0, db_path=db_path)
    gap_cool = tl.check_and_mark_gap_warning("conv-cool", cooldown_s=300.0, now_ts=1100.0, db_path=db_path)
    gap_after = tl.check_and_mark_gap_warning("conv-cool", cooldown_s=300.0, now_ts=1305.0, db_path=db_path)
    checks.append((
        "gap_warning_cooldown",
        gap_first is True and gap_cool is False and gap_after is True,
    ))

    # 6. Insights aggregation accuracy
    insights = tl.get_learned_insights(db_path=db_path)
    by_model = {m["model"]: m for m in insights["models"]}
    checks.append((
        "insights_aggregation",
        insights["total_recorded_turns"] == 26
        and by_model["model-fast-evict"]["cache_misses"] == 9
        and by_model["model-60s"]["learned_gap_threshold_s"] == 60.0,
    ))

    passed = sum(1 for _, ok in checks if ok)
    total = len(checks)
    return {
        "passed_checks": passed,
        "total_checks": total,
        "accuracy": round(passed / total, 4) if total else 0.0,
        "checks": {name: ok for name, ok in checks},
    }


def _bench_kpi3_scan_throughput(tmp: Path) -> dict[str, Any]:
    """Measure multi-MB transcript.jsonl parsing throughput (MB/s) and bounded latency."""
    large_tp = tmp / "large_transcript.jsonl"
    db_path = tmp / "kpi3_stats.db"
    t0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)

    # Generate ~6 MB JSONL file (~15,000 realistic nodes)
    payload_pad = "x" * 260
    num_rows = 15000
    with large_tp.open("w", encoding="utf-8") as fh:
        for i in range(num_rows):
            if i % 50 == 0:
                row = {
                    "type": "USER_EXPLICIT",
                    "created_at": _iso(t0 + timedelta(seconds=i)),
                    "content": f"<USER_REQUEST>Step {i} {payload_pad}</USER_REQUEST>",
                }
            else:
                row = {
                    "type": "PLANNER_RESPONSE",
                    "created_at": _iso(t0 + timedelta(seconds=i)),
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 5000 + (i % 1000),
                    "cache_read_tokens": 45000,
                    "output_tokens": 350,
                    "text": payload_pad,
                    "tool_calls": [{"name": "read_file", "arguments": {"Path": f"/tmp/file_{i % 20}.py"}}],
                }
            fh.write(json.dumps(row) + "\n")

    size_bytes = large_tp.stat().st_size
    size_mb = size_bytes / (1024 * 1024)

    # Full-file backward scan throughput
    start_full = time.perf_counter()
    nodes_scanned = sum(1 for _ in tm.iter_jsonl_backward(large_tp))
    elapsed_full = max(time.perf_counter() - start_full, 1e-9)
    throughput_mb_s = size_mb / elapsed_full

    # Bounded analyze_transcript latency
    start_bounded = time.perf_counter()
    res = tm.analyze_transcript(transcript_path=large_tp, db_path=db_path)
    elapsed_bounded_ms = (time.perf_counter() - start_bounded) * 1000.0

    return {
        "file_size_mb": round(size_mb, 3),
        "nodes_scanned": nodes_scanned,
        "full_scan_elapsed_s": round(elapsed_full, 4),
        "scan_throughput_mb_s": round(throughput_mb_s, 2),
        "bounded_analyze_ms": round(elapsed_bounded_ms, 2),
        "bounded_found": bool(res.get("found") and res.get("has_planner_data")),
    }


def _bench_kpi4_mcp_resilience(tmp: Path) -> dict[str, Any]:
    """Measure MCP JSON-RPC protocol resilience on mcp_server.main()."""
    tp_dir = tmp / "brain" / "bench-mcp-1" / ".system_generated" / "logs"
    tp_dir.mkdir(parents=True, exist_ok=True)
    tp = tp_dir / "transcript.jsonl"
    missing_tp = tmp / "brain" / "bench-mcp-missing" / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(
        tp,
        [
            {"type": "USER_EXPLICIT", "content": "<USER_REQUEST>Verify KPI</USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 90000},
        ],
    )
    temp_db = tmp / "mcp_stats.db"
    temp_ledger = tmp / "mcp_killed.json"
    temp_ledger.write_text('["sub-a"]', encoding="utf-8")

    requests_lines = [
        "",
        "{malformed json",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_context_health", "arguments": {"transcript_path": str(tp)}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_context_health", "arguments": {"transcript_path": str(missing_tp)}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "prepare_clean_handoff", "arguments": {"transcript_path": str(tp)}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "get_learned_insights", "arguments": {}},
        }),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "reset_killed_subagents_ledger", "arguments": {"confirm": True}},
        }),
        json.dumps({"jsonrpc": "2.0", "id": 9, "method": "unknown/method"}),
        json.dumps({
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "nonexistent_tool", "arguments": {}},
        }),
        json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}),
    ]

    stdin_buf = io.StringIO("\n".join(requests_lines) + "\n")
    stdout_buf = io.StringIO()

    orig_default_db = tl.default_db_path
    orig_ledger_path = tm._ledger_path
    orig_homes = tm.candidate_antigravity_homes
    orig_stdin = sys.stdin
    orig_stdout = sys.stdout
    try:
        tl.default_db_path = lambda: temp_db
        tm._ledger_path = lambda: temp_ledger
        tm.candidate_antigravity_homes = lambda: [tmp]
        sys.stdin = stdin_buf
        sys.stdout = stdout_buf
        rc = mcp_server.main()
    finally:
        tl.default_db_path = orig_default_db
        tm._ledger_path = orig_ledger_path
        tm.candidate_antigravity_homes = orig_homes
        sys.stdin = orig_stdin
        sys.stdout = orig_stdout

    responses: dict[int, dict[str, Any]] = {}
    for line in stdout_buf.getvalue().splitlines():
        if not line.strip():
            continue
        msg = json.loads(line)
        if "id" in msg:
            responses[msg["id"]] = msg

    checks = {
        "exit_zero": rc == 0,
        "initialize_ok": responses.get(1, {}).get("result", {}).get("serverInfo", {}).get("name") == "agy-scope",
        "ping_ok": responses.get(2, {}).get("result") == {},
        "tools_list_ok": len(responses.get(3, {}).get("result", {}).get("tools", [])) >= 6,
        "get_context_health_found": (
            "100000" in responses.get(4, {}).get("result", {}).get("content", [{}])[0].get("text", "")
            or "100,000" in responses.get(4, {}).get("result", {}).get("content", [{}])[0].get("text", "")
        ),
        "missing_transcript_graceful": "not found" in responses.get(5, {}).get("result", {}).get("content", [{}])[0].get("text", ""),
        "prepare_clean_handoff_ok": "100,000 tokens" in responses.get(6, {}).get("result", {}).get("content", [{}])[0].get("text", ""),
        "get_learned_insights_ok": "total_recorded_turns" in responses.get(7, {}).get("result", {}).get("content", [{}])[0].get("text", ""),
        "reset_ledger_ok": not temp_ledger.exists() and "Cleared" in responses.get(8, {}).get("result", {}).get("content", [{}])[0].get("text", ""),
        "unknown_method_32601": responses.get(9, {}).get("error", {}).get("code") == -32601,
        "unknown_tool_32602": responses.get(10, {}).get("error", {}).get("code") == -32602,
        "post_error_ping_ok": responses.get(11, {}).get("result") == {},
    }
    passed = sum(1 for v in checks.values() if v)
    total = len(checks)
    return {
        "passed_checks": passed,
        "total_checks": total,
        "resilience_score": round(passed / total, 4) if total else 0.0,
        "checks": checks,
    }


@contextlib.contextmanager
def _isolated_state(tmp: Path) -> Any:
    """Point every home/DB lookup at tmp for the duration of the benchmark.

    Without this, analyze_transcript() and the MCP tools fell back to the real Antigravity home: the run
    created plugin_data/agy-scope/agy_scope_stats.db there and read live quota snapshots/pricing overrides,
    contradicting the "zero side effects on live state" contract and making results machine-dependent.
    """
    from unittest import mock

    home = tmp / "isolated_home"
    home.mkdir(parents=True, exist_ok=True)
    plugin_data = home / "plugin_data" / "agy-scope"
    plugin_data.mkdir(parents=True, exist_ok=True)
    env = {
        "ANTIGRAVITY_HOME": str(home),
        "PLUGIN_DATA": str(plugin_data),
        "AGY_SCOPE_NO_WSL_DISCOVERY": "1",
        "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1",
    }
    with (
        mock.patch.dict(os.environ, env),
        mock.patch.object(tm, "candidate_antigravity_homes", lambda: [home]),
    ):
        yield home


def run_benchmark() -> dict[str, Any]:
    """Run all KPI benchmarks in an isolated TemporaryDirectory and return results."""
    with tempfile.TemporaryDirectory() as td, _isolated_state(Path(td)):
        tmp = Path(td)
        kpi1 = _bench_kpi1_anomaly_detection(tmp)
        kpi2 = _bench_kpi2_telemetry_learner(tmp)
        kpi3 = _bench_kpi3_scan_throughput(tmp)
        kpi4 = _bench_kpi4_mcp_resilience(tmp)

        import worker_health as wh
        brain = tmp / "teamwork_brain"
        wid_thrash = "eeeeeeee-0000-0000-0000-000000000000"
        tp_thrash = brain / wid_thrash / ".system_generated" / "logs" / "transcript.jsonl"
        tp_thrash.parent.mkdir(parents=True, exist_ok=True)
        tp_thrash.write_text(
            "\n".join(
                json.dumps({"type": "PLANNER_RESPONSE", "created_at": f"2026-12-03T10:00:{i:02d}Z", "tool_calls": [{"name": "edit_file"}, {"name": "run_command"}]})
                for i in range(13)
            ) + "\n",
            encoding="utf-8",
        )
        wid_clean = "ffffffff-0000-0000-0000-000000000000"
        tp_clean = brain / wid_clean / ".system_generated" / "logs" / "transcript.jsonl"
        tp_clean.parent.mkdir(parents=True, exist_ok=True)
        tp_clean.write_text(
            json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-03T10:00:00Z", "tool_calls": [{"name": "send_message"}]}) + "\n",
            encoding="utf-8",
        )
        tw_checks = [
            wh.loop_thrash_workers(brain, [wid_thrash]) is not None,
            wh.loop_thrash_workers(brain, [wid_clean]) is None,
        ]
        kpi5 = {"passed_checks": sum(tw_checks), "total_checks": len(tw_checks), "accuracy": round(sum(tw_checks) / len(tw_checks), 4)}

    return {
        "plugin": "agy-scope",
        "kpi1_anomaly_detection_recall_fpr": kpi1,
        "kpi2_telemetry_learner_accuracy": kpi2,
        "kpi3_scan_throughput_mb_s": kpi3,
        "kpi4_mcp_resilience": kpi4,
        "kpi5_teamwork_loop_thrash": kpi5,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run AGY Scope KPI benchmarks.")
    parser.add_argument("--json", action="store_true", help="Print KPI results as JSON.")
    args = parser.parse_args()

    results = run_benchmark()
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=True))
    else:
        k1 = results["kpi1_anomaly_detection_recall_fpr"]
        k2 = results["kpi2_telemetry_learner_accuracy"]
        k3 = results["kpi3_scan_throughput_mb_s"]
        k4 = results["kpi4_mcp_resilience"]
        print(
            f"KPI1 Anomaly Detection: recall={k1['recall']} fpr={k1['fpr']} "
            f"(TP={k1['true_positives']}, FP={k1['false_positives']}, FN={k1['false_negatives']}, TN={k1['true_negatives']})"
        )
        print(f"KPI2 Telemetry Learner: accuracy={k2['accuracy']} ({k2['passed_checks']}/{k2['total_checks']})")
        print(
            f"KPI3 Scan Throughput: {k3['scan_throughput_mb_s']} MB/s "
            f"(file={k3['file_size_mb']} MB, bounded_analyze={k3['bounded_analyze_ms']} ms)"
        )
        print(f"KPI4 MCP Resilience: score={k4['resilience_score']} ({k4['passed_checks']}/{k4['total_checks']})")
        k5 = results["kpi5_teamwork_loop_thrash"]
        print(f"KPI5 Teamwork Loop Thrash: accuracy={k5['accuracy']} ({k5['passed_checks']}/{k5['total_checks']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
