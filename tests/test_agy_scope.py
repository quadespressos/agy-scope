import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(SCRIPTS_DIR))

import benchmark_agy_scope  # noqa: E402
import hook_runner  # noqa: E402
import mcp_server  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


class TestAgyScope(unittest.TestCase):
    def setUp(self) -> None:
        self._isolated_home_dir = tempfile.TemporaryDirectory()
        self._orig_env = {
            k: os.environ.get(k) for k in ("ANTIGRAVITY_HOME", "PLUGIN_DATA", "GEMINI_HOME")
        }
        os.environ["ANTIGRAVITY_HOME"] = self._isolated_home_dir.name
        os.environ.pop("PLUGIN_DATA", None)
        os.environ.pop("GEMINI_HOME", None)
        self._companion_patch = mock.patch.object(hook_runner, "_ensure_titlebar_companion", return_value=None)
        self._companion_patch.start()
        # Never spawn the detached `worker_health.py --refresh` child from in-process hook runs
        # (it outlives the test, leaks a ResourceWarning and could write to a real home).
        self._refresh_patch = mock.patch.object(hook_runner, "_should_spawn_rates_refresh", return_value=False)
        self._refresh_patch.start()
        mcp_server._storage_cache = None

    def tearDown(self) -> None:
        self._refresh_patch.stop()
        self._companion_patch.stop()
        mcp_server._storage_cache = None
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._isolated_home_dir.cleanup()

    def test_hooks_json_schema(self) -> None:
        data = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
        cfg = data["agy-scope"]
        self.assertIsInstance(cfg["PreInvocation"], list)
        self.assertIsInstance(cfg["PostInvocation"], list)
        self.assertIsInstance(cfg["Stop"], list)
        if "PreToolUse" in cfg:
            self.assertIn("matcher", cfg["PreToolUse"][0])
            self.assertIn("hooks", cfg["PreToolUse"][0])
        self.assertIn("matcher", cfg["PostToolUse"][0])
        self.assertIn("hooks", cfg["PostToolUse"][0])

    def test_healthy_transcript_no_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                        "output_tokens": 400,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertTrue(res["found"])
            self.assertEqual(res["total_context_tokens"], 50000)
            self.assertEqual(res["cache_hit_pct"], 90.0)
            self.assertEqual(res["alerts"], [])
            self.assertEqual(hook_runner.handle_pre_invocation({"transcriptPath": str(tp)}), {})

    def test_urgent_context_zero_cache_and_gap_alerts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-flash",
                        "input_tokens": 165000,
                        "cache_read_tokens": 0,
                        "output_tokens": 200,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:02:15Z",
                        "model": "gemini-4-flash",
                        "input_tokens": 170000,
                        "cache_read_tokens": 0,
                        "output_tokens": 200,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertGreaterEqual(len(res["alerts"]), 3)
            out = hook_runner.handle_pre_invocation({"transcriptPath": str(tp)})
            msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("URGENT", msg)
            self.assertIn("Cache-miss streak", msg)
            self.assertIn("Inter-turn gap", msg)

    def test_eof_chunk_warning_in_pre_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "input_tokens": 150000,
                        "cache_read_tokens": 0,
                    }
                ],
            )
            res = hook_runner.handle_pre_invocation({"transcriptPath": str(tp)})
            msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("unexpected EOF", msg)

            # PostToolUse returns {} and never auto-approves
            self.assertEqual(
                hook_runner.handle_post_tool_use({"toolCall": {"name": "manage_subagents", "args": {"Action": "list"}}}),
                {},
            )

    def test_killed_subagent_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "killed.json"
            tm.record_killed_subagents(["sub-123"], ledger_file=ledger)
            self.assertTrue(tm.is_killed_subagent("sub-123", ledger_file=ledger))
            self.assertFalse(tm.is_killed_subagent("sub-999", ledger_file=ledger))

    def test_session_start_opens_aux_pane(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(hook_runner, "_ensure_titlebar_companion") as mock_companion:
                res = hook_runner.handle_session_start({"workspacePath": td, "conversationId": "conv-abc"})
                mock_companion.assert_called_once()
                msg = res["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("agy-scope_agy-scope", msg)
                self.assertIn("open_agy_scope", msg)
                self.assertIn("conv-abc", msg)
                self.assertNotIn("Rule-bloat warning", msg)

                (Path(td) / "AGENTS.md").write_text("x" * 3500, encoding="utf-8")
                bloated = hook_runner.handle_session_start({"workspacePath": td})
                bmsg = bloated["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("open_agy_scope", bmsg)
                self.assertIn("Rule-bloat warning", bmsg)

    def test_mcp_handoff(self) -> None:
        tp_dir = Path(self._isolated_home_dir.name) / "brain" / "conv-handoff" / ".system_generated" / "logs"
        tp_dir.mkdir(parents=True, exist_ok=True)
        tp = tp_dir / "transcript.jsonl"
        _write_jsonl(
            tp,
            [{"type": "PLANNER_RESPONSE", "input_tokens": 12000, "cache_read_tokens": 108000}],
        )
        res = mcp_server._handle_tool_call(
            "prepare_clean_handoff",
            {"transcript_path": str(tp), "goal_summary": "Finish tests", "files_touched": ["a.py"]},
        )
        text = res["content"][0]["text"]
        self.assertIn("120,000 tokens", text)
        self.assertIn("Finish tests", text)

    def test_zero_arg_handoff_and_adaptive_learner(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "stats.db"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "content": "<USER_REQUEST>Fix auth bug</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "claude-sonnet-5-5-medium",
                        "input_tokens": 125000,
                        "cache_read_tokens": 0,
                        "tool_calls": [{"name": "edit_file", "arguments": {"Path": "/tmp/auth.py"}}],
                    },
                ],
            )
            extracted = tm.extract_handoff_context(transcript_path=tp)
            self.assertEqual(extracted["goal_summary"], "Fix auth bug")
            self.assertEqual(extracted["files_touched"], ["/tmp/auth.py"])

            # First 120K check fires; second check for same conv_id is cooled down
            m1 = tm.analyze_transcript(transcript_path=tp, conversation_id="conv-1", use_cooldowns=True, db_path=db)
            m2 = tm.analyze_transcript(transcript_path=tp, conversation_id="conv-1", use_cooldowns=True, db_path=db)
            self.assertTrue(any("125,000" in a for a in m1["alerts"]))
            self.assertFalse(any("125,000" in a for a in m2["alerts"]))

            # Record enough 25s-gap cache misses to lower learned gap threshold to 20s
            for _ in range(9):
                tl.record_turn(
                    conversation_id="conv-1",
                    model="gemini-4-neon-high",
                    total_context_tokens=50000,
                    input_tokens=50000,
                    cache_read_tokens=0,
                    cache_hit_pct=0.0,
                    inter_turn_gap_s=25.0,
                    db_path=db,
                )
            self.assertEqual(tl.learned_gap_threshold("gemini-4-neon-high", db_path=db), 20.0)
            insights = tl.get_learned_insights(db_path=db)
            self.assertEqual(insights["total_recorded_turns"], 9)

    def test_kpi_benchmark_suite(self) -> None:
        results = benchmark_agy_scope.run_benchmark()
        self.assertEqual(results["plugin"], "agy-scope")

        k1 = results["kpi1_anomaly_detection_recall_fpr"]
        self.assertEqual(k1["recall"], 1.0)
        self.assertEqual(k1["fpr"], 0.0)

        k2 = results["kpi2_telemetry_learner_accuracy"]
        self.assertEqual(k2["accuracy"], 1.0)

        k3 = results["kpi3_scan_throughput_mb_s"]
        self.assertGreater(k3["scan_throughput_mb_s"], 0.0)
        self.assertTrue(k3["bounded_found"])

        k4 = results["kpi4_mcp_resilience"]
        self.assertEqual(k4["resilience_score"], 1.0)

    def test_cost_estimation_and_mcp_app_ui(self) -> None:
        cost, savings, tier = tm.estimate_turn_cost("gemini-4-hydrogen-medium", 10000, 90000, 1000)
        self.assertGreater(cost, 0.0)
        self.assertGreater(savings, 0.0)
        self.assertEqual(tier, "Gemini 4 Hydrogen")

        tpath_dir = Path(self._isolated_home_dir.name) / "brain" / "conv-cost-ui" / ".system_generated" / "logs"
        tpath_dir.mkdir(parents=True, exist_ok=True)
        tpath = tpath_dir / "transcript.jsonl"
        tpath.write_text(
            "\n".join(
                [
                    json.dumps({"type": "USER_EXPLICIT", "content": "<USER_REQUEST>Build UI</USER_REQUEST>"}),
                    json.dumps(
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-02T15:00:00Z",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 20000,
                            "cache_read_tokens": 80000,
                            "output_tokens": 1200,
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        res = mcp_server._handle_tool_call("open_agy_scope", {"transcript_path": str(tpath)})
        sc = res.get("structuredContent") or {}
        m = sc.get("metrics") or {}
        self.assertTrue(m.get("found"))
        self.assertGreater(m.get("session_cost_usd", 0.0), 0.0)
        self.assertGreater(m.get("session_cache_savings_usd", 0.0), 0.0)
        self.assertEqual(len(m.get("recent_turns", [])), 1)

        self.assertTrue(mcp_server.VIEWER_HTML_PATH.is_file())
        html = mcp_server.VIEWER_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn("ui/initialize", html)
        self.assertIn("app_get_dashboard", html)
        self.assertIn("updateCacheWarmth", html)
        self.assertIn("latest_turn_penalty_usd", html)

    def test_kill_all_subagent_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            ledger = Path(td) / "killed.json"
            _write_jsonl(
                tp,
                [
                    {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "invoke_subagent", "arguments": {"Role": "Tester"}}]},
                    {"type": "TOOL_RESULT", "tool_name": "invoke_subagent", "content": '{"conversationId": "sub-killall-1"}'},
                    {"type": "TOOL_RESULT", "tool_name": "invoke_subagent", "content": '{"conversationId": "sub-killall-2"}'},
                ],
            )
            ids = tm.extract_subagent_ids_from_transcript(transcript_path=tp, conversation_id="parent-0")
            self.assertEqual(sorted(ids), ["sub-killall-1", "sub-killall-2"])
            tm.record_killed_subagents(ids, ledger_file=ledger)
            self.assertTrue(tm.is_killed_subagent("sub-killall-1", ledger_file=ledger))
            self.assertTrue(tm.is_killed_subagent("sub-killall-2", ledger_file=ledger))

    def test_pre_tool_use_eof_and_daemon_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [{"type": "PLANNER_RESPONSE", "input_tokens": 145000, "cache_read_tokens": 0}],
            )
            big_content = "\n".join(f"line {i}" for i in range(160))
            deny = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "write_file", "args": {"Path": "/tmp/a.py", "Content": big_content}},
                }
            )
            self.assertEqual(deny.get("decision"), "deny")
            self.assertIn("unexpected EOF", deny.get("reason", ""))

            small_ok = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "write_file", "args": {"Path": "/tmp/a.py", "Content": "short\n"}},
                }
            )
            self.assertEqual(small_ok, {})

            ask_daemon = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "npm run dev", "IsDaemon": False}}}
            )
            self.assertEqual(ask_daemon.get("decision"), "ask")
            self.assertIn("IsDaemon: true", ask_daemon.get("reason", ""))

            daemon_ok = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "npm run dev", "IsDaemon": True}}}
            )
            self.assertEqual(daemon_ok, {})

            existing_big = Path(td) / "big_existing.py"
            existing_big.write_text("\n".join(f"x = {i}" for i in range(90)), encoding="utf-8")
            deny_overwrite = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": str(existing_big), "Content": "x = 1\n", "Overwrite": True},
                    }
                }
            )
            self.assertEqual(deny_overwrite.get("decision"), "deny")
            self.assertIn("Diff-Only Edit", deny_overwrite.get("reason", ""))

            existing_small = Path(td) / "small_existing.py"
            existing_small.write_text("a = 1\nb = 2\n", encoding="utf-8")
            allow_small_overwrite = hook_runner.handle_pre_tool_use(
                {
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": str(existing_small), "Content": "a = 2\n", "Overwrite": True},
                    }
                }
            )
            self.assertEqual(allow_small_overwrite, {})

    def test_model_switch_compaction_and_cold_penalty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 10000,
                        "cache_read_tokens": 140000,
                    },
                    {
                        "type": "USER_EXPLICIT",
                        "content": [
                            {"type": "text", "text": "# Resuming from a compaction\nSummary..."},
                            {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
                        ],
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:10Z",
                        "model": "gemini-4-hydrogen-high",
                        "input_tokens": 110000,
                        "cache_read_tokens": 0,
                        "output_tokens": 500,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertTrue(res["compaction_detected"])
            self.assertEqual(res["pre_compaction_tokens"], 150000)
            self.assertEqual(res["post_compaction_tokens"], 110000)
            self.assertEqual(res["compaction_delta_tokens"], -40000)
            self.assertEqual(res["image_attachment_count"], 1)
            self.assertEqual(res["model_switches"], 1)
            # The first turn after a compaction is an expected cold miss, so it carries no cold penalty.
            self.assertEqual(res["latest_turn_penalty_usd"], 0.0)
            # ...and the only cold turn in this transcript is that post-compaction one.
            self.assertEqual(res["session_cold_cache_penalty_usd"], 0.0)
            self.assertEqual(res["cache_ttl_cliff_s"], 300)
            self.assertIsNotNone(res["latest_turn_ts"])
            self.assertTrue(any("Model/effort switch detected" in a for a in res["alerts"]))
            self.assertTrue(any("Post-compaction context remains high" in a for a in res["alerts"]))

    def test_context_spike_alert_and_subagent_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 20000,
                        "cache_read_tokens": 0,
                        "output_tokens": 200,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:10Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 35000,
                        "output_tokens": 300,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertEqual(res["latest_turn_delta_tokens"], 20000)
            self.assertTrue(any("Context spike: +20,000 tokens" in a for a in res["alerts"]))
            self.assertEqual(res["subagent_count"], 0)
            self.assertEqual(res["subagent_cost_usd"], 0.0)

    def test_model_ceiling_tps_breakdown_etag_and_invocation_num(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "USER_INPUT",
                        "text": "Analyze this module",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "completed_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-flash",
                        "input_tokens": 10000,
                        "cache_read_tokens": 70000,
                        "output_tokens": 500,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertEqual(res["compaction_ceiling"], 128000)
            self.assertEqual(res["native_context_limit"], 1048576)
            self.assertEqual(res["latest_tps"], 100.0)
            self.assertEqual(res["avg_tps"], 100.0)
            self.assertEqual(res["session_cache_hit_pct"], 87.5)
            self.assertIn("model_replies", res["context_breakdown"])
            self.assertIn("80,000/128,000", tm.format_statusline(res, style="pill"))

            # invocationNum > 1 suppresses routine 60% milestone nudges
            out_loop = hook_runner.handle_pre_invocation({"transcriptPath": str(tp), "invocationNum": 2})
            self.assertEqual(out_loop, {})

            # ETag short-circuiting in mcp_server
            p1 = mcp_server._build_dashboard_payload({"transcript_path": str(tp)})
            self.assertIn("etag", p1)
            self.assertIn("daily_trends", p1)
            self.assertIn("storage", p1)
            p2 = mcp_server._build_dashboard_payload({"transcript_path": str(tp), "etag": p1["etag"]})
            self.assertTrue(p2.get("unchanged"))

    def test_subagent_rollup_real_child_and_p0_p1_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            parent_id = "parent-conv-1234"
            child_id = "child-subagent-5678"
            parent_tp = root / "brain" / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
            child_tp = root / "brain" / child_id / ".system_generated" / "logs" / "transcript.jsonl"
            parent_tp.parent.mkdir(parents=True, exist_ok=True)
            child_tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                parent_tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z", "text": "Run audit"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 30000,
                        "output_tokens": 200,
                        "tool_calls": [{"name": "invoke_subagent", "arguments": {"conversationId": child_id}}],
                    },
                    {
                        "type": "GENERIC",
                        "created_at": "2026-12-02T10:00:10Z",
                        "content": f'{{"conversationId": "{child_id}"}}',
                    },
                ],
            )
            _write_jsonl(
                child_tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:08Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 8000,
                        "output_tokens": 300,
                    }
                ],
            )
            old_env = os.environ.get("ANTIGRAVITY_HOME")
            os.environ["ANTIGRAVITY_HOME"] = str(root)
            try:
                res = tm.analyze_transcript(transcript_path=parent_tp, conversation_id=parent_id)
                self.assertEqual(res["subagent_count"], 1)
                self.assertEqual(res["subagent_turns"], 1)
                self.assertGreater(res["subagent_cost_usd"], 0.0)
                self.assertGreater(res["combined_session_cost_usd"], res["session_cost_usd"])
            finally:
                if old_env is None:
                    os.environ.pop("ANTIGRAVITY_HOME", None)
                else:
                    os.environ["ANTIGRAVITY_HOME"] = old_env

            # Test [Attachment: image/png] text marker detection & >=300K silent bloat alert
            bloat_tp = root / "bloat.jsonl"
            _write_jsonl(
                bloat_tp,
                [
                    {"type": "USER_EXPLICIT", "content": "# Resuming from a compaction\n[Attachment: image/png (shot.png)]"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:05:00Z",
                        "model": "gemini-3-flash",
                        "input_tokens": 10000,
                        "cache_read_tokens": 300000,
                        "output_tokens": 400,
                    },
                ],
            )
            bloat_res = tm.analyze_transcript(transcript_path=bloat_tp)
            self.assertEqual(bloat_res["image_attachment_count"], 1)
            self.assertTrue(any("CRITICAL SILENT BLOAT" in a for a in bloat_res["alerts"]))

            # Test PreToolUse edit_file >16KB deny & enter_plan_mode ask
            deny_edit = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(bloat_tp),
                    "toolCall": {"name": "edit_file", "args": {"Replacement": "x" * 17000}},
                }
            )
            self.assertEqual(deny_edit.get("decision"), "deny")
            ask_plan = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(bloat_tp),
                    "toolCall": {"name": "enter_plan_mode", "args": {}},
                }
            )
            self.assertEqual(ask_plan.get("decision"), "ask")

    def test_old_session_auto_detection_via_annotation_and_active_session(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            old_id = "11111111-1111-1111-1111-111111111111"
            new_id = "22222222-2222-2222-2222-222222222222"
            old_tp = home / "brain" / old_id / ".system_generated" / "logs" / "transcript.jsonl"
            new_tp = home / "brain" / new_id / ".system_generated" / "logs" / "transcript.jsonl"
            old_tp.parent.mkdir(parents=True, exist_ok=True)
            new_tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                old_tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-01T10:00:00Z", "content": "Old session task"},
                    {"type": "PLANNER_RESPONSE", "created_at": "2026-12-01T10:00:05Z", "model": "gemini-4-hydrogen-medium", "input_tokens": 5000, "cache_read_tokens": 1000, "output_tokens": 100},
                ],
            )
            _write_jsonl(
                new_tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z", "content": "New session task"},
                    {"type": "PLANNER_RESPONSE", "created_at": "2026-12-02T10:00:05Z", "model": "gemini-4-hydrogen-medium", "input_tokens": 5000, "cache_read_tokens": 1000, "output_tokens": 100},
                ],
            )
            os.utime(old_tp, (1700000000, 1700000000))
            os.utime(new_tp, (1700001000, 1700001000))

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                # Initially, new_id is most recent by transcript mtime
                resolved = tm.find_transcript_path(auto_discover=True)
                self.assertEqual(resolved, new_tp)

                # Opening old_id in IDE updates annotations/<old_id>.pbtxt last_user_view_time
                ann_dir = home / "annotations"
                ann_dir.mkdir(parents=True, exist_ok=True)
                (ann_dir / f"{old_id}.pbtxt").write_text(
                    'title: "Old Auth Bugfix"\nlast_user_view_time: { seconds: 1900005000 nanos: 0 }\n',
                    encoding="utf-8",
                )
                resolved_after_view = tm.find_transcript_path(auto_discover=True)
                self.assertEqual(resolved_after_view, old_tp)
                recent = tm.list_recent_conversations(limit=5)
                self.assertEqual(recent[0]["conversation_id"], old_id)
                self.assertEqual(recent[0]["title"], "Old Auth Bugfix")

                # Hook invocation alone must NOT steal Follow-Latest; only a newer user step does
                hook_runner.handle_pre_invocation({"conversationId": new_id, "transcriptPath": str(new_tp)})
                self.assertEqual(tm.find_transcript_path(auto_discover=True), old_tp)
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_swarm_members_rollup_and_kill_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            coord_id = "coord-swarm-0001"
            coord_tp = home / "brain" / coord_id / ".system_generated" / "logs" / "transcript.jsonl"
            coord_tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                coord_tp,
                [
                    {"step_index": 0, "type": "USER_INPUT", "text": "Run swarm audit"},
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 10000,
                        "output_tokens": 200,
                        "created_at": "2026-12-02T17:40:00Z",
                    },
                ],
            )

            members_dict: dict[str, dict[str, object]] = {
                "coordinator": {"conversation_id": coord_id, "role": "coordinator", "killed": False}
            }
            # Create 10 swarm workers (> old 8-child cap) without conversationId in parent transcript
            for idx in range(10):
                wid = f"swarm-worker-{idx:02d}"
                wname = f"worker-{idx:02d}"
                members_dict[wname] = {
                    "conversation_id": wid,
                    "role": "worker",
                    "killed": idx == 9,
                }
                wtp = home / "brain" / wid / ".system_generated" / "logs" / "transcript.jsonl"
                wtp.parent.mkdir(parents=True, exist_ok=True)
                _write_jsonl(
                    wtp,
                    [
                        {
                            "step_index": 0,
                            "type": "PLANNER_RESPONSE",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 2000,
                            "cache_read_tokens": 4000,
                            "output_tokens": 100,
                            "created_at": "2026-12-02T17:41:00Z",
                        }
                    ],
                )

            swarm_file = home / "brain" / coord_id / ".system_generated" / "swarm" / "members.json"
            swarm_file.parent.mkdir(parents=True, exist_ok=True)
            swarm_file.write_text(
                json.dumps({"title": "Security Audit Swarm", "members": members_dict}),
                encoding="utf-8",
            )

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                res = tm.analyze_transcript(transcript_path=coord_tp, conversation_id=coord_id)
                self.assertEqual(res["subagent_count"], 10)
                self.assertEqual(res["subagent_turns"], 10)
                self.assertEqual(res["swarm_title"], "Security Audit Swarm")
                self.assertEqual(res["swarm_member_count"], 10)
                self.assertGreater(res["subagent_cost_usd"], 0.0)
                by_name = {s["name"]: s for s in res["subagents"]}
                self.assertEqual(by_name["worker-00"]["kind"], "swarm")
                self.assertFalse(by_name["worker-00"]["killed"])
                self.assertTrue(by_name["worker-09"]["killed"])

                # Test PostToolUse swarm kill records the worker's conversation_id
                hook_runner.handle_post_tool_use(
                    {
                        "conversationId": coord_id,
                        "transcriptPath": str(coord_tp),
                        "toolCall": {"name": "swarm", "args": {"action": "kill", "name": "worker-01"}},
                    }
                )
                self.assertTrue(tm.is_killed_subagent("swarm-worker-01"))
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_512k_ceiling_no_false_compaction_and_hash_tool_sig(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            long_prefix = "x" * 220
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-carbon-medium",
                        "duration_ms": 2000,
                        "input_tokens": 20000,
                        "cache_read_tokens": 300000,
                        "output_tokens": 400,
                        "tool_calls": [{"name": "edit_file", "arguments": {"Content": long_prefix + "A"}}],
                    },
                    {
                        "type": "TOOL_RESPONSE",
                        "text": 'if "resuming from a compaction" in ntext.lower():',
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-carbon-medium",
                        "duration_ms": 2000,
                        "input_tokens": 20000,
                        "cache_read_tokens": 300000,
                        "output_tokens": 400,
                        "tool_calls": [{"name": "edit_file", "arguments": {"Content": long_prefix + "B"}}],
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertEqual(res["compaction_ceiling"], 512000)
            self.assertFalse(res["compaction_detected"])
            self.assertFalse(any("CRITICAL SILENT BLOAT" in a for a in res["alerts"]))
            self.assertEqual(res["repeated_tool_streak"], 1)
            self.assertEqual(res["latest_tps"], 200.0)
            self.assertEqual(
                tm._classify_model_switch("gemini-4-hydrogen-high", "gemini-4-hydrogen-tiered-high"),
                "tiered_backend",
            )

    def test_adaptive_ceiling_live_idle_gap_and_full_session_cost(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "stats.db"
            tp = Path(td) / "transcript.jsonl"
            # 1. Adaptive ceiling learns from 2 compaction observations
            tl.record_model_ceiling_observation("claude-sonnet-5-5-medium", 510000, pre_compaction_tokens=510000, db_path=db)
            tl.record_model_ceiling_observation("claude-sonnet-5-5-medium", 512000, pre_compaction_tokens=512000, db_path=db)
            self.assertEqual(tl.learned_compaction_ceiling("claude-sonnet-5-5-medium", 200000, db_path=db), 512000)

            # 2. Live idle gap + full-session cost cache when max_nodes truncates tail
            nodes = []
            for i in range(6):
                nodes.append({"type": "USER_EXPLICIT", "text": f"Turn {i}"})
                nodes.append(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": f"2020-01-01T10:0{i}:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 10000,
                        "cache_read_tokens": 30000,
                        "output_tokens": 500,
                    }
                )
            _write_jsonl(tp, nodes)
            res = tm.analyze_transcript(
                transcript_path=tp,
                conversation_id="conv-full",
                max_nodes=4,
                include_live_idle_gap=True,
                db_path=db,
            )
            single_cost, _, _ = tm.estimate_turn_cost("gemini-4-hydrogen-medium", 10000, 30000, 500)
            self.assertAlmostEqual(res["session_cost_usd"], round(single_cost * 6, 6), places=5)

            # Live idle gap fires when latest turn is >= gap_threshold ago (e.g. 135s > 120s default)
            from datetime import datetime, timezone, timedelta
            old_iso = (datetime.now(timezone.utc) - timedelta(seconds=135)).isoformat().replace("+00:00", "Z")
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": old_iso,
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 10000,
                        "cache_read_tokens": 30000,
                        "output_tokens": 500,
                    }
                ],
            )
            idle_res = tm.analyze_transcript(transcript_path=tp, include_live_idle_gap=True, db_path=db)
            self.assertTrue(any("Idle gap before turn:" in a for a in idle_res["alerts"]))

    def test_idle_wakeup_and_subagent_resume_ignore_generic_and_quoted_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            db = Path(tmp) / "cg.db"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "USER_EXPLICIT",
                        "text": "Quoted: idle for 30m with background tasks and interrupted subagents are being resumed automatically",
                    },
                    {
                        "type": "GENERIC",
                        "content": "idle for 30m with background tasks; interrupted subagents are being resumed automatically",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 20000,
                        "output_tokens": 100,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertFalse(res["idle_30m_wakeup_detected"])
            self.assertFalse(res["interrupted_subagent_resume_detected"])

            _write_jsonl(
                tp,
                [
                    {
                        "type": "SYSTEM_MESSAGE",
                        "text": "Agent idle for 30m with background tasks",
                    },
                    {
                        "type": "USER_INPUT",
                        "text": "[Notice] Interrupted subagents are being resumed automatically",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 20000,
                        "output_tokens": 100,
                    },
                ],
            )
            res2 = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertTrue(res2["idle_30m_wakeup_detected"])
            self.assertTrue(res2["interrupted_subagent_resume_detected"])

    def test_steps_since_user_ignores_system_and_subagent_messages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "Start work"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 20000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5500,
                        "cache_read_tokens": 20000,
                    },
                    {
                        "type": "USER_EXPLICIT",
                        "text": "<SYSTEM_MESSAGE>\nBackground task update\n</SYSTEM_MESSAGE>",
                    },
                    {
                        "type": "USER_EXPLICIT",
                        "text": "[Message] timestamp=2026-12-03T00:00:00Z sender=sub-123 content=Done",
                    },
                    {
                        "type": "USER_INPUT",
                        "text": "<system_message>[Message] sender=sub-456 Agent idle for 30m with background tasks</system_message>",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 6000,
                        "cache_read_tokens": 20000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 6500,
                        "cache_read_tokens": 20000,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertEqual(res["steps_since_user_turn"], 4)
            self.assertFalse(res["idle_30m_wakeup_detected"])

    def test_prefix_invalidation_clears_on_recovery_and_ignores_mild_compaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"

            # 1. Drop without gap/switch/compaction triggers prefix_invalidation_detected
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "Go"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 45000,
                        "cache_read_tokens": 5000,
                    },
                ],
            )
            res_drop = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertTrue(res_drop["prefix_invalidation_detected"])
            self.assertTrue(any("Prefix invalidation:" in a for a in res_drop["alerts"]))

            # 2. Subsequent turn recovers (cached > 0) -> clears prefix_invalidation_detected
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "Go"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 45000,
                        "cache_read_tokens": 5000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:10Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                    },
                ],
            )
            res_rec = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertFalse(res_rec["prefix_invalidation_detected"])
            self.assertFalse(any("Prefix invalidation:" in a for a in res_rec["alerts"]))

            # 3. Mild compaction (CHECKPOINT followed by >=80% context turn) does NOT trigger prefix invalidation
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "Go"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                    },
                    {"type": "CHECKPOINT", "text": "Compacted"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-02T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 40000,
                        "cache_read_tokens": 5000,
                    },
                ],
            )
            res_compact = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertFalse(res_compact["prefix_invalidation_detected"])

    def test_model_mismatch_and_small_delta_rebill(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"

            # 1. Matching UI model vs PLANNER_RESPONSE.model
            _write_jsonl(
                tp,
                [
                    {"type": "USER_SETTINGS_CHANGE", "selected_model": "gemini-4-hydrogen-medium"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 28000,
                    },
                ],
            )
            res_match = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertFalse(res_match["model_mismatch_detected"])

            # 2. Mismatched latest USER_SETTINGS_CHANGE vs PLANNER_RESPONSE.model
            _write_jsonl(
                tp,
                [
                    {"type": "USER_SETTINGS_CHANGE", "selected_model": "gemini-4-hydrogen-medium"},
                    {"type": "USER_SETTINGS_CHANGE", "selected_model": "claude-sonnet-5-5-medium"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 28000,
                    },
                ],
            )
            res_mismatch = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertTrue(res_mismatch["model_mismatch_detected"])
            self.assertTrue(any("Model mismatch:" in a for a in res_mismatch["alerts"]))

            # 3. small_delta_rebill: triggers on <2050 delta with <90% cache hit, even post-compaction
            _write_jsonl(
                tp,
                [
                    {"type": "CHECKPOINT", "text": "Compacted"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 25000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 6000,
                        "cache_read_tokens": 25000,
                    },
                ],
            )
            res_rebill = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertTrue(res_rebill["small_delta_rebill"])

            # 4. small_delta_rebill: does NOT trigger when cache_hit_pct >= 90% and cached > 0
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 28000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2500,
                        "cache_read_tokens": 28500,
                    },
                ],
            )
            res_high_hit = tm.analyze_transcript(transcript_path=tp, db_path=db)
            self.assertFalse(res_high_hit["small_delta_rebill"])

    def test_milestones_reset_gap_cooldown_and_pending_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "stats.db"

            first = tl.check_and_mark_milestones("conv-m", 145000, db_path=db)
            self.assertEqual(first, {"show_120k": False, "show_140k": True})
            self.assertEqual(tl.check_and_mark_milestones("conv-m", 150000, db_path=db), {"show_120k": False, "show_140k": False})

            # Reset once per compaction_count
            self.assertTrue(tl.reset_milestones_on_compaction("conv-m", compaction_count=1, db_path=db))
            self.assertFalse(tl.reset_milestones_on_compaction("conv-m", compaction_count=1, db_path=db))
            after_reset = tl.check_and_mark_milestones("conv-m", 125000, db_path=db)
            self.assertEqual(after_reset, {"show_120k": True, "show_140k": False})

            # Gap warning cooldown
            self.assertTrue(tl.check_and_mark_gap_warning("conv-g", cooldown_s=300.0, now_ts=1000.0, db_path=db))
            self.assertFalse(tl.check_and_mark_gap_warning("conv-g", cooldown_s=300.0, now_ts=1200.0, db_path=db))
            self.assertTrue(tl.check_and_mark_gap_warning("conv-g", cooldown_s=300.0, now_ts=1301.0, db_path=db))

            # Pending warnings queue / pop roundtrip
            tl.queue_pending_warning("conv-w", "noisy_command", "Noisy command: test", db_path=db)
            popped = tl.pop_pending_warnings("conv-w", db_path=db)
            self.assertEqual(len(popped), 1)
            self.assertEqual(popped[0]["category"], "noisy_command")
            self.assertEqual(popped[0]["message"], "Noisy command: test")
            self.assertEqual(tl.pop_pending_warnings("conv-w", db_path=db), [])

    def test_post_tool_use_to_pre_invocation_roundtrip_and_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 145000,
                        "cache_read_tokens": 0,
                    }
                ],
            )
            orig_plugin_data = os.environ.get("PLUGIN_DATA")
            orig_agy_home = os.environ.get("ANTIGRAVITY_HOME")
            os.environ["PLUGIN_DATA"] = td
            os.environ["ANTIGRAVITY_HOME"] = td
            try:
                conv_id = "conv-roundtrip"
                # 1. run_command with IsDaemon=false
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "npm run dev", "IsDaemon": False}},
                })
                # 2. Noisy pytest command
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest tests/"}},
                })
                # 3. Whole-file read_file without StartLine (on a real >200-line file; unstat-able paths fail open)
                big_read = Path(td) / "big.py"
                big_read.write_text("\n".join(f"x = {i}" for i in range(400)), encoding="utf-8")
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "read_file", "args": {"Path": str(big_read)}},
                })
                # 4. Oversized multi_replace_file_content ReplacementChunks
                big_chunk = "\n".join(f"line {i}" for i in range(160))
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "transcriptPath": str(tp),
                    "toolCall": {
                        "name": "multi_replace_file_content",
                        "args": {"ReplacementChunks": [{"ReplacementContent": big_chunk}]},
                    },
                })

                pre_out = hook_runner.handle_pre_invocation({
                    "conversationId": conv_id,
                    "transcriptPath": str(tp),
                    "invocationNum": 2,
                })
                msg = pre_out["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Daemon guard:", msg)
                self.assertIn("Noisy command:", msg)
                self.assertIn("Whole-file read:", msg)
                self.assertIn("Oversized edit:", msg)
                # Second PreInvocation has no duplicate queued warnings
                self.assertEqual(tl.pop_pending_warnings(conv_id), [])
            finally:
                if orig_plugin_data is None:
                    os.environ.pop("PLUGIN_DATA", None)
                else:
                    os.environ["PLUGIN_DATA"] = orig_plugin_data
                if orig_agy_home is None:
                    os.environ.pop("ANTIGRAVITY_HOME", None)
                else:
                    os.environ["ANTIGRAVITY_HOME"] = orig_agy_home

            # Path traversal rejection on conversation_id
            self.assertIsNone(tm.find_transcript_path(conversation_id="../etc"))
            trav = tm.analyze_transcript(conversation_id="../etc")
            self.assertFalse(trav["found"])

    def test_8_bucket_context_breakdown_and_qa_quota_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"
            _write_jsonl(
                tp,
                [
                    {"type": "CHECKPOINT", "text": "Compaction summary text"},
                    {
                        "type": "USER_EXPLICIT",
                        "text": (
                            "<user_rules>Rule A</user_rules>"
                            "<mcp_servers>Server B</mcp_servers>"
                            "<skills>Skill C</skills>"
                            "<USER_REQUEST>Build feature</USER_REQUEST>"
                        ),
                    },
                    {"type": "USER_INPUT", "text": "[Message] sender=sub-1 content=Subagent output"},
                    {"type": "TOOL_RESULT", "text": "Tool result payload"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 10000,
                        "cache_read_tokens": 40000,
                        "output_tokens": 200,
                        "text": "Planner reply",
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, db_path=db)
            bd = res["context_breakdown"]
            expected_keys = (
                "system_rules",
                "mcp_tools",
                "skills",
                "user_messages",
                "model_replies",
                "tool_results",
                "compaction_summary",
                "subagents",
                "user_system",
            )
            for k in expected_keys:
                self.assertIn(k, bd)
                self.assertGreater(bd[k], 0, f"Expected bucket {k} > 0")
            self.assertEqual(
                bd["user_system"],
                bd["system_rules"] + bd["mcp_tools"] + bd["skills"] + bd["user_messages"],
            )

            # read_qa_quota_snapshot
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [Path(td)]
            try:
                self.assertIsNone(tm.read_qa_quota_snapshot())
                snap_file = Path(td) / "qa_quota_snapshots.jsonl"
                _write_jsonl(
                    snap_file,
                    [
                        {
                            "quota_pools": [
                                {
                                    "name": "Gemini 4",
                                    "remainingPct": 75.5,
                                    "resetTimeIso": "2026-12-03T00:00:00Z",
                                }
                            ]
                        }
                    ],
                )
                snap = tm.read_qa_quota_snapshot()
                self.assertIsNotNone(snap)
                self.assertEqual(
                    snap["quota_pools"],
                    [{"name": "Gemini 4", "remainingPct": 75.5, "resetTimeIso": "2026-12-03T00:00:00Z"}],
                )
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_compaction_pending_turn_resets_stale_context(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "USER_INPUT",
                        "content": "<USER_REQUEST>hello</USER_REQUEST>",
                        "created_at": "2026-12-03T00:49:00Z",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2295,
                        "cache_read_tokens": 183161,
                        "output_tokens": 597,
                        "created_at": "2026-12-03T00:50:02Z",
                    },
                    {
                        "type": "USER_INPUT",
                        "content": "<USER_REQUEST>/compact</USER_REQUEST>",
                        "created_at": "2026-12-03T00:50:10Z",
                    },
                    {
                        "type": "CHECKPOINT",
                        "input_tokens": 2138,
                        "cache_read_tokens": 185454,
                        "output_tokens": 400,
                        "content": "# Resuming from a compaction\n" + ("summary " * 500),
                        "created_at": "2026-12-03T00:50:15Z",
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, db_path=db, use_cooldowns=False)
            self.assertTrue(res["compaction_detected"])
            self.assertTrue(res["compaction_pending_turn"])
            self.assertEqual(res["pre_compaction_tokens"], 185456)
            self.assertIsNone(res["post_compaction_tokens"])
            self.assertLess(res["total_context_tokens"], 5000)
            self.assertFalse(any("URGENT:" in a or ">=140K" in a or "185,456" in a for a in res["alerts"]))
            self.assertTrue(any("Compaction detected" in a for a in res["alerts"]))

    def test_pending_warning_dedup_and_false_positive_read_cmd_filters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "stats.db"
            small_file = Path(td) / "small.py"
            small_file.write_text("print('hi')\n" * 10, encoding="utf-8")
            big_file = Path(td) / "big.py"
            big_file.write_text("x = 1\n" * 250, encoding="utf-8")

            # 1. queue_pending_warning deduplicates identical warnings
            for _ in range(3):
                tl.queue_pending_warning("conv-dedup", "whole_file_read", "Whole-file read: dup", db_path=db)
            popped = tl.pop_pending_warnings("conv-dedup", db_path=db)
            self.assertEqual(len(popped), 1)

            orig_plugin_data = os.environ.get("PLUGIN_DATA")
            orig_agy_home = os.environ.get("ANTIGRAVITY_HOME")
            os.environ["PLUGIN_DATA"] = td
            os.environ["ANTIGRAVITY_HOME"] = td
            try:
                conv_id = "conv-fp"
                # Small existing file and media file should NOT queue whole_file_read
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "toolCall": {"name": "read_file", "args": {"Path": str(small_file)}},
                })
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "toolCall": {"name": "read_file", "args": {"Path": str(Path(td) / "shot.png")}},
                })
                # Bounded git log and piped pytest should NOT queue noisy_command
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "git log -n 10 --oneline"}},
                })
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q tests/"}},
                })
                self.assertEqual(tl.pop_pending_warnings(conv_id), [])

                # Large existing file (>200 lines) without StartLine/EndLine DOES queue
                hook_runner.handle_post_tool_use({
                    "conversationId": conv_id,
                    "toolCall": {"name": "read_file", "args": {"Path": str(big_file)}},
                })
                warns = tl.pop_pending_warnings(conv_id)
                self.assertEqual(len(warns), 1)
                self.assertEqual(warns[0]["category"], "whole_file_read")
            finally:
                if orig_plugin_data is None:
                    os.environ.pop("PLUGIN_DATA", None)
                else:
                    os.environ["PLUGIN_DATA"] = orig_plugin_data
                if orig_agy_home is None:
                    os.environ.pop("ANTIGRAVITY_HOME", None)
                else:
                    os.environ["ANTIGRAVITY_HOME"] = orig_agy_home

    def test_camelcase_createdat_title_skip_and_mcp_auto_discover(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cid = "33333333-3333-3333-3333-333333333333"
            tp = home / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                tp,
                [
                    {"type": "USER_INPUT", "text": "<SYSTEM_MESSAGE>Startup notice</SYSTEM_MESSAGE>"},
                    {"type": "USER_INPUT", "text": "[Message] sender=coord content=hi"},
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Audit plugin</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "createdAt": "2026-12-02T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 25000,
                        "output_tokens": 100,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "createdAt": "2026-12-02T10:00:45Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5200,
                        "cache_read_tokens": 25000,
                        "output_tokens": 100,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp)
            self.assertEqual(res["title"], "Audit plugin")
            self.assertEqual(res["inter_turn_gap_seconds"], 45.0)
            self.assertIsNotNone(res["latest_turn_ts"])

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                health = mcp_server._handle_tool_call("get_context_health", {})
                self.assertEqual(health["structuredContent"]["conversation_id"], cid)
                self.assertEqual(health["structuredContent"]["title"], "Audit plugin")
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_live_quota_poolname_fast_context_summary_session_debounce_and_ui_a11y(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            snap_file = home / "qa_quota_snapshots.jsonl"
            _write_jsonl(
                snap_file,
                [
                    {
                        "capturedAt": "2026-12-02T23:51:14.920Z",
                        "pools": [
                            {
                                "poolName": "Gemini 4",
                                "remainingFraction": 0.753,
                                "resetTimeIso": "2026-12-03T00:54:15Z",
                            },
                            {
                                "poolName": "Claude",
                                "remainingPct": 42.0,
                                "resetTimeIso": "2026-12-03T01:00:00Z",
                            },
                        ],
                    }
                ],
            )
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                snap = tm.read_qa_quota_snapshot()
                self.assertIsNotNone(snap)
                self.assertEqual(snap["quota_pools"][0]["name"], "Gemini 4")
                self.assertAlmostEqual(snap["quota_pools"][0]["remainingPct"], 75.3, places=1)
                self.assertEqual(snap["quota_pools"][1]["name"], "Claude")
                self.assertEqual(snap["quota_pools"][1]["remainingPct"], 42.0)

                # record_active_session debounces identical writes within 15s
                tm.record_active_session("conv-123", workspace_path="/ws", transcript_path="/ws/t.jsonl")
                active_file = home / "agy_scope_active_session.json"
                first_mtime = active_file.stat().st_mtime_ns
                first_updated = json.loads(active_file.read_text(encoding="utf-8"))["updated_at"]
                tm.record_active_session("conv-123", workspace_path="/ws", transcript_path="/ws/t.jsonl")
                second_updated = json.loads(active_file.read_text(encoding="utf-8"))["updated_at"]
                self.assertEqual(first_mtime, active_file.stat().st_mtime_ns)
                self.assertEqual(first_updated, second_updated)

                # Fast-path get_latest_context_summary & include_subagents=False / include_quota=False
                tp = home / "transcript.jsonl"
                _write_jsonl(
                    tp,
                    [
                        {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Test</USER_REQUEST>"},
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-02T10:00:00Z",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 12000,
                            "cache_read_tokens": 140000,
                            "output_tokens": 450,
                        },
                    ],
                )
                fast = tm.get_latest_context_summary(transcript_path=tp)
                self.assertTrue(fast["has_planner_data"])
                self.assertEqual(fast["total_context_tokens"], 152000)
                self.assertEqual(fast["compaction_ceiling"], 512000)

                lean = tm.analyze_transcript(transcript_path=tp, include_subagents=False, include_quota=False)
                self.assertEqual(lean["total_context_tokens"], 152000)
                self.assertNotIn("quota_pools", lean)
                self.assertEqual(lean["subagents"], [])
            finally:
                tm.candidate_antigravity_homes = orig_homes

        viewer_html = (PLUGIN_ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn("p?.remainingPct", viewer_html)
        self.assertIn("p?.poolName", viewer_html)
        self.assertIn("Out: ${outTok.toLocaleString()}t", viewer_html)
        self.assertIn("@media (max-width: 440px)", viewer_html)
        self.assertIn("e.key === 'Escape'", viewer_html)
        self.assertIn("Generating clean handoff", viewer_html)

    def test_react_error_cascade_breaker_and_pre_invocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tp = tmp_path / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Fix build</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 18000,
                    },
                    {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 0."},
                    {"type": "GENERIC", "status": "ERROR", "content": "Encountered error in step execution: fail 1"},
                    {"type": "TOOL_RESULT", "is_error": True, "content": "fail 2"},
                    {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 2."},
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, include_subagents=False, include_quota=False)
            self.assertEqual(res["react_error_streak"], 3)
            self.assertIn("react_cascade", res["anomalies"])
            self.assertTrue(any("ReAct error cascade:" in a for a in res["alerts"]))

            out = hook_runner.handle_pre_invocation({"transcriptPath": str(tp), "invocationNum": 2})
            msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("ReAct error cascade:", msg)

            # Passing tool node after failures resets the tail streak
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Fix build</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 2000,
                        "cache_read_tokens": 18000,
                    },
                    {"type": "GENERIC", "status": "ERROR", "content": "fail 1"},
                    {"type": "GENERIC", "status": "ERROR", "content": "fail 2"},
                    {"type": "GENERIC", "status": "ERROR", "content": "fail 3"},
                    {"type": "GENERIC", "status": "DONE", "content": "Command exited with code 0."},
                ],
            )
            res_ok = tm.analyze_transcript(transcript_path=tp, include_subagents=False, include_quota=False)
            self.assertEqual(res_ok["react_error_streak"], 0)
            self.assertNotIn("react_cascade", res_ok["anomalies"])

    def test_pattern_classification_parallel_collision_and_swarm_pingpong(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1. Parallel collision (>= 2 concurrent invoke_subagent calls)
            tp_par = tmp_path / "parallel.jsonl"
            _write_jsonl(
                tp_par,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Audit modules</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 3000,
                        "cache_read_tokens": 25000,
                        "toolCalls": [
                            {"name": "invoke_subagent", "args": {"Role": "Auditor A"}},
                            {"name": "invoke_subagent", "args": {"Role": "Auditor B"}},
                        ],
                    },
                ],
            )
            par_res = tm.analyze_transcript(transcript_path=tp_par, include_subagents=False, include_quota=False)
            self.assertEqual(par_res["orchestration_pattern"], "parallel")
            self.assertGreaterEqual(par_res["concurrent_subagents"], 2)
            self.assertIn("parallel_collision", par_res["anomalies"])
            par_hook = hook_runner.handle_pre_invocation({"transcriptPath": str(tp_par), "invocationNum": 2})
            self.assertIn("Parallel collision risk:", par_hook["injectSteps"][0]["systemMessage"]["systemMessage"])

            # 2. Swarm ping-pong (climbing uncached input tokens across swarm cycles)
            tp_swarm = tmp_path / "swarm.jsonl"
            _write_jsonl(
                tp_swarm,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Swarm work</USER_REQUEST>"},
                    *[
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": f"2026-12-03T10:00:0{i}Z",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 4000 + i * 1500,
                            "cache_read_tokens": 20000,
                            "toolCalls": [{"name": "swarm", "args": {"action": "status"}}],
                        }
                        for i in range(5)
                    ],
                ],
            )
            sw_res = tm.analyze_transcript(transcript_path=tp_swarm, include_subagents=False, include_quota=False)
            self.assertEqual(sw_res["orchestration_pattern"], "swarm")
            self.assertTrue(sw_res["swarm_pingpong"])
            self.assertIn("swarm_pingpong", sw_res["anomalies"])
            self.assertTrue(any("Swarm/loop ping-pong:" in a for a in sw_res["alerts"]))

    def test_pattern_state_atomic_write_and_mcp_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tp = tmp_path / "conv-pat-1" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Delegate</USER_REQUEST>"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 3000,
                        "cache_read_tokens": 20000,
                        "toolCalls": [{"name": "invoke_subagent", "args": {"Role": "Helper"}}],
                    },
                ],
            )
            state_file = tmp_path / "agy_scope_pattern_state.json"
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            try:
                mcp_res = mcp_server._handle_tool_call(
                    "get_context_health",
                    {"transcript_path": str(tp), "conversation_id": "conv-pat-1"},
                )
                sc = mcp_res["structuredContent"]
                self.assertEqual(sc["orchestration_pattern"], "coordinator")
                self.assertIn("anomalies", sc)
                self.assertTrue(state_file.is_file())
                state_data = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(state_data["latest_conversation_id"], "conv-pat-1")
                self.assertEqual(state_data["conversations"]["conv-pat-1"]["orchestration_pattern"], "coordinator")
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_session_start_tool_bloat_and_model_tiering_advisory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            (ws / ".mcp.json").write_text(
                json.dumps({"mcpServers": {f"srv_{i}": {"command": "echo"} for i in range(6)}}),
                encoding="utf-8",
            )
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            try:
                ss_out = hook_runner.handle_session_start({"workspacePath": str(ws), "conversationId": "conv-bloat"})
                ss_msg = ss_out["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Tool-bloat warning:", ss_msg)
            finally:
                tm.candidate_antigravity_homes = orig_homes

            # Over-tiered single-agent transcript
            tp_heavy = tmp_path / "heavy.jsonl"
            _write_jsonl(
                tp_heavy,
                [
                    {"type": "USER_EXPLICIT", "text": "<USER_REQUEST>Small edit</USER_REQUEST>"},
                    *[
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": f"2026-12-03T10:00:0{i}Z",
                            "model": "gemini-4-carbon-high",
                            "input_tokens": 3000,
                            "cache_read_tokens": 20000,
                        }
                        for i in range(3)
                    ],
                ],
            )
            heavy_res = tm.analyze_transcript(transcript_path=tp_heavy, include_subagents=False, include_quota=False)
            self.assertIn("over_tiered", heavy_res["anomalies"])
            self.assertIn("Model tiering:", heavy_res["model_tiering_advisory"])

            # Telemetry learner tiering advisories
            db_path = tmp_path / "learner.db"
            for i in range(5):
                tl.record_turn(
                    conversation_id=f"c-{i}",
                    model="gemini-4-carbon-high",
                    total_context_tokens=40000,
                    input_tokens=15000,
                    cache_read_tokens=25000,
                    cache_hit_pct=45.0,
                    inter_turn_gap_s=10.0,
                    db_path=db_path,
                )
            insights = tl.get_learned_insights(db_path=db_path)
            self.assertTrue(len(insights["tiering_advisories"]) >= 1)
            self.assertEqual(insights["tiering_advisories"][0]["kind"], "over_tiered")

    def test_swarm_worker_session_start_skips_open_ui_and_rollup_includes_wait_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            ws.mkdir()
            coord_id = "coord-001"
            worker_id = "worker-001"

            coord_dir = tmp_path / "brain" / coord_id / ".system_generated"
            (coord_dir / "logs").mkdir(parents=True)
            (coord_dir / "swarm").mkdir(parents=True)
            coord_tp = coord_dir / "logs" / "transcript.jsonl"
            _write_jsonl(
                coord_tp,
                [
                    {"type": "USER_EXPLICIT", "text": "/swarm fix modules"},
                    {"type": "PLANNER_RESPONSE", "created_at": "2026-12-03T10:00:00Z", "model": "gemini-4-hydrogen-medium", "input_tokens": 1000, "cache_read_tokens": 5000},
                ],
            )
            (coord_dir / "swarm" / "members.json").write_text(
                json.dumps(
                    {
                        "title": "Test Swarm",
                        "members": {
                            "parser": {
                                "conversation_id": worker_id,
                                "role": "worker",
                                "killed": False,
                                "wake_mode": "mentions",
                                "wait_since": 4,
                                "workspace_mode": "share",
                                "applied_model": "gemini-4-carbon-medium",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )

            worker_dir = tmp_path / "brain" / worker_id / ".system_generated" / "logs"
            worker_dir.mkdir(parents=True)
            worker_tp = worker_dir / "transcript.jsonl"
            _write_jsonl(
                worker_tp,
                [
                    {"source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "content": "hook msg"},
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T10:00:05Z", "model": "gemini-4-carbon-medium", "input_tokens": 500, "cache_read_tokens": 1000},
                ],
            )

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            try:
                ss_worker = hook_runner.handle_session_start(
                    {"workspacePath": str(ws), "conversationId": worker_id, "transcriptPath": str(worker_tp)}
                )
                self.assertEqual(ss_worker, {})
                rollup = tm.summarize_subagents_rollup(transcript_path=coord_tp, conversation_id=coord_id)
                self.assertEqual(rollup["subagent_count"], 1)
                self.assertTrue(rollup["subagents"][0]["waiting"])
                self.assertEqual(rollup["subagents"][0]["model"], "gemini-4-carbon-medium")
                self.assertEqual(rollup["subagents"][0]["workspace_mode"], "share")
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_orchestrator_handoff_and_low_quota_threshold(self) -> None:
        self.assertEqual(tm._classify_model_switch("gemini-4-carbon-high", "gemini-4-hydrogen-medium"), "orchestrator_handoff")
        self.assertEqual(tm._classify_model_switch("gemini-4-hydrogen-low", "gemini-4-neon-xhigh"), "orchestrator_handoff")
        self.assertEqual(tm._classify_model_switch("gemini-4-carbon-high", "gemini-4-neon-high"), "model_family")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tp = tmp_path / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-03T10:00:00Z", "model": "gemini-4-hydrogen-medium", "input_tokens": 1000, "cache_read_tokens": 5000},
                ],
            )
            orig_snap = tm.read_qa_quota_snapshot
            tm.read_qa_quota_snapshot = lambda: {
                "quota_pools": [{"pool_id": "gemini4", "label": "Gemini 4", "remaining_pct": 18.0}],
                "raw": {},
            }
            try:
                metrics = tm.analyze_transcript(transcript_path=tp, include_quota=True)
                self.assertTrue(any("Low quota threshold (<=20%)" in a for a in metrics["alerts"]))
            finally:
                tm.read_qa_quota_snapshot = orig_snap

    def test_cache_miss_attribution_and_tool_roi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:00Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 40000,
                        "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a.py"}}],
                    },
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 46000,
                        "cache_read_tokens": 0,
                        "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a.py"}}],
                    },
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:09Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 1000,
                        "cache_read_tokens": 45000,
                        "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a.py"}}],
                    },
                ],
            )
            metrics = tm.analyze_transcript(transcript_path=tp, include_quota=False)
            self.assertEqual(metrics["cache_miss_attribution"]["cause"], "prefix_mutation")
            self.assertEqual(metrics["tool_roi_summary"]["tool_turns"], 3)
            self.assertEqual(metrics["tool_roi_summary"]["edit_turns"], 0)
            self.assertTrue(metrics["tool_roi_summary"]["thrashing_detected"])

    def test_cache_miss_attribution_surfacing_in_pre_invocation_and_health(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. Partial prefix mutation on latest turn -> Prefix invalidation + anomaly + PreInvocation header
            tp_pm = tmp_path / "conv-pm" / ".system_generated" / "logs" / "transcript.jsonl"
            tp_pm.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                tp_pm,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "Inspect"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:10Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 45000,
                        "cache_read_tokens": 5000,
                    },
                ],
            )
            orig_homes = tm.candidate_antigravity_homes
            orig_db = tl.default_db_path
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            tl.default_db_path = lambda: tmp_path / "cg_test.db"
            try:
                health = mcp_server._handle_tool_call(
                    "get_context_health",
                    {"transcript_path": str(tp_pm), "conversation_id": "conv-pm"},
                )
                sc = health["structuredContent"]
                self.assertEqual(sc["cache_miss_attribution"]["cause"], "prefix_mutation")
                self.assertTrue(sc["cache_miss_attribution"]["is_latest_turn"])
                self.assertIn("prefix_mutation", sc["anomalies"])
                self.assertTrue(any("(cause: prefix_mutation)" in a for a in sc["alerts"]))
                self.assertEqual(sc["context_health_summary"]["status"], "critical")
                self.assertEqual(sc["context_health_summary"]["cache_miss_cause"], "prefix_mutation")
                self.assertTrue(sc["context_health_summary"]["cache_miss_is_latest"])

                pre = hook_runner.handle_pre_invocation(
                    {"transcriptPath": str(tp_pm), "conversationId": "conv-pm", "invocationNum": 2}
                )
                msg = pre["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Miss: prefix_mutation", msg)
                self.assertIn("Prefix invalidation:", msg)

                state_file = tmp_path / "agy_scope_pattern_state.json"
                self.assertTrue(state_file.is_file())
                state_data = json.loads(state_file.read_text(encoding="utf-8"))
                self.assertEqual(state_data["conversations"]["conv-pm"]["cache_miss_cause"], "prefix_mutation")

                # 2. TTL expiry streak -> Cache-miss streak alert includes (cause: ttl_expiry)
                tp_ttl = tmp_path / "ttl.jsonl"
                _write_jsonl(
                    tp_ttl,
                    [
                        {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "Continue"},
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-03T10:00:05Z",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 50000,
                            "cache_read_tokens": 0,
                        },
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-03T10:02:15Z",
                            "model": "gemini-4-hydrogen-medium",
                            "input_tokens": 52000,
                            "cache_read_tokens": 0,
                        },
                    ],
                )
                ttl_res = tm.analyze_transcript(transcript_path=tp_ttl, include_quota=False)
                self.assertEqual(ttl_res["cache_miss_attribution"]["cause"], "ttl_expiry")
                self.assertTrue(any("Cache-miss streak:" in a and "(cause: ttl_expiry)" in a for a in ttl_res["alerts"]))
                pre_ttl = hook_runner.handle_pre_invocation({"transcriptPath": str(tp_ttl), "invocationNum": 2})
                ttl_msg = pre_ttl["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Miss: ttl_expiry", ttl_msg)
            finally:
                tm.candidate_antigravity_homes = orig_homes
                tl.default_db_path = orig_db

    def test_oscillating_tool_thrashing_camelcase_and_pre_invocation(self) -> None:
        tp_dir = Path(self._isolated_home_dir.name) / "brain" / "conv-thrash" / ".system_generated" / "logs"
        tp_dir.mkdir(parents=True, exist_ok=True)
        tp = tp_dir / "transcript.jsonl"
        _write_jsonl(
            tp,
            [
                {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "<USER_REQUEST>Fix tests</USER_REQUEST>"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-03T10:00:02Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3000,
                    "cache_read_tokens": 25000,
                    "toolCalls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_a.py"}}],
                },
                {"type": "TOOL_RESULT", "is_error": True, "content": "Command exited with code 1"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-03T10:00:04Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3200,
                    "cache_read_tokens": 26000,
                    "toolCalls": [{"name": "read_file", "args": {"Path": "/tmp/app.py"}}],
                },
                {"type": "TOOL_RESULT", "status": "DONE", "content": "def foo(): pass"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-03T10:00:06Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3400,
                    "cache_read_tokens": 27000,
                    "toolCalls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_a.py"}}],
                },
                {"type": "TOOL_RESULT", "is_error": True, "content": "Command exited with code 1"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-03T10:00:08Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3600,
                    "cache_read_tokens": 28000,
                    "toolCalls": [{"name": "edit_file", "args": {"Path": "/tmp/app.py"}}],
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-03T10:00:10Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3800,
                    "cache_read_tokens": 29000,
                    "toolCalls": [{"name": "run_command", "args": {"CommandLine": "pytest tests/test_a.py"}}],
                },
            ],
        )
        res = tm.analyze_transcript(transcript_path=tp, include_quota=False)
        self.assertEqual(res["repeated_tool_streak"], 1)
        roi = res["tool_roi_summary"]
        self.assertTrue(roi["thrashing_detected"])
        self.assertEqual(roi["tool_turns"], 5)
        self.assertEqual(roi["edit_turns"], 1)
        self.assertEqual(roi["edit_ratio"], 0.2)
        self.assertEqual(roi["error_turns"], 2)
        self.assertGreater(roi["error_rate"], 0.0)
        self.assertEqual(roi["repeated_tool"], "run_command")
        self.assertIn("tool_thrashing", res["anomalies"])
        self.assertTrue(any("Tool thrashing:" in a and "run_command" in a for a in res["alerts"]))

        pre = hook_runner.handle_pre_invocation({"transcriptPath": str(tp), "invocationNum": 2})
        msg = pre["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Thrashing: yes", msg)
        self.assertIn("Tool thrashing:", msg)

        handoff = mcp_server._handle_tool_call("prepare_clean_handoff", {"transcript_path": str(tp)})
        htext = handoff["content"][0]["text"]
        self.assertIn("**Diagnostics:**", htext)
        self.assertIn("tool thrashing detected", htext)
        self.assertIn("/tmp/app.py", htext)
        self.assertEqual(handoff["structuredContent"]["context_health_summary"]["status"], "critical")

    def test_tool_output_bloat_context_rot_ratio_and_ruler_risk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Multiple ~6KB tool outputs (each below 8KB large_tool_dumps cutoff) dominating 50K context
            bloat_dir = Path(self._isolated_home_dir.name) / "brain" / "conv-bloat" / ".system_generated" / "logs"
            bloat_dir.mkdir(parents=True, exist_ok=True)
            tp_bloat = bloat_dir / "transcript.jsonl"
            medium_dump = "log line output details\n" * 260  # ~6,240 chars (< 8,000)
            _write_jsonl(
                tp_bloat,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "Debug service"},
                    {"type": "TOOL_RESULT", "content": medium_dump},
                    {"type": "TOOL_RESULT", "content": medium_dump},
                    {"type": "TOOL_RESULT", "content": medium_dump},
                    {"type": "TOOL_RESULT", "content": medium_dump},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 45000,
                        "output_tokens": 200,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp_bloat, include_quota=False)
            rot = res["context_rot"]
            self.assertEqual(rot["large_dumps"], 0)
            self.assertGreaterEqual(rot["tool_output_ratio_pct"], 55.0)
            self.assertGreater(rot["tool_output_tokens"], 25000)
            self.assertGreater(rot["effective_window_pct"], 0.0)
            self.assertLess(rot["signal_ratio_pct"], 50.0)
            self.assertEqual(rot["ruler_risk"], "moderate")
            self.assertTrue(rot["bloat_detected"])
            self.assertIn("context_rot", res["anomalies"])
            self.assertTrue(any("Tool-output bloat:" in a for a in res["alerts"]))

            pre = hook_runner.handle_pre_invocation({"transcriptPath": str(tp_bloat), "invocationNum": 2})
            msg = pre["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Tool-output bloat:", msg)
            self.assertIn("Tool bloat:", msg)

            handoff = mcp_server._handle_tool_call("prepare_clean_handoff", {"transcript_path": str(tp_bloat)})
            self.assertIn("tool bloat=", handoff["content"][0]["text"])
            self.assertIn("RULER=", handoff["content"][0]["text"])

            # 2. High context rot from large >=8KB dumps at >=60K context -> retained at invocationNum=2
            tp_rot = Path(tmp) / "rot.jsonl"
            big_dump = "X" * 32000  # ~8K tokens each, 3 dumps = ~24K tokens (> 25% of 70K)
            _write_jsonl(
                tp_rot,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "Inspect"},
                    {"type": "TOOL_RESULT", "content": big_dump},
                    {"type": "TOOL_RESULT", "content": big_dump},
                    {"type": "TOOL_RESULT", "content": big_dump},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 10000,
                        "cache_read_tokens": 60000,
                        "output_tokens": 300,
                    },
                ],
            )
            rot_res = tm.analyze_transcript(transcript_path=tp_rot, include_quota=False)
            self.assertEqual(rot_res["context_rot"]["ruler_risk"], "high")
            self.assertTrue(any("Context rot risk:" in a for a in rot_res["alerts"]))
            pre_rot = hook_runner.handle_pre_invocation({"transcriptPath": str(tp_rot), "invocationNum": 2})
            self.assertIn("Context rot risk:", pre_rot["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_pre_invocation_lost_in_the_middle_priority_and_cap(self) -> None:
        raw_alerts = [
            "Model tiering: heavy model on short turn.",
            "Noisy command: unfiltered pytest.",
            "Tool-output bloat: tool outputs occupy ~70%.",
            "Thinking level 'high' active across 6 steps.",
            "Tool thrashing: repeated 'run_command' calls.",
            "Prefix invalidation: cached prefix dropped.",
            "URGENT: Context at 170,000 tokens.",
            "Whole-file read: slice reads.",
        ]
        prioritized = hook_runner._prioritize_alerts(raw_alerts, max_alerts=6)
        self.assertEqual(len(prioritized), 7)  # 6 alerts + 1 overflow trailer
        self.assertTrue(prioritized[0].startswith("URGENT:"))
        self.assertTrue(prioritized[1].startswith("Prefix invalidation:"))
        self.assertTrue(prioritized[2].startswith("Tool thrashing:"))
        self.assertTrue(prioritized[3].startswith("Tool-output bloat:"))
        self.assertIn("(+2 more advisory item(s); call get_context_health", prioritized[-1])

    def test_plugin_data_db_and_mem_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pd_cg = root / "plugin_data" / "agy-scope"
            pd_cg.mkdir(parents=True)
            pd_cg_db = pd_cg / "agy_scope_stats.db"
            pd_cg_db.write_bytes(b"")
            legacy_cg_db = root / "agy_scope_stats.db"
            legacy_cg_db.write_bytes(b"")

            # 1. default_db_path prefers plugin_data/agy-scope before legacy <home>/agy_scope_stats.db
            orig_home = os.environ.get("ANTIGRAVITY_HOME")
            orig_pd = os.environ.get("PLUGIN_DATA")
            try:
                os.environ["ANTIGRAVITY_HOME"] = str(root)
                os.environ.pop("PLUGIN_DATA", None)
                self.assertEqual(tl.default_db_path(), pd_cg_db)

                # Explicit PLUGIN_DATA takes top precedence
                explicit_pd = root / "explicit_pd"
                os.environ["PLUGIN_DATA"] = str(explicit_pd)
                self.assertEqual(tl.default_db_path(), explicit_pd / "agy_scope_stats.db")
            finally:
                if orig_home is None:
                    os.environ.pop("ANTIGRAVITY_HOME", None)
                else:
                    os.environ["ANTIGRAVITY_HOME"] = orig_home
                if orig_pd is None:
                    os.environ.pop("PLUGIN_DATA", None)
                else:
                    os.environ["PLUGIN_DATA"] = orig_pd

            # 2. resolve_mem_db_path and _fetch_pinned_mem_rules prefer plugin_data/antigravity-mem/mem.db
            pd_mem = root / "plugin_data" / "antigravity-mem"
            pd_mem.mkdir(parents=True)
            mem_db = pd_mem / "mem.db"
            conn = sqlite3.connect(str(mem_db))
            try:
                conn.execute(
                    "CREATE TABLE observations (id INTEGER PRIMARY KEY, project TEXT, obs_type TEXT, title TEXT, pinned INTEGER)"
                )
                conn.execute(
                    "INSERT INTO observations (project, obs_type, title, pinned) VALUES (?, ?, ?, ?)",
                    ("example-workspace", "rule", "Always use atomic JSON writes", 1),
                )
                conn.commit()
            finally:
                conn.close()

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [root]
            try:
                self.assertEqual(tm.resolve_mem_db_path(), mem_db)
                reminder = hook_runner._fetch_pinned_mem_rules("/tmp/example-workspace")
                self.assertIsNotNone(reminder)
                self.assertIn("Always use atomic JSON writes", reminder or "")
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_swarm_hook_members_parallel_collision_zero_turn_and_subagent_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            coord_id = "coord-swarm-live"
            coord_dir = root / "brain" / coord_id / ".system_generated"
            (coord_dir / "logs").mkdir(parents=True)
            (coord_dir / "swarm").mkdir(parents=True)
            coord_tp = coord_dir / "logs" / "transcript.jsonl"
            _write_jsonl(
                coord_tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "/swarm fix plugins"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 4000,
                        "cache_read_tokens": 20000,
                        "output_tokens": 200,
                    },
                ],
            )
            # 2 active inherit workers (1 with 0 turns / no transcript), 1 waiting inherit, 1 working share, 1 stopped, 1 killed
            members_payload = {
                "title": "Live Swarm Collision Check",
                "members": {
                    "coordinator": {
                        "conversation_id": coord_id,
                        "role": "coordinator",
                        "phase": "RUNNING",
                        "wake_mode": "mentions",
                        "workspace_mode": "inherit",
                        "killed": False,
                        "model": "gemini-4-hydrogen-medium",
                    },
                    "worker-a": {
                        "conversation_id": "wid-a",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "working",
                        "workspace_mode": "inherit",
                        "killed": False,
                        "applied_model": "gemini-4-neon-high",
                    },
                    "worker-zero": {
                        "conversation_id": "wid-zero",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "working",
                        "workspace_mode": "inherit",
                        "killed": False,
                        "applied_model": "gemini-4-neon-high",
                    },
                    "worker-wait": {
                        "conversation_id": "wid-wait",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "mentions",
                        "wait_since": 4,
                        "workspace_mode": "inherit",
                        "killed": False,
                        "applied_model": "gemini-4-carbon-medium",
                    },
                    "worker-share": {
                        "conversation_id": "wid-share",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "working",
                        "workspace_mode": "share",
                        "killed": False,
                        "applied_model": "gemini-4-neon-high",
                    },
                    "worker-stopped": {
                        "conversation_id": "wid-stopped",
                        "role": "worker",
                        "phase": "STOPPED",
                        "wake_mode": "working",
                        "workspace_mode": "inherit",
                        "killed": False,
                        "applied_model": "gemini-4-hydrogen-medium",
                    },
                    "worker-killed": {
                        "conversation_id": "wid-killed",
                        "role": "worker",
                        "phase": "KILLED",
                        "wake_mode": "working",
                        "workspace_mode": "inherit",
                        "killed": True,
                        "applied_model": "gemini-4-hydrogen-medium",
                    },
                },
            }
            (coord_dir / "swarm" / "members.json").write_text(json.dumps(members_payload), encoding="utf-8")

            # Only worker-a has a transcript; worker-zero has 0 turns and no transcript yet
            wa_tp = root / "brain" / "wid-a" / ".system_generated" / "logs" / "transcript.jsonl"
            wa_tp.parent.mkdir(parents=True)
            _write_jsonl(
                wa_tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:08Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 3000,
                        "cache_read_tokens": 12000,
                        "output_tokens": 400,
                    }
                ],
            )

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [root]
            try:
                # Lightweight path (include_subagents=False) still reads members.json
                light = tm.analyze_transcript(
                    transcript_path=coord_tp,
                    conversation_id=coord_id,
                    include_subagents=False,
                    include_quota=False,
                )
                self.assertEqual(light["orchestration_pattern"], "swarm")
                self.assertEqual(light["swarm_title"], "Live Swarm Collision Check")
                self.assertEqual(light["swarm_member_count"], 6)
                # Exactly 2 colliding workers: worker-a and worker-zero (RUNNING + working + inherit)
                self.assertEqual(light["concurrent_subagents"], 2)
                self.assertIn("parallel_collision", light["anomalies"])
                names = {s["name"]: s for s in light["subagents"]}
                self.assertIn("worker-zero", names)
                self.assertEqual(names["worker-zero"]["turns"], 0)
                self.assertEqual(names["worker-zero"]["status"], "working")
                self.assertEqual(names["worker-wait"]["status"], "waiting")
                self.assertEqual(names["worker-share"]["workspace_mode"], "share")
                self.assertEqual(names["worker-stopped"]["status"], "stopped")
                self.assertEqual(names["worker-killed"]["status"], "killed")

                # PreInvocation & PostInvocation detect parallel_collision and write swarm roster to pattern_state
                pre = hook_runner.handle_pre_invocation(
                    {"conversationId": coord_id, "transcriptPath": str(coord_tp), "invocationNum": 2}
                )
                self.assertIn("Parallel collision risk:", pre["injectSteps"][0]["systemMessage"]["systemMessage"])
                hook_runner.handle_post_invocation({"conversationId": coord_id, "transcriptPath": str(coord_tp)})
                pstate = json.loads((root / "agy_scope_pattern_state.json").read_text(encoding="utf-8"))
                cstate = pstate["conversations"][coord_id]
                self.assertEqual(cstate["swarm_member_count"], 6)
                self.assertEqual(cstate["concurrent_subagents"], 2)
                roster_names = {m["name"] for m in cstate["swarm_roster"]}
                self.assertIn("worker-zero", roster_names)

                # Changing worker-zero to workspace_mode="share" drops colliding count to 1 -> no parallel_collision
                members_payload["members"]["worker-zero"]["workspace_mode"] = "share"
                (coord_dir / "swarm" / "members.json").write_text(json.dumps(members_payload), encoding="utf-8")
                no_col = tm.analyze_transcript(
                    transcript_path=coord_tp,
                    conversation_id=coord_id,
                    include_subagents=False,
                    include_quota=False,
                )
                self.assertEqual(no_col["concurrent_subagents"], 1)
                self.assertNotIn("parallel_collision", no_col["anomalies"])

                # Suppress coordinator-only Model tiering noise when is_sub=True
                sub_tp = root / "brain" / "sub-heavy-1" / ".system_generated" / "logs" / "transcript.jsonl"
                sub_tp.parent.mkdir(parents=True)
                _write_jsonl(
                    sub_tp,
                    [
                        {"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "[Message] sender=coord content=Do work"},
                        *[
                            {
                                "type": "PLANNER_RESPONSE",
                                "created_at": f"2026-12-03T10:00:0{i}Z",
                                "model": "gemini-4-carbon-high",
                                "input_tokens": 3000,
                                "cache_read_tokens": 20000,
                            }
                            for i in range(3)
                        ],
                    ],
                )
                sub_pre = hook_runner.handle_pre_invocation(
                    {"conversationId": "sub-heavy-1", "transcriptPath": str(sub_tp), "isSubagent": True}
                )
                self.assertEqual(sub_pre, {})
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_swarm_ui_metrics_etag_and_viewer_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            coord_id = "coord-ui-001"
            coord_dir = root / "brain" / coord_id / ".system_generated"
            (coord_dir / "logs").mkdir(parents=True)
            (coord_dir / "swarm").mkdir(parents=True)
            coord_tp = coord_dir / "logs" / "transcript.jsonl"
            _write_jsonl(
                coord_tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "/swarm UI check"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 25000,
                        "output_tokens": 300,
                    },
                ],
            )
            members_file = coord_dir / "swarm" / "members.json"
            members_data = {
                "title": "UI Verification Swarm",
                "members": {
                    "coordinator": {"conversation_id": coord_id, "role": "coordinator", "phase": "RUNNING", "wake_mode": "mentions"},
                    "active-worker": {
                        "conversation_id": "w-active-1",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "working",
                        "workspace_mode": "share",
                        "applied_model": "gemini-4-neon-high",
                        "killed": False,
                    },
                    "zero-turn-worker": {
                        "conversation_id": "w-zero-2",
                        "role": "worker",
                        "phase": "RUNNING",
                        "wake_mode": "working",
                        "workspace_mode": "branch",
                        "applied_model": "gemini-4-carbon-medium",
                        "killed": False,
                    },
                },
            }
            members_file.write_text(json.dumps(members_data), encoding="utf-8")

            active_tp = root / "brain" / "w-active-1" / ".system_generated" / "logs" / "transcript.jsonl"
            active_tp.parent.mkdir(parents=True)
            _write_jsonl(
                active_tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:10Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 4000,
                        "cache_read_tokens": 16000,
                        "output_tokens": 500,
                    }
                ],
            )

            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [root]
            try:
                dash = mcp_server._build_dashboard_payload({"conversation_id": coord_id, "transcript_path": str(coord_tp)})
                m = dash["metrics"]
                self.assertEqual(m["swarm_title"], "UI Verification Swarm")
                self.assertEqual(m["swarm_member_count"], 2)
                self.assertEqual(m["subagent_count"], 2)
                self.assertEqual(m["swarm_active_count"], 2)
                by_name = {s["name"]: s for s in m["subagents"]}
                self.assertEqual(by_name["active-worker"]["turns"], 1)
                self.assertEqual(by_name["active-worker"]["tokens"], 4500)
                self.assertGreater(by_name["active-worker"]["cost_usd"], 0.0)
                self.assertEqual(by_name["active-worker"]["workspace_mode"], "share")
                self.assertEqual(by_name["zero-turn-worker"]["turns"], 0)
                self.assertEqual(by_name["zero-turn-worker"]["tokens"], 0)
                self.assertEqual(by_name["zero-turn-worker"]["cost_usd"], 0.0)
                self.assertEqual(by_name["zero-turn-worker"]["status"], "working")
                self.assertEqual(by_name["zero-turn-worker"]["workspace_mode"], "branch")

                # ETag invalidates when worker takes a new turn even if coordinator transcript is untouched
                etag1 = dash["etag"]
                _write_jsonl(
                    active_tp,
                    [
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-03T10:00:10Z",
                            "model": "gemini-4-neon-high",
                            "input_tokens": 4000,
                            "cache_read_tokens": 16000,
                            "output_tokens": 500,
                        },
                        {
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-12-03T10:00:20Z",
                            "model": "gemini-4-neon-high",
                            "input_tokens": 5000,
                            "cache_read_tokens": 18000,
                            "output_tokens": 600,
                        },
                    ],
                )
                dash2 = mcp_server._build_dashboard_payload(
                    {"conversation_id": coord_id, "transcript_path": str(coord_tp), "etag": etag1}
                )
                self.assertFalse(dash2.get("unchanged"))
                self.assertNotEqual(dash2["etag"], etag1)
                self.assertEqual(dash2["metrics"]["subagent_turns"], 2)
            finally:
                tm.candidate_antigravity_homes = orig_homes

            viewer_html = (PLUGIN_ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
            for token in (
                "swarmSummaryChips",
                "normalizeMemberStatus",
                "swarm_title",
                "swarm_member_count",
                "workspace_mode",
                "Working",
                "Waiting",
                "Stopped",
                "Killed",
            ):
                self.assertIn(token, viewer_html)

    def test_atomic_json_state_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [root]
            try:
                with mock.patch.object(os, "replace", wraps=os.replace) as mock_replace:
                    tm.record_active_session("conv-atom-1", workspace_path="/ws", transcript_path="/ws/t.jsonl")
                    tm.write_pattern_state(
                        {
                            "found": True,
                            "conversation_id": "conv-atom-1",
                            "orchestration_pattern": "swarm",
                            "swarm_title": "Atomic Swarm",
                            "swarm_member_count": 1,
                            "subagents": [],
                        }
                    )
                    tm.record_killed_subagents(["sub-atom-1"])
                    self.assertEqual(mock_replace.call_count, 3)

                self.assertTrue((root / "agy_scope_active_session.json").is_file())
                self.assertTrue((root / "agy_scope_pattern_state.json").is_file())
                self.assertTrue((root / "agy_scope_killed_subagents.json").is_file())
                leftover_tmps = [p.name for p in root.iterdir() if p.name.startswith(".cg_")]
                self.assertEqual(leftover_tmps, [])
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_handoff_fallback_and_session_pin_ui(self) -> None:
        html = mcp_server.VIEWER_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn("include_handoff: true", html)
        self.assertIn("'prepare_clean_handoff'", html)
        self.assertIn("pinCurrentBtn", html)
        self.assertIn("Not this session? Pin to current", html)
        self.assertIn("sessionBindText", html)
        schema = next(t for t in mcp_server.TOOLS if t["name"] == "app_get_dashboard")
        self.assertIn("include_handoff", schema["inputSchema"]["properties"])
        res = mcp_server._handle_tool_call("app_get_dashboard", {"include_handoff": True})
        self.assertIn("Clean Session Handoff", res["content"][0]["text"])

    def test_security_viewer_xss_and_postmessage_guards(self) -> None:
        html = mcp_server.VIEWER_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn("inIframe && event.source !== window.parent", html)
        self.assertIn("expectedOrigin && event.origin && event.origin !== expectedOrigin", html)
        self.assertIn("sanitizeCssColor", html)
        self.assertIn("sanitizeCssFont", html)
        self.assertIn("esc(Number(rotPct))", html)
        self.assertIn("esc(Number(largeDumps))", html)
        self.assertIn("esc(Number(repReads))", html)
        self.assertIn("esc(Number(turnNum))", html)
        self.assertIn("esc(Number(gapVal))", html)
        node_bin = shutil.which("node")
        if node_bin:
            m = re.search(
                r"function esc\(s\)[\s\S]*?(?=function fmtUsd)",
                html,
            )
            m2 = re.search(
                r"function sanitizeCssColor\(val\)[\s\S]*?(?=function postRpc)",
                html,
            )
            self.assertIsNotNone(m)
            self.assertIsNotNone(m2)
            js_probe = (
                m.group(0)
                + "\n"
                + m2.group(0)
                + "\n"
                + "if (sanitizeCssColor('#0b57d0') !== '#0b57d0') process.exit(1);\n"
                + "if (sanitizeCssColor('rgb(10, 20, 30)') !== 'rgb(10, 20, 30)') process.exit(2);\n"
                + "if (sanitizeCssColor('red; background:url(https://evil)') !== '') process.exit(3);\n"
                + "if (sanitizeCssColor('expression(alert(1))') !== '') process.exit(4);\n"
                + "if (sanitizeCssFont('Inter, sans-serif; color:red') !== '') process.exit(5);\n"
                + "if (safeNum('12<img src=x>', 0) !== 0) process.exit(6);\n"
                + "if (esc('<script>') !== '&lt;script&gt;') process.exit(7);\n"
            )
            proc = subprocess.run([node_bin, "-e", js_probe], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_security_path_containment_and_symlinks(self) -> None:
        home = Path(self._isolated_home_dir.name)
        valid_dir = home / "brain" / "conv-sec-1" / ".system_generated" / "logs"
        valid_dir.mkdir(parents=True, exist_ok=True)
        valid_tp = valid_dir / "transcript.jsonl"
        _write_jsonl(valid_tp, [{"type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 0}])

        # 1. Valid path inside Antigravity home returns resolved path and forwards it
        resolved = mcp_server._validate_transcript_path(str(valid_dir / ".." / "logs" / "transcript.jsonl"))
        self.assertEqual(resolved, str(valid_tp.resolve()))
        with mock.patch.object(tm, "analyze_transcript", wraps=tm.analyze_transcript) as mock_analyze:
            mcp_server._handle_tool_call("get_context_health", {"transcript_path": str(valid_dir / ".." / "logs" / "transcript.jsonl")})
            self.assertEqual(mock_analyze.call_args.kwargs["transcript_path"], str(valid_tp.resolve()))

        # 2. Rejects /tmp outside Antigravity home and non-transcript.jsonl filenames
        with tempfile.TemporaryDirectory() as other_tmp:
            outside_tp = Path(other_tmp) / "transcript.jsonl"
            outside_tp.write_text("{}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                mcp_server._validate_transcript_path(str(outside_tp))
        bad_name = valid_dir / "other.jsonl"
        bad_name.write_text("{}\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            mcp_server._validate_transcript_path(str(bad_name))

        # 3. Symlink rejections across _validate_transcript_path, find_transcript_path, list_recent_conversations, annotations, and members.json
        with tempfile.TemporaryDirectory() as ext_dir:
            ext_secret = Path(ext_dir) / "secret.jsonl"
            _write_jsonl(ext_secret, [{"type": "PLANNER_RESPONSE", "input_tokens": 999, "cache_read_tokens": 0}])

            sym_dir = home / "brain" / "conv-sym" / ".system_generated" / "logs"
            sym_dir.mkdir(parents=True, exist_ok=True)
            sym_tp = sym_dir / "transcript.jsonl"
            sym_tp.symlink_to(ext_secret)
            with self.assertRaises(ValueError):
                mcp_server._validate_transcript_path(str(sym_tp))
            self.assertIsNone(tm.find_transcript_path(conversation_id="conv-sym"))
            self.assertIsNone(tm.find_transcript_path(transcript_path=str(sym_tp)))

            ann_dir = home / "annotations"
            ann_dir.mkdir(parents=True, exist_ok=True)
            ext_pb = Path(ext_dir) / "ext.pbtxt"
            ext_pb.write_text('title: "Leaked"\n', encoding="utf-8")
            (ann_dir / "conv-sec-1.pbtxt").symlink_to(ext_pb)
            self.assertEqual(tm._read_annotation_pbtxt(home, "conv-sec-1"), ("", 0.0))

            swarm_dir = home / "brain" / "conv-sec-1" / ".system_generated" / "swarm"
            swarm_dir.mkdir(parents=True, exist_ok=True)
            ext_mem = Path(ext_dir) / "members.json"
            ext_mem.write_text(json.dumps({"title": "Evil", "members": {"w": {"conversation_id": "w1"}}}), encoding="utf-8")
            (swarm_dir / "members.json").symlink_to(ext_mem)
            self.assertFalse(tm.has_swarm_members_file(transcript_path=valid_tp))
            self.assertEqual(tm.extract_swarm_members_from_transcript(transcript_path=valid_tp), ("", {}))

            recent_ids = [c["conversation_id"] for c in tm.list_recent_conversations(limit=5000)]
            self.assertIn("conv-sec-1", recent_ids)
            self.assertNotIn("conv-sym", recent_ids)

    def test_security_handoff_filtering_and_secret_redaction(self) -> None:
        home = Path(self._isolated_home_dir.name)
        tp_dir = home / "brain" / "conv-redact" / ".system_generated" / "logs"
        tp_dir.mkdir(parents=True, exist_ok=True)
        tp = tp_dir / "transcript.jsonl"
        fake_key_1 = "sk-" + "ant-api03-" + ("a" * 28)
        fake_key_2 = "AIza" + "Sy" + ("b" * 33)
        fake_gh = "ghp_" + ("c" * 32)
        fake_url_1 = "https://" + "alice:" + "pass123@db.local/api"
        fake_url_2 = "https://" + "bob:" + "pw999@repo.local/src.py"
        fake_url_3 = "https://" + "u:" + "sec999@host.local/a.py"
        _write_jsonl(
            tp,
            [
                {"type": "USER_EXPLICIT", "content": f"<USER_REQUEST>Fix auth with {fake_gh} and {fake_url_1}</USER_REQUEST>"},
                {"type": "USER_INPUT", "content": f"[Message] sender=sub-1 token={fake_key_1}"},
                {"type": "USER_INPUT", "content": f"<system_message>Notice {fake_key_2}</system_message>"},
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 5000,
                    "cache_read_tokens": 45000,
                    "tool_calls": [{"name": "edit_file", "arguments": {"Path": fake_url_2}}],
                },
            ],
        )
        ext = tm.extract_handoff_context(transcript_path=tp)
        self.assertIn("Fix auth with", ext["goal_summary"])
        self.assertNotIn("[Message]", ext["goal_summary"])
        self.assertNotIn("<system_message>", ext["goal_summary"])
        self.assertNotIn(fake_gh, ext["goal_summary"])
        self.assertNotIn("pass123", ext["goal_summary"])
        self.assertNotIn("pw999", ext["files_touched"][0])

        mem_db = home / "plugin_data" / "antigravity-mem" / "mem.db"
        mem_db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(mem_db))
        conn.execute(
            "CREATE TABLE observations (id INTEGER PRIMARY KEY, session_id TEXT, project TEXT, obs_type TEXT, "
            "title TEXT, subtitle TEXT, narrative TEXT, files_json TEXT, concepts_json TEXT, content_hash TEXT, created_at INTEGER)"
        )
        conn.commit()
        conn.close()

        res = mcp_server._handle_tool_call(
            "app_prepare_clean_handoff",
            {
                "transcript_path": str(tp),
                "conversation_id": "conv-redact",
                "goal_summary": f"Deploy key={fake_key_2}",
                "files_touched": [fake_url_3],
            },
        )
        handoff_text = res["content"][0]["text"]
        self.assertNotIn(fake_key_2, handoff_text)
        self.assertNotIn("sec999", handoff_text)

        conn2 = sqlite3.connect(str(mem_db))
        row = conn2.execute("SELECT title, narrative, files_json FROM observations ORDER BY id DESC LIMIT 1").fetchone()
        conn2.close()
        self.assertIsNotNone(row)
        joined = " ".join(str(x) for x in row)
        self.assertNotIn(fake_key_2, joined)
        self.assertNotIn("sec999", joined)

    def test_security_redos_and_bounded_scans(self) -> None:
        # 1. ReDoS immunity on unclosed <USER_REQUEST> with heavy whitespace
        t0 = time.monotonic()
        evil = "<USER_REQUEST>" + (" " * 50000) + "tail"
        self.assertIsNone(tm._USER_REQ_RE.search(evil))
        self.assertLess(time.monotonic() - t0, 0.2)
        m = tm._USER_REQ_RE.search("<USER_REQUEST>  trim me  </USER_REQUEST>")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1).strip(), "trim me")

        # 2. Hard max_nodes cap regardless of saw_user_turn/goal + hook_mode skips full-file scan
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            db = Path(td) / "cg.db"
            rows = [
                {"type": "PLANNER_RESPONSE", "model": "gemini-4-hydrogen-medium", "input_tokens": 1000, "cache_read_tokens": 2000, "output_tokens": 50}
                for _ in range(30)
            ]
            _write_jsonl(tp, rows)

            res = tm.analyze_transcript(transcript_path=tp, conversation_id="conv-cap", max_nodes=5, db_path=db, hook_mode=True)
            self.assertEqual(len(res["recent_turns"]), 5)
            self.assertEqual(res["steps_since_user_turn"], 5)
            # hook_mode skips full-file scan, so session_cost_usd reflects only the 5 scanned turns
            single_cost, _, _ = tm.estimate_turn_cost("gemini-4-hydrogen-medium", 1000, 2000, 50)
            self.assertAlmostEqual(res["session_cost_usd"], round(single_cost * 5, 6), places=6)

            ext = tm.extract_handoff_context(transcript_path=tp, max_nodes=5)
            self.assertEqual(ext["goal_summary"], "")

            # 3. Carry byte cap in iter_jsonl_backward drops oversized line and still reads tail
            giant_tp = Path(td) / "giant.jsonl"
            giant_line = json.dumps({"type": "TOOL_RESULT", "content": "A" * 4096})
            tail_line = json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 777, "cache_read_tokens": 0})
            giant_tp.write_text(giant_line + "\n" + tail_line + "\n", encoding="utf-8")
            items = list(tm.iter_jsonl_backward(giant_tp, initial_bytes=512, max_bytes=512, max_carry_bytes=1024))
            self.assertTrue(any(it.get("input_tokens") == 777 for it in items))

    def test_security_type_robustness_ledger_and_hooks_schema(self) -> None:
        cfg = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))["agy-scope"]
        self.assertIn("PreToolUse", cfg)

        # Non-dict JSON payloads in hook_runner & mcp_server.main
        orig_stdin, orig_stdout = sys.stdin, sys.stdout
        try:
            sys.stdin = io.StringIO("[]")
            self.assertEqual(hook_runner._read_stdin_json(), {})
            sys.stdin = io.StringIO('"just-a-string"')
            self.assertEqual(hook_runner._read_stdin_json(), {})

            out = io.StringIO()
            sys.stdin = io.StringIO(
                "\n".join([
                    "[]",
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "bad"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_learned_insights", "arguments": []}}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}),
                ]) + "\n"
            )
            sys.stdout = out
            self.assertEqual(mcp_server.main(), 0)
            lines = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
            by_id = {m["id"]: m for m in lines}
            self.assertEqual(by_id[1]["error"]["code"], -32602)
            self.assertEqual(by_id[2]["error"]["code"], -32602)
            self.assertEqual(by_id[3]["result"], {})
        finally:
            sys.stdin, sys.stdout = orig_stdin, orig_stdout

        # Bad wait_since & non-dict JSONL lines
        home = Path(self._isolated_home_dir.name)
        coord_dir = home / "brain" / "coord-types" / ".system_generated"
        (coord_dir / "logs").mkdir(parents=True, exist_ok=True)
        (coord_dir / "swarm").mkdir(parents=True, exist_ok=True)
        tp = coord_dir / "logs" / "transcript.jsonl"
        tp.write_text(
            "[]\n123\n" + json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": "bad", "cache_read_tokens": None}) + "\n",
            encoding="utf-8",
        )
        (coord_dir / "swarm" / "members.json").write_text(
            json.dumps({"title": "Types", "members": {"w1": {"conversation_id": "worker-bad-int", "wait_since": "invalid"}}}),
            encoding="utf-8",
        )
        _, members = tm.extract_swarm_members_from_transcript(transcript_path=tp, conversation_id="coord-types")
        self.assertEqual(members["worker-bad-int"]["wait_since"], 0)
        res = tm.analyze_transcript(transcript_path=tp, include_subagents=False, include_quota=False)
        self.assertEqual(res["total_context_tokens"], 0)

    def test_security_companion_private_dir_and_swarm_worker_health_sync(self) -> None:
        home = Path(self._isolated_home_dir.name)
        state_dir = hook_runner._companion_state_dir()
        self.assertEqual(state_dir.resolve(), home.resolve())
        self.assertEqual(stat.S_IMODE(state_dir.stat().st_mode), 0o700)

        companion_src = (PLUGIN_ROOT / "scripts" / "titlebar_companion.mjs").read_text(encoding="utf-8")
        self.assertNotIn("os.tmpdir()", companion_src)
        self.assertIn("resolveCompanionStateDir", companion_src)
        self.assertIn("isSymbolicLink", companion_src)

        # Swarm worker health keys align between write_pattern_state and _check_swarm_worker_health
        coord_id = "coord-health"
        worker_id = "worker-health"
        coord_dir = home / "brain" / coord_id / ".system_generated"
        (coord_dir / "logs").mkdir(parents=True, exist_ok=True)
        (coord_dir / "swarm").mkdir(parents=True, exist_ok=True)
        coord_tp = coord_dir / "logs" / "transcript.jsonl"
        _write_jsonl(coord_tp, [{"type": "PLANNER_RESPONSE", "input_tokens": 1000, "cache_read_tokens": 5000}])
        (coord_dir / "swarm" / "members.json").write_text(
            json.dumps({"title": "Health Swarm", "members": {"alpha": {"conversation_id": worker_id, "killed": False}}}),
            encoding="utf-8",
        )
        tm.write_pattern_state({
            "found": True,
            "conversation_id": worker_id,
            "zero_cache_streak": 3,
            "tool_roi_summary": {"thrashing_detected": True},
        })
        alerts = hook_runner._check_swarm_worker_health(coord_id, str(coord_tp))
        self.assertTrue(any("Swarm worker thrashing: alpha" in a for a in alerts))
        self.assertTrue(any("Swarm worker cold-cache streak: alpha" in a for a in alerts))

        # Synced copy matches repo copy
        cfg_plugin = Path.home() / ".gemini" / "config" / "plugins" / "agy-scope"
        if cfg_plugin.exists():
            self.assertEqual(
                (PLUGIN_ROOT / "scripts" / "hook_runner.py").read_text(encoding="utf-8"),
                (cfg_plugin / "scripts" / "hook_runner.py").read_text(encoding="utf-8"),
            )

    def test_effective_cache_server_reset_ls_diag_and_handoff_idempotency(self) -> None:
        import quota_collector as qc

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. Server-side cache reset (<15s gap, monotonic context, 0 cached) + effective_cache_hit_pct
            tp = tmp_path / "conv-srv" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-03T10:00:00Z", "text": "Run audit"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:05Z",
                        "model": "gemini-4-neon-medium",
                        "input_tokens": 5000,
                        "cache_read_tokens": 180000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:12Z",
                        "model": "gemini-4-neon-medium",
                        "input_tokens": 185000,
                        "cache_read_tokens": 0,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-03T10:00:17Z",
                        "model": "gemini-4-neon-medium",
                        "input_tokens": 186000,
                        "cache_read_tokens": 0,
                    },
                ],
            )
            metrics = tm.analyze_transcript(transcript_path=tp, include_quota=False)
            self.assertTrue(metrics["server_cache_reset_suspected"])
            self.assertTrue(metrics["cache_miss_attribution"]["server_cache_reset_suspected"])
            self.assertLess(metrics["effective_cache_hit_pct"], metrics["session_cache_hit_pct"])
            self.assertTrue(any("server-side cache reset" in a for a in metrics["alerts"]))

            # 2. language_server.log safety overhead + CORTEX_TRAJECTORY FTS loop scanner
            ls_log = tmp_path / "language_server.log"
            lines = ["sir_flash_lite call triggered=false\n" for _ in range(22)]
            lines += ["severe_internal_risks_agy gemini-4-hydrogen-sonar triggered=false\n" for _ in range(10)]
            lines += ["conversations_fts index failed source=CORTEX_TRAJECTORY\n" for _ in range(6)]
            ls_log.write_text("".join(lines), encoding="utf-8")
            diag = qc.scan_language_server_log(roots=[tmp_path])
            self.assertTrue(diag["found"])
            self.assertEqual(diag["safety_light_calls"], 22)
            self.assertEqual(diag["safety_heavy_calls"], 10)
            self.assertEqual(diag["safety_triggered_true"], 0)
            self.assertEqual(diag["fts_cortex_loop_count"], 6)
            self.assertTrue(any("Background safety monitor overhead" in a for a in diag["alerts"]))
            self.assertTrue(any("CORTEX_TRAJECTORY" in a for a in diag["alerts"]))

            # 3. Idempotent prepare_clean_handoff deduplication
            mcp_server._HANDOFF_CACHE.clear()
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            try:
                h1 = mcp_server._handle_tool_call(
                    "prepare_clean_handoff",
                    {"transcript_path": str(tp), "conversation_id": "conv-srv", "goal_summary": "Ship fix"},
                )
                h2 = mcp_server._handle_tool_call(
                    "prepare_clean_handoff",
                    {"transcript_path": str(tp), "conversation_id": "conv-srv", "goal_summary": "Ship fix"},
                )
                self.assertFalse(h1["structuredContent"]["deduplicated"])
                self.assertTrue(h2["structuredContent"]["deduplicated"])
                self.assertEqual(h1["structuredContent"]["handoff_markdown"], h2["structuredContent"]["handoff_markdown"])
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_quota_reach_multiplier_reflects_cache_savings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            _write_jsonl(
                tp,
                [
                    {
                        "type": "USER_EXPLICIT",
                        "created_at": "2026-12-04T10:00:00Z",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-04T10:00:05Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 10000,
                        "cache_read_tokens": 90000,
                        "output_tokens": 500,
                    },
                ],
            )
            m = tm.analyze_transcript(transcript_path=tp, include_quota=False)
            expected = round(
                (m["session_cost_usd"] + m["session_cache_savings_usd"]) / m["session_cost_usd"],
                2,
            )
            self.assertEqual(m["quota_reach_multiplier"], expected)
            self.assertGreater(m["quota_reach_multiplier"], 5.0)

    def test_pre_tool_use_active_bloat_and_tiering_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big_py = Path(tmp) / "big.py"
            big_py.write_text("\n".join(f"x_{i} = {i}" for i in range(250)), encoding="utf-8")

            # 1. Un-sliced read_file on >200-line file is denied before entering context
            deny_read = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "read_file", "args": {"Path": str(big_py)}}}
            )
            self.assertEqual(deny_read.get("decision"), "deny")
            self.assertIn("StartLine/EndLine", deny_read.get("reason", ""))

            # Sliced read_file <=400 lines is allowed (returns {})
            ok_read = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "read_file", "args": {"Path": str(big_py), "StartLine": 1, "EndLine": 100}}}
            )
            self.assertEqual(ok_read, {})

            # 2. Unfiltered noisy test command prompts ask in PreToolUse
            ask_cmd = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest tests/"}}}
            )
            self.assertEqual(ask_cmd.get("decision"), "ask")
            self.assertIn("tail", ask_cmd.get("reason", ""))

            ok_cmd = hook_runner.handle_pre_tool_use(
                {"toolCall": {"name": "run_command", "args": {"CommandLine": "pytest tests/ -q"}}}
            )
            self.assertEqual(ok_cmd, {})

            # 3. Heavy parent invoking research subagent with inherit prompts flash/flash_lite
            tp = Path(tmp) / "heavy.jsonl"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-06T10:00:00Z", "text": "Audit"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-06T10:00:05Z",
                        "model": "gemini-4-carbon-medium",
                        "input_tokens": 20000,
                        "cache_read_tokens": 10000,
                        "output_tokens": 200,
                    },
                ],
            )
            ask_sub = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Role": "Codebase Explorer", "Model": "inherit"},
                    },
                }
            )
            self.assertEqual(ask_sub.get("decision"), "ask")
            self.assertIn("flash", ask_sub.get("reason", ""))

            ok_sub = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {
                        "name": "invoke_subagent",
                        "args": {"TypeName": "research", "Role": "Codebase Explorer", "Model": "flash"},
                    },
                }
            )
            self.assertEqual(ok_sub, {})

            # 4. Heavy parent calling swarm(action='add') without model prompts lighter model
            ask_swarm = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {"name": "swarm", "args": {"action": "add", "name": "worker-1", "brief": "do task"}},
                }
            )
            self.assertEqual(ask_swarm.get("decision"), "ask")
            self.assertIn("flash", ask_swarm.get("reason", ""))

            ok_swarm = hook_runner.handle_pre_tool_use(
                {
                    "transcriptPath": str(tp),
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "worker-1", "model": "flash", "brief": "do task"},
                    },
                }
            )
            self.assertEqual(ok_swarm, {})

            # 5. Intra-turn 4x identical tool call hard-denies in PreToolUse
            loop_payload = {
                "conversationId": "conv-loop-4x",
                "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hello"}},
            }
            for _ in range(3):
                self.assertEqual(hook_runner.handle_pre_tool_use(loop_payload), {})
            deny_loop = hook_runner.handle_pre_tool_use(loop_payload)
            self.assertEqual(deny_loop.get("decision"), "deny")
            self.assertIn("repeated 4x", deny_loop.get("reason", ""))

            # 6. Idle MCP server detection identifies servers with 0 recent calls
            import storage_and_bloat as sb

            home_root = Path(self._isolated_home_dir.name)
            tlog = home_root / "brain" / "conv-idle-mcp" / ".system_generated" / "logs" / "transcript.jsonl"
            tlog.parent.mkdir(parents=True, exist_ok=True)
            tlog.write_text('{"tool": "mcp_usedsrv_ping"}\n', encoding="utf-8")
            idle = sb.find_idle_mcp_servers(["usedsrv", "idlesrv"], lambda: [home_root])
            self.assertEqual(idle, ["idlesrv"])

            # 7. Blocked tool calls are recorded in usage_rollups.all_time.blocks
            insights = tl.get_learned_insights()
            self.assertGreaterEqual(insights["usage_rollups"]["all_time"]["blocks"], 2)

    def test_dashboard_polls_quota_and_invalidates_etag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tp = root / "brain" / "conv-quota-etag" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            _write_jsonl(
                tp,
                [
                    {
                        "type": "USER_INPUT",
                        "text": "hello",
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-08T16:00:00Z",
                        "completed_at": "2026-12-08T16:00:05Z",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 1000,
                        "cache_read_tokens": 0,
                        "output_tokens": 100,
                    },
                ],
            )
            snap_file = root / "qa_quota_snapshots.jsonl"
            snap_file.write_text(
                json.dumps(
                    {
                        "capturedAt": "2026-12-08T16:00:00Z",
                        "pools": [{"poolName": "Gemini 4", "remainingPct": 96.83}],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(tm, "candidate_antigravity_homes", return_value=[root]), mock.patch(
                "quota_collector.poll_and_record_quota"
            ) as mock_poll:
                p1 = mcp_server._build_dashboard_payload({"transcript_path": str(tp)})
                mock_poll.assert_called_once_with(min_poll_interval_s=2.0, timeout_s=0.4)
                self.assertEqual(p1["metrics"]["quota_pools"][0]["remainingPct"], 96.83)

                # Second call stabilizes db_mtime; third call with p2's etag must short-circuit
                p2 = mcp_server._build_dashboard_payload({"transcript_path": str(tp), "etag": p1["etag"]})
                self.assertEqual(mock_poll.call_args_list[1].kwargs["min_poll_interval_s"], 15.0)
                p2_cached = mcp_server._build_dashboard_payload({"transcript_path": str(tp), "etag": p2["etag"]})
                self.assertTrue(p2_cached.get("unchanged"))

                # Updating qa_quota_snapshots.jsonl must invalidate the ETag even if transcript is unchanged
                snap_file.write_text(
                    snap_file.read_text(encoding="utf-8")
                    + json.dumps(
                        {
                            "capturedAt": "2026-12-08T16:02:00Z",
                            "pools": [{"poolName": "Gemini 4", "remainingPct": 93.26}],
                        }
                    )
                    + "\n",
                    encoding="utf-8",
                )
                p3 = mcp_server._build_dashboard_payload({"transcript_path": str(tp), "etag": p2["etag"]})
                self.assertFalse(p3.get("unchanged"))
                self.assertNotEqual(p3["etag"], p2["etag"])
                self.assertEqual(p3["metrics"]["quota_pools"][0]["remainingPct"], 93.26)

                # Updating agy_scope_active_session.json must also invalidate the ETag
                active_file = root / "agy_scope_active_session.json"
                active_file.write_text(json.dumps({"conversation_id": "conv-quota-etag"}), encoding="utf-8")
                p4 = mcp_server._build_dashboard_payload({"transcript_path": str(tp), "etag": p3["etag"]})
                self.assertFalse(p4.get("unchanged"))
                self.assertNotEqual(p4["etag"], p3["etag"])

    def test_weekly_quota_pools_summary_and_ui_bands(self) -> None:
        import quota_collector as qc
        import telemetry_learner as tl
        from datetime import datetime, timezone

        ref_ms = datetime(2026, 12, 13, 16, 0, 0, tzinfo=timezone.utc).timestamp() * 1000.0
        snapshots = [
            # Older than 7d — must be excluded
            {
                "capturedAt": "2026-12-01T10:00:00Z",
                "pools": [{"poolName": "Gemini 4", "remainingFraction": 0.5, "resetTimeIso": "2026-12-01T15:00:00Z"}],
            },
            # Window 1: drops from 1.0 -> 0.4 (60% used)
            {
                "capturedAt": "2026-12-10T10:00:00Z",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 1.0, "resetTimeIso": "2026-12-10T15:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 1.0, "resetTimeIso": "2026-12-10T15:00:00Z"},
                ],
            },
            {
                "capturedAt": "2026-12-10T12:00:00Z",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.4, "resetTimeIso": "2026-12-10T15:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 0.85, "resetTimeIso": "2026-12-10T15:00:00Z"},
                ],
            },
            # Window 2: new resetTimeIso starts at 0.75 (25% already used) -> drops to 0.5 (another 25% used)
            {
                "capturedAt": "2026-12-12T10:00:00Z",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.75, "resetTimeIso": "2026-12-12T15:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 1.0, "resetTimeIso": "2026-12-12T15:00:00Z"},
                ],
            },
            {
                "capturedAt": "2026-12-12T11:00:00Z",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.5, "resetTimeIso": "2026-12-12T15:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 1.0, "resetTimeIso": "2026-12-12T15:00:00Z"},
                ],
            },
        ]

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "stats.db"
            with tl._open_conn(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO turn_telemetry (
                        conversation_id, model, total_context_tokens, input_tokens,
                        cache_read_tokens, cache_hit_pct, is_cache_miss, output_tokens,
                        weighted_burn_tokens, cost_usd, cache_savings_usd
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("c1", "gemini-4-hydrogen-medium", 50000, 1000, 49000, 98.0, 0, 500, 2_500_000, 1.25, 0.5),
                )
                conn.commit()
            summary = qc.compute_weekly_quota_summary(snapshots, days=7, db_path=db_path, now_ms=ref_ms)

        by_name = {item["poolName"]: item for item in summary}
        self.assertIn("Gemini 4", by_name)
        self.assertIn("Claude", by_name)
        # Gemini 4: 60% (window 1) + 25% (window 2 initial) + 25% (window 2 drop) = 110%
        self.assertAlmostEqual(by_name["Gemini 4"]["pctUsed"], 110.0, places=2)
        self.assertAlmostEqual(by_name["Gemini 4"]["fiveHrPoolsUsed"], 1.1, places=2)
        self.assertEqual(by_name["Gemini 4"]["windowCount"], 2)
        self.assertEqual(by_name["Gemini 4"]["weightedBurnTokens"], 2_500_000)
        self.assertEqual(by_name["Gemini 4"]["turns"], 1)
        self.assertAlmostEqual(by_name["Claude"]["pctUsed"], 15.0, places=2)

        viewer_html = (Path(__file__).resolve().parents[1] / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn("quotaBand5h", viewer_html)
        self.assertIn("quotaBand7d", viewer_html)
        self.assertIn("quotaWeeklyPills", viewer_html)
        self.assertIn("weekly_quota_pools", viewer_html)
        self.assertIn("weekly_remaining_pools", viewer_html)
        self.assertIn("Weekly Quota", viewer_html)


if __name__ == "__main__":
    unittest.main()
