import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import quota_collector as qc  # noqa: E402
import telemetry_learner as tl  # noqa: E402


class TestQuotaCollector(unittest.TestCase):
    def test_parse_and_append_quota_snapshot(self) -> None:
        raw = {
            "userStatus": {
                "cascadeModelConfigData": {
                    "clientModelConfigs": [
                        {
                            "label": "Gemini 4 Hydrogen (Medium)",
                            "quotaInfo": {"remainingFraction": 0.60, "resetTime": "2026-12-03T18:00:00Z"},
                        },
                        {
                            "label": "Claude Sonnet 5.5 (Medium)",
                            "quotaInfo": {"remainingFraction": 0.15, "resetTime": "2026-12-03T20:00:00Z"},
                        },
                    ]
                }
            }
        }
        snap = qc.parse_user_status_quota_response(
            raw, captured_at="2026-12-03T16:00:00Z", ls_version="1.0.test", ls_pid=1234
        )
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(len(snap["pools"]), 2)
        pools = {p["poolName"]: p for p in snap["pools"]}
        self.assertAlmostEqual(pools["Gemini 4"]["remainingPct"], 60.0)
        self.assertAlmostEqual(pools["Claude"]["remainingPct"], 15.0)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertTrue(qc.append_quota_snapshot_if_changed(snap, primary_root=root, heartbeat_s=300.0))
            # Identical snapshot within heartbeat should be debounced
            snap2 = dict(snap, capturedAt="2026-12-03T16:01:00Z")
            self.assertFalse(qc.append_quota_snapshot_if_changed(snap2, primary_root=root, heartbeat_s=300.0))
            # Changed fraction should append
            snap3 = {
                "capturedAt": "2026-12-03T16:02:00Z",
                "lsVersion": "1.0.test",
                "lsPid": 1234,
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.59, "remainingPct": 59.0, "resetTimeIso": "2026-12-03T18:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 0.10, "remainingPct": 10.0, "resetTimeIso": "2026-12-03T20:00:00Z"},
                ],
            }
            self.assertTrue(qc.append_quota_snapshot_if_changed(snap3, primary_root=root, heartbeat_s=300.0))
            loaded = qc.load_quota_snapshots(roots=[root])
            self.assertEqual(len(loaded), 2)

    def test_compute_quota_calibration_and_telemetry_query(self) -> None:
        snapshots = [
            {
                "capturedAt": "2026-12-03T16:00:00Z",
                "lsVersion": "1.0.test",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.60, "remainingPct": 60.0, "resetTimeIso": "2026-12-03T18:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 0.15, "remainingPct": 15.0, "resetTimeIso": "2026-12-03T20:00:00Z"},
                ],
            },
            {
                "capturedAt": "2026-12-03T16:05:00Z",
                "lsVersion": "1.0.test",
                "pools": [
                    {"poolName": "Gemini 4", "remainingFraction": 0.59, "remainingPct": 59.0, "resetTimeIso": "2026-12-03T18:00:00Z"},
                    {"poolName": "Claude", "remainingFraction": 0.10, "remainingPct": 10.0, "resetTimeIso": "2026-12-03T20:00:00Z"},
                ],
            },
        ]
        turns = [
            {
                "epochMs": 1796313700000,  # 2026-12-03T16:01:40Z
                "modelLabel": "Gemini 4 Hydrogen (Medium)",
                "weightedBurnTokens": 1_000_000,
                "freshInputTokens": 800_000,
                "cacheReadTokens": 1_000_000,
                "outputTokens": 25_000,
            },
            {
                "epochMs": 1796313720000,  # 2026-12-03T16:02:00Z
                "modelLabel": "Claude Sonnet 5.5 (Medium)",
                "weightedBurnTokens": 100_000,
                "freshInputTokens": 50_000,
                "cacheReadTokens": 300_000,
                "outputTokens": 5_000,
            },
        ]
        cal = qc.compute_quota_calibration(snapshots, turns)
        by_pool = {c["poolName"]: c for c in cal}
        self.assertEqual(by_pool["Gemini 4"]["estimatedPoolCapacityWtTokens"], 100_000_000)
        self.assertEqual(by_pool["Claude"]["estimatedPoolCapacityWtTokens"], 2_000_000)

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "stats.db"
            tl.record_turn(
                conversation_id="c1",
                model="claude-sonnet-5-5-medium",
                total_context_tokens=50000,
                input_tokens=5000,
                cache_read_tokens=45000,
                cache_hit_pct=90.0,
                inter_turn_gap_s=10.0,
                output_tokens=1000,
                weighted_burn_tokens=13500,
                db_path=db_path,
            )
            rows = tl.query_recent_turns_for_calibration(since_hours=24, db_path=db_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["weightedBurnTokens"], 13500)
            self.assertEqual(rows[0]["outputTokens"], 1000)

    def test_parse_user_quota_summary_and_weekly_delta(self) -> None:
        raw = {
            "response": {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {
                                "bucketId": "gemini-weekly",
                                "window": "weekly",
                                "remainingFraction": 0.813869,
                                "resetTime": "2026-12-19T22:12:57Z",
                            },
                            {
                                "bucketId": "gemini-5h",
                                "window": "5h",
                                "remainingFraction": 0.616169,
                                "resetTime": "2026-12-13T20:47:19Z",
                            },
                        ],
                    },
                    {
                        "displayName": "Claude and GPT models",
                        "buckets": [
                            {
                                "bucketId": "3p-weekly",
                                "window": "weekly",
                                "remainingFraction": 1,
                                "resetTime": "2026-12-20T19:36:45Z",
                            },
                        ],
                    },
                ]
            }
        }
        parsed = qc.parse_user_quota_summary_response(raw)
        self.assertIsNotNone(parsed)
        weekly = {p["poolName"]: p for p in parsed["weeklyPools"]}
        self.assertAlmostEqual(weekly["Gemini 4"]["remainingPct"], 81.3869, places=3)
        self.assertEqual(weekly["Gemini 4"]["resetTimeIso"], "2026-12-19T22:12:57Z")
        self.assertAlmostEqual(weekly["Claude"]["remainingPct"], 100.0, places=3)
        five_h = {p["poolName"]: p for p in parsed["fiveHourPools"]}
        self.assertAlmostEqual(five_h["Gemini 4"]["remainingPct"], 61.6169, places=3)

        prev = {"lsVersion": "1.0", "pools": [{"poolName": "Gemini 4", "remainingFraction": 0.616, "resetTimeIso": "2026-12-13T20:47:19Z"}]}
        nxt = {**prev, "weeklyPools": parsed["weeklyPools"]}
        self.assertTrue(qc._snapshots_have_meaningful_delta(prev, nxt))
        self.assertFalse(qc._snapshots_have_meaningful_delta(nxt, nxt))


if __name__ == "__main__":
    unittest.main()
