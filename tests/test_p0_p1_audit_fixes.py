"""Regression tests for P0/P1 audit fixes across backend, hooks, MCP, and UI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import hook_runner
import latency_breakdown as lb
import mcp_server
import quota_collector as qc
import storage_and_bloat as sab
import telemetry_learner as tl
import transcript_metrics as tm
import worker_health as wh


class TestBackendP0Fixes(unittest.TestCase):
    def test_analyze_transcript_emits_turn_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "transcript.jsonl"
            nodes = [
                {"type": "USER_EXPLICIT", "timestamp": "2026-12-07T10:00:00Z", "text": "hi"},
                {
                    "type": "PLANNER_RESPONSE",
                    "timestamp": "2026-12-07T10:00:02Z",
                    "model": "gemini-4-neon-medium",
                    "usage": {"inputTokens": 1000, "outputTokens": 100, "cacheReadTokens": 0},
                },
                {"type": "USER_EXPLICIT", "timestamp": "2026-12-07T10:00:10Z", "text": "next"},
                {
                    "type": "PLANNER_RESPONSE",
                    "timestamp": "2026-12-07T10:00:12Z",
                    "model": "gemini-4-neon-medium",
                    "usage": {"inputTokens": 1500, "outputTokens": 120, "cacheReadTokens": 900},
                },
            ]
            p.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            m = tm.analyze_transcript(str(p))
            self.assertEqual(m.get("turn_count"), 2)

    def test_finished_non_swarm_subagent_is_not_working_or_colliding(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = home / "brain"
            parent_id = "11111111-1111-1111-1111-111111111111"
            child_id = "22222222-2222-2222-2222-222222222222"
            parent_dir = brain / parent_id / ".system_generated" / "logs"
            child_dir = brain / child_id / ".system_generated" / "logs"
            parent_dir.mkdir(parents=True)
            child_dir.mkdir(parents=True)

            parent_nodes = [
                {
                    "type": "PLANNER_RESPONSE",
                    "timestamp": "2026-12-07T10:00:00Z",
                    "toolCalls": [
                        {
                            "name": "invoke_subagent",
                            "args": {"TypeName": "research", "Role": "Auditor"},
                        }
                    ],
                },
                {
                    "type": "TOOL_RESULT",
                    "timestamp": "2026-12-07T10:00:01Z",
                    "toolName": "invoke_subagent",
                    "text": json.dumps({"conversationId": child_id}),
                },
            ]
            child_nodes = [
                {"type": "USER_EXPLICIT", "timestamp": "2026-12-07T10:00:02Z", "text": "audit"},
                {
                    "type": "TOOL_RESULT",
                    "timestamp": "2026-12-07T10:00:03Z",
                    "is_error": True,
                    "text": "Command exited with code 1",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "timestamp": "2026-12-07T10:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "text": "Audit complete.",
                    "usage": {"inputTokens": 2000, "outputTokens": 200, "cacheReadTokens": 0},
                },
            ]
            parent_t = parent_dir / "transcript.jsonl"
            parent_t.write_text("\n".join(json.dumps(n) for n in parent_nodes) + "\n", encoding="utf-8")
            (child_dir / "transcript.jsonl").write_text(
                "\n".join(json.dumps(n) for n in child_nodes) + "\n", encoding="utf-8"
            )

            with mock.patch.object(tm, "candidate_antigravity_homes", return_value=[home]), mock.patch.object(
                tm.hp, "candidate_antigravity_homes", return_value=[home]
            ):
                rollup = tm.summarize_subagents_rollup(transcript_path=str(parent_t))
            self.assertEqual(rollup["subagent_count"], 1)
            member = rollup["subagents"][0]
            self.assertEqual(member["status"], "finished")
            self.assertEqual(member["phase"], "DONE")
            self.assertEqual(member["error_turns"], 1)
            self.assertFalse(tm._is_colliding_subagent(member))

    def test_research_and_isolated_invoke_subagent_not_colliding(self):
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "transcript.jsonl"
            nodes = [
                {"type": "USER_EXPLICIT", "text": "research"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T10:00:00Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 3000,
                    "cache_read_tokens": 25000,
                    "toolCalls": [
                        {"name": "invoke_subagent", "args": {"Role": "R1", "TypeName": '"research"'}},
                        {"name": "invoke_subagent", "args": {"Role": "R2", "TypeName": "research"}},
                        {"name": "invoke_subagent", "args": {"Role": "W1", "TypeName": "self", "Workspace": "share"}},
                        {"name": "invoke_subagent", "args": {"Role": "W2", "TypeName": "self", "Workspace": '"branch"'}},
                    ],
                },
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(transcript_path=tp, include_subagents=False, include_quota=False)
            self.assertEqual(res["concurrent_subagents"], 0)
            self.assertNotIn("parallel_collision", res["anomalies"])

    def test_latency_breakdown_user_explicit_not_idle_and_report_includes_slow_tools(self):
        nodes = [
            {"type": "USER_EXPLICIT", "created_at": "2026-12-07T10:00:00Z", "text": "go"},
            {"type": "PLANNER_RESPONSE", "created_at": "2026-12-07T10:00:12Z", "model": "gemini-4-neon-medium"},
            {"type": "RUN_COMMAND", "created_at": "2026-12-07T10:00:13Z", "command": "pytest"},
            {"type": "PLANNER_RESPONSE", "created_at": "2026-12-07T10:00:45Z", "model": "gemini-4-neon-medium"},
            {"type": "ERROR_MESSAGE", "created_at": "2026-12-07T10:00:46Z", "error": "generic non-capacity error"},
        ]
        res = lb.analyze_latency(nodes)
        sec = res["seconds_by_category"]
        self.assertEqual(sec.get("user_idle", 0.0), 0.0)
        self.assertGreaterEqual(sec.get("model_thinking", 0.0), 12.0)
        self.assertEqual(res["capacity_errors_by_model"], {})
        res["slow_tool_calls"] = [{"step": 2, "seconds": 32}]
        report = lb.format_report(res)
        self.assertIn("slow tool calls", report.lower())

    def test_worker_health_zero_step_503_and_suffix_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            cdir = brain / "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" / ".system_generated" / "logs"
            cdir.mkdir(parents=True)
            nodes = [
                {"type": "PLANNER_RESPONSE", "timestamp": "2026-12-07T10:00:00Z", "model": "gemini-4-neon-medium"},
                {
                    "type": "ERROR_MESSAGE",
                    "timestamp": "2026-12-07T10:00:01Z",
                    "error": "HTTP 503 No capacity available for model gemini-4-neon",
                },
                {
                    "type": "ERROR_MESSAGE",
                    "timestamp": "2026-12-07T10:00:02Z",
                    "error": "HTTP 503 No capacity available for model claude-opus-4-6-thinking",
                },
            ]
            (cdir / "transcript.jsonl").write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            rates = wh.compute_model_error_rates(brain)
            self.assertIn("gemini-4-neon", rates)
            self.assertEqual(rates["gemini-4-neon"]["steps"], 1)
            self.assertEqual(rates["gemini-4-neon"]["errors"], 1)
            self.assertIn("claude-opus-4-6-thinking", rates)
            self.assertEqual(rates["claude-opus-4-6-thinking"]["steps"], 0)
            self.assertEqual(rates["claude-opus-4-6-thinking"]["errors"], 1)

            rec = wh.recommend_model(rates, avoid="gemini-4-neon-medium")
            self.assertNotEqual(wh._normalize_model_name(rec or ""), "gemini-4-neon")

    def test_storage_and_bloat_file_count_and_truncated_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "antigravity"
            (home / "brain" / "conv1").mkdir(parents=True)
            (home / "brain" / "conv1" / "a.txt").write_text("hello", encoding="utf-8")
            bloat = sab.inspect_storage_bloat(lambda: [home])
            self.assertIn("truncated", bloat)
            self.assertFalse(bloat["truncated"])

            rules = sab.audit_rule_bloat(Path(tmp))
            self.assertIn("file_count", rules)
            self.assertEqual(rules["file_count"], len(rules["files"]))

    def test_wsl_windows_pid_alive_not_rejected(self):
        self.assertTrue(qc._is_pid_alive(999999, hub_path=Path("/mnt/c/Users/dev/hub.json")))

    def test_telemetry_learner_legacy_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "context_guard_stats.db"
            target = Path(tmp) / "agy_scope_stats.db"
            conn_old = tl._connect(legacy)
            conn_old.execute("CREATE TABLE IF NOT EXISTS legacy_marker (k TEXT)")
            conn_old.execute("INSERT INTO legacy_marker VALUES ('migrated')")
            conn_old.commit()
            conn_old.close()

            tl._migrate_legacy_db_if_needed(target)
            self.assertTrue(target.exists())
            conn = tl._connect(target)
            try:
                mode = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                self.assertGreaterEqual(mode, 1500)
                row = conn.execute("SELECT k FROM legacy_marker").fetchone()
                self.assertEqual(row[0], "migrated")
            finally:
                conn.close()


class TestHooksMcpAndUiFixes(unittest.TestCase):
    def test_hooks_kill_switch_all_events(self):
        env = _isolated_env.isolated_env(AGY_HOOKS_DISABLED="1")
        for event in ("SessionStart", "PreInvocation", "PostInvocation", "PreToolUse", "PostToolUse", "Stop"):
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "hook_runner.py"), event],
                input=json.dumps({"conversation_id": "test-conv"}),
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{event} stderr={proc.stderr}")
            if event == "Stop":
                self.assertEqual(json.loads(proc.stdout.strip()), {"decision": "allow"})
            elif event == "PreToolUse":
                self.assertEqual(proc.stdout.strip(), "")
            else:
                self.assertEqual(json.loads(proc.stdout.strip()), {})

    def test_per_alert_dedup_suppresses_repeated_context_rot(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(hook_runner, "_companion_state_dir", return_value=Path(tmp)):
                a1 = ["Context rot risk: 85% context window full", "Idle gap before turn: 150s"]
                self.assertFalse(hook_runner._should_suppress_repeated_pre_invocation("c1", a1))
                self.assertEqual(len(a1), 2)

                # Second turn with same rot alert + new alert: rot alert should be suppressed, new kept
                a2 = ["Context rot risk: 85% context window full", "New alert: slow tool"]
                self.assertFalse(hook_runner._should_suppress_repeated_pre_invocation("c1", a2))
                self.assertEqual(a2, ["New alert: slow tool"])

                # Third turn with only previously seen rot alert: fully suppressed
                a3 = ["Context rot risk: 85% context window full"]
                self.assertTrue(hook_runner._should_suppress_repeated_pre_invocation("c1", a3))

    def test_mcp_resources_and_tools(self):
        html = (REPO_ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn("clearHostThemeOverrides", html)
        self.assertIn("refreshSeq", html)
        self.assertIn("clearKilledBtn", html)
        self.assertIn("diagnosticsCard", html)
        self.assertIn("livePillBtn", html)
        self.assertIn("copyCompactCommand", html)

        # Verify inspect_storage_bloat uses cached helper
        with mock.patch.object(mcp_server, "_get_cached_storage_bloat", return_value={"total_mb": 1.2, "areas": []}) as m_cache:
            out = mcp_server._handle_tool_call("inspect_storage_bloat", {})
            self.assertEqual(m_cache.call_count, 1)
            self.assertIn("text", out["content"][0])

    def test_viewer_html_inline_script_syntax(self):
        html = (REPO_ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S | re.I)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory() as tmp:
            js_path = Path(tmp) / "viewer_inline.js"
            js_path.write_text("\n;\n".join(scripts), encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, timeout=15)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_doctor_json_smoke(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "doctor.py"), "--json"],
            env=_isolated_env.isolated_env(),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        names = {c["name"] for c in data.get("checks", [])}
        self.assertIn("legacy_plugin", names)
        self.assertIn("hooks_kill_switch", names)


if __name__ == "__main__":
    unittest.main()
