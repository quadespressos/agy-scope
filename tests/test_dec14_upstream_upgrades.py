"""Tests for Dec 14, 2026 upstream updates (Gemini 4 1.25x cache write, 2.40.0 cache discard, run_workflow, deprecations)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import fanout_detectors as fd  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import quota_collector as qc  # noqa: E402
import subagent_ledger as sl  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class TestDec14UpstreamUpgrades(unittest.TestCase):
    def test_gemini4_cache_write_date_gated(self) -> None:
        self.assertEqual(pc.cache_write_multiplier("gemini-4-neon", as_of_date="2026-12-14"), 1.0)
        self.assertEqual(pc.cache_write_multiplier("gemini-4-neon", as_of_date="2027-01-12"), 1.25)
        self.assertEqual(pc.cache_write_multiplier("gemini-4-carbon", as_of_date="2027-02-01"), 1.25)
        self.assertEqual(pc.cache_write_multiplier("claude-opus-4-6", as_of_date="2026-12-14"), 1.25)

    def test_estimate_turn_cache_roi(self) -> None:
        roi = pc.estimate_turn_cache_roi(
            "gemini-4-neon",
            cache_read_tokens=1_000_000,
            cache_write_tokens=1_000_000,
            homes_fn=lambda: [],
            as_of_date="2027-01-12",
        )
        # Neon: in=$3.00, cache=$0.15 => read savings=$2.85, write surcharge=$0.75, net=$2.10
        self.assertAlmostEqual(roi["gross_read_savings_usd"], 2.85, places=4)
        self.assertAlmostEqual(roi["cache_write_surcharge_usd"], 0.75, places=4)
        self.assertAlmostEqual(roi["net_cache_savings_usd"], 2.10, places=4)

    def test_quota_weighted_burn_includes_cache_write(self) -> None:
        base = qc.compute_weighted_burn_tokens(1000, 0, 0, "gemini-4-neon")
        with_write = qc.compute_weighted_burn_tokens(
            1000, 0, 0, "gemini-4-neon", cache_write=1000, as_of_date="2027-01-12"
        )
        self.assertGreater(with_write, base)

    def test_omni_11_deprecation(self) -> None:
        dep = pc.get_model_deprecation_info("gemini-omni-1.1-flash")
        self.assertIsNotNone(dep)
        self.assertEqual(dep["replacement"], "gemini-omni-1.2-flash")

    def test_plan_execute_cache_discard_and_deprecation_alert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp) / "transcript.jsonl"
            nodes = [
                {
                    "type": "USER_EXPLICIT",
                    "content": "Plan a refactor",
                    "created_at": "2026-12-14T10:00:00Z",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-argon",
                    "mode": "plan",
                    "input_tokens": 5000,
                    "cache_read_tokens": 60000,
                    "output_tokens": 400,
                    "created_at": "2026-12-14T10:00:05Z",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-argon",
                    "mode": "execute",
                    "input_tokens": 65000,
                    "cache_read_tokens": 0,
                    "output_tokens": 500,
                    "created_at": "2026-12-14T10:00:10Z",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-argon",
                    "mode": "execute",
                    "input_tokens": 1000,
                    "cache_read_tokens": 65000,
                    "output_tokens": 300,
                    "created_at": "2026-12-14T10:00:15Z",
                },
            ]
            tpath.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(transcript_path=str(tpath), include_quota=False, use_cooldowns=False)
            self.assertEqual(res["cache_discard_count"], 1)
            self.assertEqual(res["rebilled_uncached_tokens"], 65000)
            self.assertEqual(res["latest_cache_discard"]["cause"], "plan_execute_handoff")
            self.assertIn("model_deprecation", res)
            self.assertTrue(any("gemini-4-argon" in a for a in res["alerts"]))

    def test_fanout_run_workflow_and_sharded_swarm(self) -> None:
        node = {
            "type": "PLANNER_RESPONSE",
            "toolCalls": [
                {"name": "run_workflow", "arguments": {"Description": "fan out"}},
                {"name": "swarm", "arguments": {"action": "add", "name": "worker", "tasks": ["a", "b", "c"]}},
            ],
        }
        launches, adds, kills = fd._launches_in(node)
        self.assertEqual(launches, 4)
        self.assertEqual(adds, 3)
        self.assertEqual(kills, 0)

    def test_subagent_ledger_read_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "killed.json"
            sl.record_killed_subagents(
                ["sub-1"],
                homes_fn=lambda: [Path(tmp)],
                atomic_write_fn=tm._atomic_write_json,
                ledger_file=ledger,
            )
            self.assertTrue(sl.is_killed_subagent("sub-1", lambda: [Path(tmp)], ledger_file=ledger))
            self.assertFalse(sl.is_killed_subagent("sub-2", lambda: [Path(tmp)], ledger_file=ledger))


if __name__ == "__main__":
    unittest.main()
