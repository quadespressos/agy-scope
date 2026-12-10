import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import latency_breakdown as lb  # noqa: E402

CAP = (
    "API error (attempt {n}): transport error (Unavailable, HTTP 503): "
    "No capacity available for model gemini-4-carbon-medium on the server"
)


def node(i, typ, ts, **kw):
    return {"step_index": i, "type": typ, "created_at": ts, **kw}


class LatencyTests(unittest.TestCase):
    def test_breakdown_and_errors(self):
        nodes = [
            node(0, "PLANNER_RESPONSE", "2026-12-03T10:00:00Z"),
            node(1, "ERROR_MESSAGE", "2026-12-03T10:00:30Z", error=CAP.format(n=1)),
            node(2, "ERROR_MESSAGE", "2026-12-03T10:01:30Z", error=CAP.format(n=2)),
            node(3, "GENERIC", "2026-12-03T10:02:30Z"),
            node(4, "PLANNER_RESPONSE", "2026-12-03T10:02:40Z"),
        ]
        r = lb.analyze_latency(nodes)
        self.assertEqual(r["wall_s"], 160)
        self.assertEqual(r["seconds_by_category"]["error_retry"], 120)
        self.assertEqual(r["capacity_errors_by_model"]["gemini-4-carbon-medium"], 2)
        self.assertEqual(len(r["long_gaps"]), 2)
        self.assertIn("error_retry", lb.format_report(r))

    def test_capacity_warning_threshold(self):
        base = 1_796_300_000.0
        from datetime import datetime, timezone

        def iso(off):
            return datetime.fromtimestamp(base + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        nodes = [node(i, "ERROR_MESSAGE", iso(i), error=CAP.format(n=i)) for i in range(3)]
        self.assertIsNone(lb.capacity_warning(nodes[:2], now=base + 10))
        msg = lb.capacity_warning(nodes, now=base + 10)
        self.assertIn("gemini-4-carbon-medium", msg)
        self.assertIsNone(lb.capacity_warning(nodes, now=base + 5000))

    def test_slow_tool_calls(self):
        nodes = [
            node(0, "GENERIC", "2026-12-03T10:00:00Z"),
            node(1, "PLANNER_RESPONSE", "2026-12-03T10:03:00Z"),
        ]
        self.assertEqual(lb.slow_tool_calls(nodes), [{"step": 0, "seconds": 180}])

    def test_bad_input(self):
        self.assertEqual(lb.load_nodes("/nonexistent/x.jsonl"), [])
        self.assertEqual(lb.analyze_latency([{"type": "GENERIC"}])["wall_s"], 0)


if __name__ == "__main__":
    unittest.main()
