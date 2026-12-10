import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import transcript_metrics as tm  # noqa: E402


class SessionTotalsDegraded(unittest.TestCase):
    def test_failure_is_recorded_not_swallowed(self):
        degraded: list[str] = []
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "nope.jsonl"
            self.assertIsNone(tm._load_session_totals(missing, "conv", "model", None, degraded))
        self.assertEqual(degraded, ["session_totals"])


class QuotaDegraded(unittest.TestCase):
    def test_calibration_failure_is_recorded(self):
        degraded: list[str] = []
        result: dict = {"model": "gemini"}
        with mock.patch.object(tm, "read_qa_quota_snapshot", return_value=None), mock.patch(
            "quota_collector.load_quota_snapshots", side_effect=RuntimeError("boom")
        ):
            tm._attach_quota(result, [], degraded)
        self.assertEqual(degraded, ["quota_calibration"])
        self.assertNotIn("quota_calibration", result)


class HealthStatus(unittest.TestCase):
    def test_levels(self):
        kw = dict(total_context=1000, urgent_tokens=160000, bloat_threshold=250000, alerts=[], anomalies=[], ruler_risk="low")
        self.assertEqual(tm._health_status(**kw), "healthy")
        self.assertEqual(tm._health_status(**{**kw, "alerts": ["x"]}), "degraded")
        self.assertEqual(tm._health_status(**{**kw, "ruler_risk": "high"}), "degraded")
        self.assertEqual(tm._health_status(**{**kw, "anomalies": ["tool_thrashing"]}), "critical")
        self.assertEqual(tm._health_status(**{**kw, "total_context": 160000}), "critical")


class BurnRate(unittest.TestCase):
    def test_too_few_turns_is_neutral(self):
        self.assertEqual(tm._burn_rate([], 0.0), (0.0, 0.0, 1.0))


class StatuslinePartial(unittest.TestCase):
    base = {"found": True, "has_planner_data": True, "total_context_tokens": 50000, "compaction_ceiling": 200000}

    def test_marker_only_when_degraded(self):
        for style in ("pill", "bar", "compact"):
            self.assertNotIn("partial", tm.format_statusline(self.base, style))
            self.assertIn("partial", tm.format_statusline({**self.base, "degraded": ["session_totals"]}, style))


if __name__ == "__main__":
    unittest.main()
