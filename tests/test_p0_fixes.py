import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import doctor  # noqa: E402
import hook_runner  # noqa: E402
import latency_breakdown as lb  # noqa: E402
import mcp_server  # noqa: E402
import pane_state  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import quota_collector as qc  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class TestP0Fixes(unittest.TestCase):
    def test_viewer_html_no_dead_render_metrics_or_pinned_id(self) -> None:
        html = (ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertNotIn("renderMetrics(", html)
        self.assertNotIn("state.pinnedSessionId", html)
        self.assertNotIn("var(--font-mono)", html)
        self.assertNotIn("--md-sys-typescale-font-plain", html)
        self.assertIn('colspan="7"', html)
        self.assertIn("state.usageRollups", html)

    def test_sliced_read_file_no_false_context_rot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            nodes = [
                {"type": "USER_EXPLICIT", "created_at": "2026-12-07T10:00:00Z"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 18000,
                    "output_tokens": 200,
                    "toolCalls": [
                        {"name": "read_file", "args": {"Path": "/tmp/big.py", "StartLine": 1, "EndLine": 200}},
                        {"name": "read_file", "args": {"Path": "/tmp/big.py", "StartLine": 201, "EndLine": 400}},
                        {"name": "read_file", "args": {"Path": "/tmp/big.py", "StartLine": 401, "EndLine": 600}},
                    ],
                },
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(transcript_path=tp)
            rot = res.get("context_rot") or {}
            self.assertEqual(rot.get("repeated_reads_files", 0), 0)

    def test_env_thresholds_apply_on_non_200k_ceiling(self) -> None:
        with patch.dict(os.environ, {"AGY_CONTEXT_WARN_TOKENS": "250000", "AGY_CONTEXT_URGENT_TOKENS": "350000"}):
            th = tm.thresholds_for_ceiling(512_000)
            self.assertEqual(th.warn_tokens, 250_000)
            self.assertEqual(th.urgent_tokens, 350_000)

    def test_pricing_haiku_o3_pro_and_opus_46(self) -> None:
        homes = lambda: []
        self.assertEqual(pc._resolve_pricing("claude-haiku-4-5", homes)[3], "Claude Haiku")
        self.assertEqual(pc._resolve_pricing("o3-pro", homes)[3], "GPT / Reasoning")
        opus46 = pc._resolve_pricing("claude-opus-4-6", homes)
        self.assertEqual(opus46[0], 5.00)
        self.assertEqual(opus46[2], 25.00)

    def test_ls_log_cortex_trajectory_no_false_positive_on_info_lines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "logs" / "language_server.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(
                "\n".join(f"INFO indexing source=CORTEX_TRAJECTORY step={i}" for i in range(10)) + "\n",
                encoding="utf-8",
            )
            diag = qc.scan_language_server_log(roots=[Path(td)])
            self.assertEqual(diag["fts_cortex_loop_count"], 0)
            self.assertEqual(diag["alerts"], [])

    def test_latency_load_nodes_reads_tail_and_classifies_user_idle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            lines = [json.dumps({"step_index": i, "type": "GENERIC", "created_at": f"2026-12-07T10:00:{i:02d}Z"}) for i in range(12)]
            tp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            tail = lb.load_nodes(tp, max_lines=5)
            self.assertEqual([n["step_index"] for n in tail], [7, 8, 9, 10, 11])

        nodes = [
            {"step_index": 0, "type": "PLANNER_RESPONSE", "created_at": "2026-12-07T10:00:00Z"},
            {"step_index": 1, "type": "USER_EXPLICIT", "created_at": "2026-12-07T10:05:00Z"},
        ]
        res = lb.analyze_latency(nodes)
        self.assertEqual(res["seconds_by_category"].get("user_idle"), 300)
        self.assertNotIn("model_thinking", res["seconds_by_category"])

    def test_auto_open_opt_out_and_swarm_alert_priority(self) -> None:
        with patch.dict(os.environ, {"AGY_SCOPE_AUTO_OPEN": "0"}):
            self.assertFalse(pane_state.should_remind("conv-123"))
            resp = hook_runner.handle_session_start({"conversationId": "conv-123"})
            msg = resp.get("systemMessage") or ""
            self.assertNotIn("open_agy_scope", msg)

        alerts = [
            "Misc advisory 1",
            "Misc advisory 2",
            "Misc advisory 3",
            "Misc advisory 4",
            "Misc advisory 5",
            "Misc advisory 6",
            "Stalled worker: worker-1 silent for 180s",
        ]
        prioritized = hook_runner._prioritize_alerts(alerts, max_alerts=6)
        self.assertEqual(prioritized[0], "Stalled worker: worker-1 silent for 180s")

    def test_get_context_health_compact_summary_and_full_detail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tp = home / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps({"type": "USER_EXPLICIT", "created_at": "2026-12-07T10:00:00Z"}) + "\n"
                + json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 18000,
                    "output_tokens": 200,
                }) + "\n",
                encoding="utf-8",
            )
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                summary_res = mcp_server._handle_tool_call("get_context_health", {"transcript_path": str(tp)})
                full_res = mcp_server._handle_tool_call("get_context_health", {"transcript_path": str(tp), "detail": "full"})
                self.assertIn("AGY Scope:", summary_res["content"][0]["text"])
                self.assertLess(len(summary_res["content"][0]["text"]), 600)
                self.assertEqual(summary_res["structuredContent"]["total_context_tokens"], 20000)
                parsed_full = json.loads(full_res["content"][0]["text"])
                self.assertEqual(parsed_full["total_context_tokens"], 20000)
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_doctor_runs_cleanly(self) -> None:
        report = doctor.run_doctor()
        self.assertTrue(report["ok"])
        names = {c["name"] for c in report["checks"]}
        self.assertIn("python", names)
        self.assertIn("hooks.json", names)
        self.assertIn("ui_viewer", names)


if __name__ == "__main__":
    unittest.main()
