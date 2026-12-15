"""Controlled A/B ablation benchmark for AGY Scope hooks (disabled vs. enabled).

Both arms drive the real hook entrypoint (`hook_runner.main()` with the payload on stdin),
so the control arm measures what the hooks actually emit with the `AGY_HOOKS_DISABLED=1`
kill switch on, rather than an assumed empty result. The treatment arm clears any
`AGY_ALLOW_*` overrides from the caller's environment so user opt-outs cannot skew it.
Token savings are the scenario's *estimated* bloat, credited only when the hook intervened.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hook_runner as hr  # noqa: E402
import transcript_metrics as tm  # noqa: E402


def _scenarios(large_file: Path) -> list[dict[str, Any]]:
    return [
        {
            "id": "noisy_test_cmd",
            "event": "PreToolUse",
            "est_bloat_tokens": 6000,
            "payload": {"toolCall": {"id": "b1", "name": "run_command", "args": {"CommandLine": "pytest"}}},
        },
        {
            "id": "daemon_without_flag",
            "event": "PreToolUse",
            "est_bloat_tokens": 18000,
            "payload": {"toolCall": {"id": "b2", "name": "run_command", "args": {"CommandLine": "npm run dev"}}},
        },
        {
            "id": "whole_file_read",
            "event": "PostToolUse",
            "est_bloat_tokens": 4500,
            "payload": {"conversationId": "bench-read", "toolCall": {"id": "b3", "name": "read_file", "args": {"Path": str(large_file)}}},
        },
        {
            "id": "killed_subagent_resume",
            "event": "PreToolUse",
            "est_bloat_tokens": 12000,
            "payload": {"conversationId": "killed-bench-worker", "toolCall": {"id": "b4", "name": "run_command", "args": {"CommandLine": "echo hi"}}},
        },
        {
            "id": "heavy_model_research_subagent",
            "event": "PreToolUse",
            "est_bloat_tokens": 15000,
            "payload": {
                "conversationId": "bench-parent",
                "toolCall": {"id": "b5", "name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Codebase Researcher"}},
            },
        },
    ]


def _arm_env(enabled: bool, home: Path) -> dict[str, str]:
    """Environment for one arm: isolated temp home, no user AGY_ALLOW_* overrides, kill switch only in control."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("AGY_ALLOW_") and k not in ("AGY_HOOKS_DISABLED", "GEMINI_HOME", "PLUGIN_DATA")
    }
    env.update(
        {
            "ANTIGRAVITY_HOME": str(home),
            "AGY_SCOPE_NO_WSL_DISCOVERY": "1",
            "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1",
        }
    )
    if not enabled:
        env["AGY_HOOKS_DISABLED"] = "1"
    return env


def _invoke_hook(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Run the real hook entrypoint in-process and return its parsed stdout ({} when silent)."""
    stdout = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["hook_runner.py", event]),
        mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))),
        contextlib.redirect_stdout(stdout),
    ):
        hr.main()
    lines = [ln for ln in stdout.getvalue().splitlines() if ln.strip()]
    if not lines:
        return {}
    try:
        out = json.loads(lines[-1])
    except ValueError:
        return {"unparsed_output": lines[-1]}
    return out if isinstance(out, dict) else {}


def _nearest_rank_index(n: int, q: float) -> int:
    """0-based index of the nearest-rank q-quantile (ceil(q*n) - 1) in a sorted list of n samples.

    int(q*n) overshoots by one whenever q*n is a whole number (n=20 -> index 19, the max, instead of 18).
    """
    if n <= 0:
        return 0
    return max(0, min(n - 1, math.ceil(q * n - 1e-9) - 1))


def _run_arm(enabled: bool, scenarios: list[dict[str, Any]], state_dir: Path) -> dict[str, Any]:
    latencies_ms: list[float] = []
    interventions = 0
    tokens_saved = 0
    results: list[dict[str, Any]] = []

    queued: list[tuple[Any, str, str]] = []
    with (
        mock.patch.dict(os.environ, _arm_env(enabled, state_dir), clear=True),
        mock.patch.object(hr, "_ensure_titlebar_companion", return_value=None, create=True),
        mock.patch.object(hr, "_companion_state_dir", return_value=state_dir),
        mock.patch.object(hr, "_queue_warning", side_effect=lambda cid, cat, msg: queued.append((cid, cat, msg))),
        mock.patch.object(tm, "is_killed_subagent", side_effect=lambda cid: cid == "killed-bench-worker"),
        mock.patch.object(tm, "get_latest_context_summary", return_value={"model": "claude-opus-4-6", "total_context_tokens": 90000}),
    ):
        for sc in scenarios:
            queued.clear()
            t0 = time.perf_counter()
            out = _invoke_hook(sc["event"], sc["payload"])
            if sc["event"] == "PostToolUse" and queued:
                # PostToolUse nudges are delivered later via the warning queue, not on stdout.
                out = {**out, "queued_warning": queued[-1][1]}
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            latencies_ms.append(dt_ms)
            triggered = bool(out)
            if triggered:
                interventions += 1
                tokens_saved += int(sc["est_bloat_tokens"])
            results.append({"id": sc["id"], "triggered": triggered, "latency_ms": dt_ms, "output": out})

    sorted_lat = sorted(latencies_ms)
    p95_idx = _nearest_rank_index(len(sorted_lat), 0.95)
    return {
        "enabled": enabled,
        "scenarios": len(scenarios),
        "interventions": interventions,
        "estimated_tokens_saved": tokens_saved,
        "mean_latency_ms": round(statistics.mean(latencies_ms), 3) if latencies_ms else 0.0,
        "p95_latency_ms": sorted_lat[p95_idx] if sorted_lat else 0.0,
        "results": results,
    }


def run_benchmark() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        large_file = tmp_path / "big.py"
        large_file.write_text("\n".join(f"x_{i} = {i}" for i in range(300)), encoding="utf-8")
        scenarios = _scenarios(large_file)

        ctrl_dir = tmp_path / "ctrl"
        ctrl_dir.mkdir()
        treat_dir = tmp_path / "treat"
        treat_dir.mkdir()

        control = _run_arm(False, scenarios, ctrl_dir)
        treatment = _run_arm(True, scenarios, treat_dir)
        total_bloat = sum(s["est_bloat_tokens"] for s in scenarios)
        net_saved = max(0, treatment["estimated_tokens_saved"] - control["estimated_tokens_saved"])
        cut_pct = round((net_saved / max(1, total_bloat)) * 100.0, 1)
        return {
            "total_potential_bloat_tokens": total_bloat,
            "net_tokens_saved": net_saved,
            "bloat_cut_pct": cut_pct,
            "control": control,
            "treatment": treatment,
        }


def format_markdown(report: dict[str, Any]) -> str:
    c = report["control"]
    t = report["treatment"]
    lines = [
        "## AGY Scope A/B Ablation Benchmark",
        "",
        "| Arm | Interventions | Est. Tokens Saved | Mean Latency (ms) | p95 Latency (ms) |",
        "| --- | ---: | ---: | ---: | ---: |",
        f"| Control (`AGY_HOOKS_DISABLED=1`) | {c['interventions']}/{c['scenarios']} | {c['estimated_tokens_saved']:,} | {c['mean_latency_ms']} | {c['p95_latency_ms']} |",
        f"| Treatment (AGY Scope enabled) | {t['interventions']}/{t['scenarios']} | {t['estimated_tokens_saved']:,} | {t['mean_latency_ms']} | {t['p95_latency_ms']} |",
        "",
        f"- **Estimated bloat prevented (treatment minus control):** {report['bloat_cut_pct']}% "
        f"({report['net_tokens_saved']:,} / {report['total_potential_bloat_tokens']:,} estimated tokens across "
        f"{t['scenarios']} synthetic scenarios)",
        "- Both arms run the real hook entrypoint; token figures are per-scenario estimates, not measured usage.",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run controlled A/B ablation benchmark for AGY Scope.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)
    report = run_benchmark()
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=True))
    else:
        print(format_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
