import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import _isolated_env  # noqa: E402
import mcp_server as ms  # noqa: E402
import telemetry_learner as tl  # noqa: E402


class TestWeeklyReport(unittest.TestCase):
    def test_record_turn_persists_cost_and_weekly_report_aggregates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "stats.db"
            now = time.time()
            # Current 7d window: 2 sessions, 3 turns
            tl.record_turn(
                conversation_id="conv-a",
                model="gemini-4-hydrogen-medium",
                total_context_tokens=50_000,
                input_tokens=5_000,
                cache_read_tokens=45_000,
                cache_hit_pct=90.0,
                inter_turn_gap_s=12.0,
                output_tokens=1_000,
                db_path=db,
                created_at_ts=now - 3600,
            )
            tl.record_turn(
                conversation_id="conv-a",
                model="gemini-4-hydrogen-medium",
                total_context_tokens=60_000,
                input_tokens=2_000,
                cache_read_tokens=58_000,
                cache_hit_pct=96.7,
                inter_turn_gap_s=10.0,
                output_tokens=500,
                db_path=db,
                created_at_ts=now - 1800,
            )
            tl.record_turn(
                conversation_id="conv-b",
                model="claude-sonnet-5-5",
                total_context_tokens=40_000,
                input_tokens=40_000,
                cache_read_tokens=0,
                cache_hit_pct=0.0,
                inter_turn_gap_s=None,
                output_tokens=800,
                db_path=db,
                created_at_ts=now - 7200,
            )
            # Previous 7d window (10 days ago): 1 session, 1 turn
            tl.record_turn(
                conversation_id="conv-old",
                model="gemini-4-hydrogen-medium",
                total_context_tokens=30_000,
                input_tokens=3_000,
                cache_read_tokens=27_000,
                cache_hit_pct=90.0,
                inter_turn_gap_s=15.0,
                output_tokens=400,
                db_path=db,
                created_at_ts=now - 10 * 86400,
            )

            report = tl.get_weekly_report(days=7, db_path=db)
            self.assertEqual(report["window_days"], 7)
            cur = report["current_period"]
            prev = report["previous_period"]
            self.assertEqual(cur["sessions"], 2)
            self.assertEqual(cur["turns"], 3)
            self.assertEqual(cur["cache_misses"], 1)
            self.assertGreater(cur["estimated_cost_usd"], 0.0)
            self.assertGreater(cur["cache_savings_usd"], 0.0)
            self.assertEqual(prev["sessions"], 1)
            self.assertEqual(prev["turns"], 1)
            self.assertEqual(report["deltas"]["turns_delta"], 2)
            self.assertEqual(report["deltas"]["turns_pct_change"], 200.0)
            self.assertEqual(len(report["by_model"]), 2)
            self.assertEqual(report["by_model"][0]["model"], "gemini-4-hydrogen-medium")
            self.assertEqual(report["top_sessions"][0]["conversation_id"] in {"conv-a", "conv-b"}, True)
            self.assertIn("7-Day Usage Report", report["markdown"])

    def test_legacy_rows_without_stored_cost_are_priced_on_the_fly(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "legacy.db"
            tl.record_turn(
                conversation_id="conv-legacy",
                model="gemini-4-hydrogen-medium",
                total_context_tokens=20_000,
                input_tokens=2_000,
                cache_read_tokens=18_000,
                cache_hit_pct=90.0,
                inter_turn_gap_s=5.0,
                output_tokens=500,
                db_path=db,
            )
            # Simulate a pre-migration row where cost_usd and cache_savings_usd are 0.0
            with sqlite3.connect(str(db)) as conn:
                conn.execute("UPDATE turn_telemetry SET cost_usd = 0.0, cache_savings_usd = 0.0")
                conn.commit()
            report = tl.get_weekly_report(days=7, db_path=db)
            self.assertGreater(report["current_period"]["estimated_cost_usd"], 0.0)
            self.assertGreater(report["current_period"]["cache_savings_usd"], 0.0)

    def test_mcp_get_weekly_report_tool_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "mcp_stats.db"
            tl.record_turn(
                conversation_id="conv-mcp",
                model="gemini-4-hydrogen-medium",
                total_context_tokens=25_000,
                input_tokens=2_500,
                cache_read_tokens=22_500,
                cache_hit_pct=90.0,
                inter_turn_gap_s=8.0,
                output_tokens=300,
                db_path=db,
            )
            orig_get_weekly = tl.get_weekly_report

            def _patched_weekly(days: int = 7, db_path=None):
                return orig_get_weekly(days=days, db_path=db)

            with mock.patch.object(tl, "get_weekly_report", side_effect=_patched_weekly):
                res = ms.call_tool("get_weekly_report", {"days": 7})
                self.assertIn("structuredContent", res)
                self.assertEqual(res["structuredContent"]["current_period"]["turns"], 1)
                self.assertIn("7-Day Usage Report", res["content"][0]["text"])
                bad_str = ms.call_tool("get_weekly_report", {"days": "7"})
                self.assertTrue(bad_str.get("isError"))
                self.assertIn("Invalid days", bad_str["content"][0]["text"])
                bad_bool = ms.call_tool("get_weekly_report", {"days": True})
                self.assertTrue(bad_bool.get("isError"))
                self.assertIn("Invalid days", bad_bool["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
