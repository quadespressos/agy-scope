"""Tests for search_web HTTP 429 / Grounding rate-limit detection across AGY Scope."""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import fanout_detectors as fd  # noqa: E402
import hook_runner as hr  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class SearchGroundingLimitsTests(unittest.TestCase):
    def test_varied_query_search_web_429_detected_despite_zero_identical_streak(self) -> None:
        t0 = datetime(2026, 12, 12, 23, 20, 0, tzinfo=timezone.utc)
        rows = [
            {"type": "USER_EXPLICIT", "created_at": t0.isoformat(), "content": "<USER_REQUEST>Research founders</USER_REQUEST>"},
        ]
        for i, q in enumerate(["MediaValet founder", "Cyclica co-founder", "VeroSource Fredericton"]):
            ts_call = (t0 + timedelta(seconds=10 * (i + 1))).isoformat()
            ts_res = (t0 + timedelta(seconds=10 * (i + 1) + 1)).isoformat()
            rows.append(
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": ts_call,
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 18000,
                    "output_tokens": 150,
                    "tool_calls": [{"name": "search_web", "arguments": {"query": q}}],
                }
            )
            rows.append(
                {
                    "type": "TOOL_RESULT",
                    "created_at": ts_res,
                    "tool_name": "search_web",
                    "is_error": True,
                    "content": "transport error (ResourceExhausted, HTTP 429): Resource has been exhausted (e.g. check quota).",
                }
            )

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = Path(td) / "brain" / "conv-429" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )

        self.assertEqual(res["repeated_tool_streak"], 1)
        sg = res["search_grounding"]
        self.assertEqual(sg["calls"], 3)
        self.assertEqual(sg["errors"], 3)
        self.assertEqual(sg["rate_limited_429"], 3)
        self.assertEqual(sg["consecutive_429"], 3)
        self.assertEqual(sg["status"], "rate_limited")
        self.assertTrue(any("Search grounding rate limited" in a for a in res["alerts"]))

    def test_post_tool_use_queues_warning_on_search_web_429(self) -> None:
        conv_id = "conv-post-429"
        with mock.patch.object(hr, "_queue_warning") as qmock:
            hr.handle_post_tool_use(
                {
                    "conversationId": conv_id,
                    "toolCall": {"name": "search_web", "args": {"query": "test"}},
                    "error": "HTTP 429: RESOURCE_EXHAUSTED",
                }
            )
        qmock.assert_called_once()
        self.assertEqual(qmock.call_args[0][0], conv_id)
        self.assertEqual(qmock.call_args[0][1], "search_web_429")
        self.assertIn("HTTP 429", qmock.call_args[0][2])

    def test_search_fanout_detector_flags_parallel_429_burst(self) -> None:
        now = 1_765_500_000.0
        t_launch = datetime.fromtimestamp(now - 30, tz=timezone.utc).isoformat()
        nodes = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": t_launch,
                "tool_calls": [
                    {"name": "invoke_subagent", "arguments": {"Role": "r1"}},
                    {"name": "invoke_subagent", "arguments": {"Role": "r2"}},
                ],
            },
        ]
        for idx in range(3):
            nodes.append(
                {
                    "type": "TOOL_RESULT",
                    "created_at": datetime.fromtimestamp(now - 10 + idx, tz=timezone.utc).isoformat(),
                    "tool_name": "search_web",
                    "content": "HTTP 429: Resource has been exhausted",
                }
            )
        events = fd.extract_events(nodes)
        msg = fd.search_fanout(nodes, events, now=now)
        self.assertIsNotNone(msg)
        self.assertIn("Search fan-out", msg or "")


if __name__ == "__main__":
    unittest.main()
