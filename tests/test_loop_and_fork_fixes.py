"""Unit tests for loop ping-pong false-positive fix, fork lineage detection, and tool-bloat deferral advice."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import hook_runner  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import transcript_metrics as tm  # noqa: E402


T0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scan(**kw):
    base = dict(
        react_error_streak=0,
        invoke_subagent_in_window=0,
        saw_swarm_tool=False,
        saw_invoke_subagent=False,
        subagent_msg_count=0,
        steps_since_user=0,
    )
    return SimpleNamespace(**{**base, **kw})


def _walk(**kw):
    base = dict(
        recent_sigs=[],
        roi_tool_turns=0,
        roi_edit_turns=0,
        recent_turns=[],
        cache_miss_attribution=None,
    )
    return SimpleNamespace(**{**base, **kw})


def _classify(scan=None, walk=None, **kw):
    args = dict(
        alerts=[],
        compaction_pending_turn=False,
        context_breakdown={},
        context_rot_alerted=False,
        effective_error_turns=0,
        mcp_server_breakdown=[],
        model_name="gemini-4-flash",
        prefix_invalidation_alerted=False,
        repeated_streak=0,
        repeated_tool="",
        session_cost=0.0,
        subagent_rollup={"subagents": []},
        t_level="",
        thrashing_detected=False,
        total_context=50_000,
    )
    args.update(kw)
    res = tm._classify_agentic_patterns(scan or _scan(), walk or _walk(), **args)
    return res, args["alerts"]


class LoopPingPongIdleBreakTests(unittest.TestCase):
    def test_idle_break_cold_start_reread_does_not_trigger_pingpong(self) -> None:
        turns = [
            {"input_tokens": 500, "cache_read_tokens": 40_000, "gap_seconds": 5.0},
            {"input_tokens": 600, "cache_read_tokens": 41_000, "gap_seconds": 5.0},
            {"input_tokens": 700, "cache_read_tokens": 42_000, "gap_seconds": 5.0},
            {"input_tokens": 45_000, "cache_read_tokens": 0, "gap_seconds": 600.0},
        ]
        res, alerts = _classify(
            _scan(steps_since_user=8),
            _walk(recent_turns=turns, cache_miss_attribution={"cause": "ttl_expiry"}),
            repeated_streak=3,
        )
        self.assertFalse(res.swarm_pingpong)
        self.assertNotIn("swarm_pingpong", res.anomalies)
        self.assertFalse(any("ping-pong" in a for a in alerts))

    def test_ttl_expiry_below_default_cliff_still_suppressed(self) -> None:
        turns = [
            {"input_tokens": 1_000, "cache_read_tokens": 30_000, "gap_seconds": 10.0},
            {"input_tokens": 1_200, "cache_read_tokens": 31_000, "gap_seconds": 10.0},
            {"input_tokens": 1_400, "cache_read_tokens": 32_000, "gap_seconds": 10.0},
            {"input_tokens": 35_000, "cache_read_tokens": 0, "gap_seconds": 150.0},
        ]
        res, _ = _classify(
            _scan(saw_invoke_subagent=True),
            _walk(recent_turns=turns),
            gap_threshold=120.0,
        )
        self.assertFalse(res.swarm_pingpong)

    def test_mid_tail_idle_break_resets_window(self) -> None:
        turns = [
            {"input_tokens": 500, "cache_read_tokens": 20_000, "gap_seconds": 5.0},
            {"input_tokens": 800, "cache_read_tokens": 21_000, "gap_seconds": 5.0},
            {"input_tokens": 1_100, "cache_read_tokens": 22_000, "gap_seconds": 5.0},
            {"input_tokens": 25_000, "cache_read_tokens": 0, "gap_seconds": 400.0},
            {"input_tokens": 25_200, "cache_read_tokens": 25_000, "gap_seconds": 5.0},
        ]
        res, _ = _classify(_scan(saw_swarm_tool=True), _walk(recent_turns=turns))
        self.assertFalse(res.swarm_pingpong)

    def test_genuine_climb_after_idle_break_still_detected(self) -> None:
        turns = [
            {"input_tokens": 20_000, "cache_read_tokens": 0, "gap_seconds": 400.0},
            {"input_tokens": 22_000, "cache_read_tokens": 0, "gap_seconds": 5.0},
            {"input_tokens": 24_000, "cache_read_tokens": 0, "gap_seconds": 5.0},
            {"input_tokens": 26_000, "cache_read_tokens": 0, "gap_seconds": 5.0},
        ]
        res, alerts = _classify(_scan(saw_swarm_tool=True), _walk(recent_turns=turns))
        self.assertTrue(res.swarm_pingpong)
        self.assertTrue(any("ping-pong" in a for a in alerts))

    def test_analyze_transcript_end_to_end_idle_break_no_pingpong(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Run checks"},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5), "model": "gemini-4-flash", "input_tokens": 500, "cache_read_tokens": 40_000, "output_tokens": 100, "tool_calls": [{"name": "read_file", "arguments": {"Path": "/a.py"}}]},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(10), "model": "gemini-4-flash", "input_tokens": 600, "cache_read_tokens": 41_000, "output_tokens": 100, "tool_calls": [{"name": "read_file", "arguments": {"Path": "/b.py"}}]},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(15), "model": "gemini-4-flash", "input_tokens": 700, "cache_read_tokens": 42_000, "output_tokens": 100, "tool_calls": [{"name": "read_file", "arguments": {"Path": "/c.py"}}]},
            # Long idle break (600s) -> cold-start re-read should not trigger ping-pong
            {"type": "PLANNER_RESPONSE", "created_at": _ts(615), "model": "gemini-4-flash", "input_tokens": 45_000, "cache_read_tokens": 0, "output_tokens": 100, "tool_calls": [{"name": "invoke_subagent", "arguments": {"Prompt": "check"}}]},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = Path(td) / "brain" / "conv-idle" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(transcript_path=tp, db_path=Path(td) / "stats.db", include_quota=False, hook_mode=True)
        self.assertFalse(res["swarm_pingpong"])
        self.assertNotIn("swarm_pingpong", res["anomalies"])


class ForkLineageTests(unittest.TestCase):
    def _run_analyze(self, td: str, conv_id: str, rows: list[dict], pbtxt: str | None = None) -> dict:
        tp = Path(td) / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
        tp.parent.mkdir(parents=True, exist_ok=True)
        tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        if pbtxt is not None:
            ann = Path(td) / "annotations" / f"{conv_id}.pbtxt"
            ann.parent.mkdir(parents=True, exist_ok=True)
            ann.write_text(pbtxt, encoding="utf-8")
        return tm.analyze_transcript(transcript_path=tp, db_path=Path(td) / "stats.db", include_quota=False, hook_mode=True)

    def test_detects_forked_from_in_transcript_header(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Continue", "forked_from": "parent-conv-123"},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5), "model": "gemini-4-flash", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            res = self._run_analyze(td, "child-conv-1", rows)
        self.assertEqual(res.get("forked_from"), "parent-conv-123")

    def test_detects_parent_conversation_id_in_metadata(self) -> None:
        rows = [
            {"type": "SESSION_START", "created_at": _ts(0), "metadata": {"parentConversationId": "parent-conv-456"}},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5), "model": "gemini-4-flash", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            res = self._run_analyze(td, "child-conv-2", rows)
        self.assertEqual(res.get("forked_from"), "parent-conv-456")

    def test_detects_forked_from_in_annotation_pbtxt(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Forked task"},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5), "model": "gemini-4-flash", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            res = self._run_analyze(td, "child-conv-3", rows, pbtxt='title: "Fork"\nforked_from: "parent-conv-789"\n')
        self.assertEqual(res.get("forked_from"), "parent-conv-789")

    def test_no_fork_metadata_omits_forked_from(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Normal task"},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5), "model": "gemini-4-flash", "input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 50},
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            res = self._run_analyze(td, "normal-conv", rows)
        self.assertNotIn("forked_from", res)


class ToolBloatDeferLoadingTests(unittest.TestCase):
    def test_distinguishes_eager_and_defer_loading_with_actionable_advice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / ".gemini").mkdir(parents=True)
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True)
            (ws / ".mcp.json").write_text(
                json.dumps(
                    {
                        "mcpServers": {
                            "heavy-srv": {
                                "command": "npx",
                                "tools": {
                                    "t1": {"eager": True},
                                    "t2": {"eager": True},
                                    "t3": {"defer_loading": False},
                                    "t4": {"defer_loading": False},
                                    "t5": {"defer_loading": True},
                                },
                            },
                            "lazy-srv": {"command": "echo", "defer_loading": True},
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(sb, "_gemini_base_dir", return_value=fake_home / ".gemini"):
                res = sb.audit_tool_bloat(lambda: [fake_home / ".gemini"], str(ws))
            self.assertEqual(res["eager_tool_count"], 4)
            self.assertEqual(res["deferred_tool_count"], 1)
            self.assertEqual(res["deferred_tools"], ["heavy-srv.t5"])
            self.assertEqual(res["lazy_servers"], ["lazy-srv"])

            with (
                mock.patch.object(sb, "_gemini_base_dir", return_value=fake_home / ".gemini"),
                mock.patch.object(hook_runner, "_ensure_titlebar_companion"),
                mock.patch.object(tm, "candidate_antigravity_homes", return_value=[fake_home / ".gemini"]),
            ):
                ss = hook_runner.handle_session_start({"workspacePath": str(ws), "conversationId": "conv-bloat"})
            msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Tool-bloat warning:", msg)
            self.assertIn("4 eager tool(s), 1 lazy server(s)", msg)
            self.assertIn("Deferred tools (`defer_loading: true`): 1", msg)
            self.assertIn('off `"eager": true`', msg)


if __name__ == "__main__":
    unittest.main()
