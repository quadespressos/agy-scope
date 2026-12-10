import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fanout_detectors as fd  # noqa: E402
import latency_breakdown as lb  # noqa: E402

BASE = 1_796_300_000.0


def iso(off):
    return datetime.fromtimestamp(BASE + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def launch(i, off, n=1, kind="invoke_subagent", action=None):
    tcs = []
    for _ in range(n):
        args = {"action": f'"{action}"'} if action else {"Prompt": '"x"'}
        tcs.append({"name": kind, "args": args})
    return {"step_index": i, "type": "PLANNER_RESPONSE", "created_at": iso(off), "tool_calls": tcs}


def msg(i, off, sender):
    return {
        "step_index": i,
        "type": "SYSTEM_MESSAGE",
        "created_at": iso(off),
        "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp=x sender={sender} priority=HIGH content=done",
    }


def sid(n):
    return f"{n:08x}-0000-0000-0000-000000000000"


class FanoutTests(unittest.TestCase):
    def test_serial_fanout(self):
        nodes = [launch(8, 0), msg(11, 300, sid(1)), launch(17, 400), msg(20, 700, sid(2)), launch(25, 800)]
        out = fd.fanout_alerts(nodes, now=BASE + 5000)
        self.assertTrue(any(a.startswith("Fan-out:") for a in out), out)

    def test_parallel_launch_not_serial(self):
        nodes = [launch(8, 0, n=5), msg(11, 100, sid(1))]
        out = fd.fanout_alerts(nodes, now=BASE + 5000)
        self.assertFalse(any(a.startswith("Fan-out:") for a in out))

    def test_straggler_outstanding(self):
        nodes = [launch(1, 0, n=4), msg(2, 120, sid(1)), msg(3, 150, sid(2)), msg(4, 180, sid(3))]
        out = fd.fanout_alerts(nodes, now=BASE + 1500)
        self.assertTrue(any(a.startswith("Straggler:") for a in out), out)
        self.assertFalse(any(a.startswith("Straggler:") for a in fd.fanout_alerts(nodes, now=BASE + 400)))

    def test_straggler_finished(self):
        nodes = [launch(1, 0, n=3), msg(2, 100, sid(1)), msg(3, 130, sid(2)), msg(4, 2000, sid(3))]
        out = fd.fanout_alerts(nodes, now=BASE + 2500)
        self.assertTrue(any("slowest worker took" in a for a in out), out)

    def test_capacity_under_fanout(self):
        err = "API error (attempt 1): HTTP 503: No capacity available for model gemini-4-carbon-medium"
        nodes = [launch(1, 0, n=3)] + [
            {"step_index": 10 + i, "type": "ERROR_MESSAGE", "created_at": iso(30 + i), "error": err} for i in range(3)
        ]
        out = fd.fanout_alerts(nodes, now=BASE + 200)
        self.assertTrue(any(a.startswith("Capacity fan-out:") for a in out), out)
        self.assertFalse(any(a.startswith("Capacity fan-out:") for a in fd.fanout_alerts(nodes, now=BASE + 5000)))

    def test_churn(self):
        nodes = [
            launch(1, 0, kind="swarm", action="add"),
            launch(2, 60, kind="swarm", action="kill"),
            launch(3, 120, kind="swarm", action="add"),
            launch(4, 180, kind="swarm", action="kill"),
        ]
        out = fd.fanout_alerts(nodes, now=BASE + 300)
        self.assertTrue(any(a.startswith("Churn:") for a in out), out)

    def test_empty(self):
        self.assertEqual(fd.fanout_alerts([]), [])

    def test_camelcase_and_user_input_worker_messages(self):
        nodes = [
            {
                "stepIndex": 1,
                "type": "PLANNER_RESPONSE",
                "createdAt": iso(0),
                "toolCalls": [{"name": "swarm", "arguments": {"action": '"add"'}} for _ in range(3)],
            },
            {
                "stepIndex": 2,
                "type": "USER_INPUT",
                "createdAt": iso(100),
                "content": f"[Message] timestamp=x sender={sid(1)} priority=HIGH content=done",
            },
            {
                "stepIndex": 3,
                "type": "USER_EXPLICIT",
                "createdAt": iso(120),
                "content": f"[Message] timestamp=x sender={sid(2)} priority=HIGH content=done",
            },
        ]
        events = fd.extract_events(nodes)
        self.assertEqual(len(events["launch_nodes"]), 1)
        self.assertEqual(events["launch_nodes"][0]["count"], 3)
        self.assertEqual(events["launch_nodes"][0]["step"], 1)
        self.assertEqual(len(events["worker_msgs"]), 2)
        out = fd.fanout_alerts(nodes, now=BASE + 2000, events=events)
        self.assertTrue(any(a.startswith("Straggler:") for a in out), out)


class NetworkRiskTests(unittest.TestCase):
    def test_flags_untimed_network(self):
        self.assertIn("curl", lb.network_hang_risk("curl -s https://example.com | head"))
        self.assertIn("ip -6 route", lb.network_hang_risk("cat /etc/wsl.conf; ip -6 route"))
        self.assertIsNotNone(lb.network_hang_risk("pip download foo"))

    def test_ok_when_bounded(self):
        self.assertIsNone(lb.network_hang_risk("timeout 30 curl -s https://x"))
        self.assertIsNone(lb.network_hang_risk("curl -m 10 https://x"))
        self.assertIsNone(lb.network_hang_risk("ping -c 3 1.1.1.1"))
        self.assertIsNone(lb.network_hang_risk("curl https://x", is_daemon=True))
        self.assertIsNone(lb.network_hang_risk("ls -la && rg foo"))


if __name__ == "__main__":
    unittest.main()
