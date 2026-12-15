import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import quota_collector as qc  # noqa: E402


def _make_snapshot(
    captured_at: str,
    five_h_pct: float,
    weekly_pct: float,
    *,
    pool_name: str = "Gemini 4",
    reset_5h: str = "2026-12-15T18:00:00Z",
    reset_weekly: str = "2026-12-21T18:00:00Z",
) -> dict:
    return {
        "capturedAt": captured_at,
        "lsVersion": "1.2.test",
        "pools": [
            {
                "poolName": pool_name,
                "remainingFraction": round(five_h_pct / 100.0, 6),
                "remainingPct": five_h_pct,
                "resetTimeIso": reset_5h,
            }
        ],
        "weeklyPools": [
            {
                "poolName": pool_name,
                "remainingFraction": round(weekly_pct / 100.0, 6),
                "remainingPct": weekly_pct,
                "resetTimeIso": reset_weekly,
            }
        ],
    }


class TestDec15QuotaTelemetry(unittest.TestCase):
    def test_normal_weekly_to_5h_ratio_no_compression_alert(self) -> None:
        # 5h drops 15.0% (80 -> 65), weekly drops 1.0% (90 -> 89) => 15.0x ratio
        snaps = [
            _make_snapshot("2026-12-15T10:00:00Z", 80.0, 90.0),
            _make_snapshot("2026-12-15T10:15:00Z", 65.0, 89.0),
        ]
        res = qc.compute_quota_anomalies(snaps, local_turns_since_prev=5)
        self.assertAlmostEqual(res["weekly_to_5h_ratio"], 15.0, places=2)
        self.assertFalse(res["pool_compression_alert"])
        self.assertIsNone(res["pool_compression_detail"])
        self.assertFalse(res["idle_drain_detected"])
        self.assertAlmostEqual(res["by_pool"]["Gemini 4"]["weekly_to_5h_ratio"], 15.0, places=2)

    def test_compressed_ratio_triggers_pool_compression_alert(self) -> None:
        # 5h drops 4.0% (80 -> 76), weekly drops 1.0% (90 -> 89) => 4.0x ratio (<= 5.0x)
        snaps = [
            _make_snapshot("2026-12-15T10:00:00Z", 80.0, 90.0),
            _make_snapshot("2026-12-15T10:15:00Z", 76.0, 89.0),
        ]
        res = qc.compute_quota_anomalies(snaps, local_turns_since_prev=3)
        self.assertAlmostEqual(res["weekly_to_5h_ratio"], 4.0, places=2)
        self.assertTrue(res["pool_compression_alert"])
        self.assertIsInstance(res["pool_compression_detail"], str)
        self.assertIn("4.00x", res["pool_compression_detail"])
        self.assertFalse(res["idle_drain_detected"])

    def test_idle_drain_detected_on_zero_local_turns(self) -> None:
        # 5h drops 3.5% with 0 local turns -> idle_drain_detected == True
        snaps = [
            _make_snapshot("2026-12-15T10:00:00Z", 80.0, 90.0),
            _make_snapshot("2026-12-15T10:20:00Z", 76.5, 89.8),
        ]
        res = qc.compute_quota_anomalies(snaps, local_turns_since_prev=0)
        self.assertTrue(res["idle_drain_detected"])
        self.assertIsInstance(res["idle_drain_detail"], str)
        self.assertIn("0 local turns", res["idle_drain_detail"])
        self.assertTrue(res["by_pool"]["Gemini 4"]["idle_drain_detected"])

    def test_active_drain_not_flagged_as_idle_drain(self) -> None:
        # Same >= 2% drop, but with > 0 local turns -> idle_drain_detected == False
        snaps = [
            _make_snapshot("2026-12-15T10:00:00Z", 80.0, 90.0),
            _make_snapshot("2026-12-15T10:20:00Z", 75.0, 89.5),
        ]
        res = qc.compute_quota_anomalies(snaps, local_turns_since_prev=4)
        self.assertFalse(res["idle_drain_detected"])
        self.assertIsNone(res["idle_drain_detail"])
        self.assertFalse(res["by_pool"]["Gemini 4"]["idle_drain_detected"])

    def test_weekly_quota_summary_includes_anomaly_fields(self) -> None:
        snaps = [
            _make_snapshot("2026-12-15T10:00:00Z", 80.0, 90.0),
            _make_snapshot("2026-12-15T10:20:00Z", 76.0, 89.0),
        ]
        ref_ms = qc._parse_iso_ms("2026-12-15T10:25:00Z")
        with tempfile.TemporaryDirectory() as td:
            summary = qc.compute_weekly_quota_summary(
                snaps,
                days=7,
                db_path=Path(td) / "stats.db",
                now_ms=ref_ms,
                local_turns_since_prev=0,
            )
        by_name = {item["poolName"]: item for item in summary}
        self.assertIn("Gemini 4", by_name)
        g4 = by_name["Gemini 4"]
        self.assertAlmostEqual(g4["weekly_to_5h_ratio"], 4.0, places=2)
        self.assertTrue(g4["pool_compression_alert"])
        self.assertTrue(g4["idle_drain_detected"])

    def test_viewer_html_contains_quota_anomaly_hooks(self) -> None:
        viewer_path = Path(__file__).resolve().parents[1] / "ui" / "viewer.html"
        html = viewer_path.read_text(encoding="utf-8")
        for token in (
            "quotaRatioPill",
            "quotaAnomaliesRow",
            "weekly_to_5h_ratio",
            "pool_compression_alert",
            "idle_drain_detected",
            "Pool Compressed",
            "Idle Drain Detected",
        ):
            self.assertIn(token, html)


if __name__ == "__main__":
    unittest.main()
