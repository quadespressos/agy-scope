"""Tests for P0 reliability fixes, invoke_subagent discovery, board-aware fanout, and swarm latency."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import diagnostics  # noqa: E402
import doctor  # noqa: E402
import fanout_detectors as fd  # noqa: E402
import hook_runner as hr  # noqa: E402
import mcp_server as ms  # noqa: E402
import transcript_metrics as tm  # noqa: E402
import worker_health as wh  # noqa: E402


class SwarmReliabilityUpgradeTests(unittest.TestCase):
    def test_pre_tool_use_does_not_leak_inflight_on_deny(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            conv_id = "11111111-1111-1111-1111-111111111111"
            big_file = home / "big.py"
            big_file.write_text("\n".join(f"x = {i}" for i in range(400)), encoding="utf-8")
            with mock.patch.object(hr, "_companion_state_dir", return_value=home):
                resp = hr.handle_pre_tool_use(
                    {
                        "conversationId": conv_id,
                        "toolCall": {"name": "read_file", "args": {"Path": str(big_file)}},
                    }
                )
                self.assertEqual(resp.get("decision"), "deny")
                self.assertFalse((home / "inflight_tools.json").exists())

    def test_loop_deny_survives_db_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            conv_id = "22222222-2222-2222-2222-222222222222"
            with (
                mock.patch.object(hr, "_companion_state_dir", return_value=home),
                mock.patch.object(hr.tl, "record_and_check_tool_streak", return_value=5),
                mock.patch.object(hr, "_loop_confirmed_by_transcript", return_value=True),
                mock.patch.object(
                    hr.tl,
                    "record_guardrail_block",
                    side_effect=sqlite3.OperationalError("database is locked"),
                ),
            ):
                resp = hr.handle_pre_tool_use(
                    {
                        "conversationId": conv_id,
                        "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hi"}},
                    }
                )
                self.assertEqual(resp.get("decision"), "deny")
                self.assertIn("repeated 5x", resp.get("reason", ""))

    def test_invoke_subagent_generic_and_sender_discovery_with_roles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            parent_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            child_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
            sender_id = "cccccccc-cccc-cccc-cccc-cccccccccccc"
            task_sender = "dddddddd-dddd-dddd-dddd-dddddddddddd/task-10"

            p_log = home / "brain" / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
            p_log.parent.mkdir(parents=True, exist_ok=True)
            nodes = [
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-09T06:00:00Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 1000,
                    "cache_read_tokens": 800,
                    "output_tokens": 100,
                    "toolCalls": [
                        {
                            "name": "invoke_subagent",
                            "arguments": {"TypeName": "research", "Role": "Code Reliability Auditor"},
                        }
                    ],
                },
                {
                    "type": "GENERIC",
                    "created_at": "2026-12-09T06:00:01Z",
                    "text": f'Created the following subagent:\n{{\n  "conversationId": "{child_id}"\n}}',
                },
                {
                    "type": "SYSTEM_MESSAGE",
                    "created_at": "2026-12-09T06:00:05Z",
                    "content": f"[Message] sender={sender_id} content=done",
                },
                {
                    "type": "SYSTEM_MESSAGE",
                    "created_at": "2026-12-09T06:00:06Z",
                    "content": f"[Message] sender={task_sender} content=task done",
                },
            ]
            p_log.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")

            c_log = home / "brain" / child_id / ".system_generated" / "logs" / "transcript.jsonl"
            c_log.parent.mkdir(parents=True, exist_ok=True)
            c_log.write_text(
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-09T06:00:03Z",
                        "model": "gemini-4-flash",
                        "input_tokens": 500,
                        "cache_read_tokens": 200,
                        "output_tokens": 50,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            with mock.patch.object(tm, "candidate_antigravity_homes", return_value=[home]):
                ids = tm.extract_subagent_ids_from_transcript(transcript_path=p_log, conversation_id=parent_id)
                self.assertIn(child_id, ids)
                self.assertIn(sender_id, ids)
                self.assertNotIn("dddddddd-dddd-dddd-dddd-dddddddddddd", ids)

                rollup = tm.summarize_subagents_rollup(transcript_path=p_log, conversation_id=parent_id)
                self.assertEqual(rollup["subagent_count"], 1)
                sub = rollup["subagents"][0]
                self.assertEqual(sub["name"], "Code Reliability Auditor")
                self.assertEqual(sub["role"], "research")
                self.assertIsNotNone(sub["last_active_age_s"])

    def test_board_events_prevent_false_straggler(self) -> None:
        nodes = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-09T06:00:00Z",
                "step_index": 1,
                "toolCalls": [
                    {"name": "swarm", "arguments": {"action": "add", "name": "w1"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "w2"}},
                    {"name": "swarm", "arguments": {"action": "add", "name": "w3"}},
                ],
            },
            {
                "type": "SYSTEM_MESSAGE",
                "created_at": "2026-12-09T06:01:00Z",
                "content": "[Message] sender=11111111-1111-1111-1111-111111111111",
            },
            {
                "type": "SYSTEM_MESSAGE",
                "created_at": "2026-12-09T06:01:10Z",
                "content": "[Message] sender=22222222-2222-2222-2222-222222222222",
            },
        ]
        # Without board_events, 3333... looks missing after 400s (~6.6 min)
        ev_without = fd.extract_events(nodes)
        start_ts = ev_without["launch_nodes"][0]["ts"]
        self.assertIsNotNone(fd.straggler(ev_without, now=start_ts + 400.0))

        # With board_events for 3333..., all 3 reported
        ev_with = fd.extract_events(
            nodes,
            board_events=[(start_ts + 75.0, "33333333-3333-3333-3333-333333333333")],
        )
        self.assertIsNone(fd.straggler(ev_with, now=start_ts + 400.0))

    def test_idle_budget_merges_overlapping_launches(self) -> None:
        events = {
            "launch_nodes": [{"ts": 100.0}, {"ts": 105.0}, {"ts": 110.0}],
            "worker_msgs": [(400.0, "w1")],
        }
        # All 3 launches wait for 400.0; merged interval is [100, 400] = 300s (5 min), not 885s (14 min).
        msg = wh.idle_budget(events)
        self.assertIsNotNone(msg)
        self.assertIn("(5 min)", msg)

    def test_doctor_malformed_hooks_returns_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "scripts").mkdir()
            (root / "scripts" / "hook_runner.py").write_text("# ok", encoding="utf-8")
            (root / "hooks.json").write_text(
                json.dumps({"agy-scope": {"PreToolUse": [{"hooks": None}]}}),
                encoding="utf-8",
            )
            status, detail = doctor._check_hooks_health(root)
            self.assertEqual(status, "fail")
            self.assertIn("must be a list", detail)

    def test_latency_breakdown_rolls_up_subagent_capacity_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            parent_id = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
            child_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
            p_log = home / "brain" / parent_id / ".system_generated" / "logs" / "transcript.jsonl"
            c_log = home / "brain" / child_id / ".system_generated" / "logs" / "transcript.jsonl"
            p_log.parent.mkdir(parents=True, exist_ok=True)
            c_log.parent.mkdir(parents=True, exist_ok=True)
            p_log.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-09T06:00:00Z", "model": "gemini-4-hydrogen-medium"}),
                        json.dumps({"type": "GENERIC", "created_at": "2026-12-09T06:00:01Z", "text": f'Created the following subagent:\n{{"conversationId": "{child_id}"}}'}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            c_log.write_text(
                "\n".join(
                    [
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-09T06:00:02Z", "model": "gemini-4-flash"}),
                        json.dumps({"type": "ERROR_MESSAGE", "created_at": "2026-12-09T06:00:03Z", "error": "No capacity available for model gemini-4-flash (HTTP 503)"}),
                        json.dumps({"type": "PLANNER_RESPONSE", "created_at": "2026-12-09T06:01:03Z", "model": "gemini-4-flash"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(tm, "candidate_antigravity_homes", return_value=[home]):
                res = ms.call_tool("get_latency_breakdown", {"transcript_path": str(p_log), "conversation_id": parent_id})
                sc = res["structuredContent"]
                self.assertEqual(sc["subagent_latency_summary"]["subagent_count"], 1)
                self.assertEqual(sc["subagent_capacity_errors_by_model"].get("gemini-4-flash"), 1)
                self.assertIn("Subagent capacity/API errors by model:", res["content"][0]["text"])

    def test_diagnostic_bundle_includes_doctor_issues(self) -> None:
        fake_doc = {"checks": [{"name": "hooks.json", "status": "fail", "detail": "Invalid /home/dev/hooks.json"}]}
        with mock.patch.object(doctor, "run_doctor", return_value=fake_doc):
            bundle = diagnostics.build_diagnostic_bundle({"model": "gemini-4-flash"})
            self.assertIn("## Health Check Issues (1)", bundle["markdown"])
            self.assertIn("hooks.json", bundle["markdown"])


if __name__ == "__main__":
    unittest.main()
