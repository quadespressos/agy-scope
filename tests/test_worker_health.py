import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fanout_detectors as fd  # noqa: E402
import worker_health as wh  # noqa: E402

BASE = 1_796_300_000.0


def iso(off):
    return datetime.fromtimestamp(BASE + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_transcript(brain: Path, wid: str, nodes):
    d = brain / wid / ".system_generated" / "logs"
    d.mkdir(parents=True)
    (d / "transcript.jsonl").write_text("\n".join(json.dumps(n) for n in nodes), encoding="utf-8")
    return d / "transcript.jsonl"


class WorkerHealthTests(unittest.TestCase):
    def test_stalled_and_trivial(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            p = write_transcript(brain, "aaaaaaaa-0000-0000-0000-000000000000", [{"type": "GENERIC", "created_at": iso(0)}])
            mtime = p.stat().st_mtime
            self.assertIsNone(wh.stalled_workers(brain, ["aaaaaaaa-0000-0000-0000-000000000000"], now=mtime + 30))
            self.assertIn("Stalled worker", wh.stalled_workers(brain, ["aaaaaaaa-0000-0000-0000-000000000000"], now=mtime + 300))
            self.assertIsNone(wh.stalled_workers(brain, ["aaaaaaaa-0000-0000-0000-000000000000"], now=mtime + 99999))
            for n in ("b1", "b2"):
                write_transcript(
                    brain,
                    f"{n}000000-0000-0000-0000-000000000000",
                    [{"type": "PLANNER_RESPONSE", "created_at": iso(i * 10), "tool_calls": [{"name": "read_file"}]} for i in range(4)],
                )
            ids = [f"{n}000000-0000-0000-0000-000000000000" for n in ("b1", "b2")]
            self.assertIn("Trivial workers: 2", wh.trivial_workers(brain, ids))

    def test_finished_workers_not_stalled(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            wid = "dddddddd-0000-0000-0000-000000000000"
            p = write_transcript(
                brain, wid,
                [
                    {"type": "PLANNER_RESPONSE", "created_at": iso(0), "tool_calls": [{"name": "read_file"}]},
                    {"type": "PLANNER_RESPONSE", "created_at": iso(5), "tool_calls": [{"name": "send_message"}]},
                    {"type": "PLANNER_RESPONSE", "created_at": iso(6), "content": "done"},
                ],
            )
            m = p.stat().st_mtime
            self.assertIsNone(wh.stalled_workers(brain, [wid], now=m + 540))
            wid2 = "eeeeeeee-0000-0000-0000-000000000000"
            write_transcript(brain, wid2, [{"type": "PLANNER_RESPONSE", "created_at": iso(0), "tool_calls": [{"name": "read_file"}]}])
            m2 = (brain / wid2 / ".system_generated" / "logs" / "transcript.jsonl").stat().st_mtime
            self.assertIn("Stalled worker", wh.stalled_workers(brain, [wid2], now=m2 + 540))
            self.assertIsNone(wh.stalled_workers(brain, [wid2], now=m2 + 540, reported={wid2}))

    def test_read_only_research_not_trivial(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            ids = []
            for n in ("f1", "f2"):
                wid = f"{n}000000-0000-0000-0000-000000000000"
                ids.append(wid)
                write_transcript(
                    brain, wid,
                    [{"type": "PLANNER_RESPONSE", "created_at": iso(i * 10), "tool_calls": [{"name": "read_file"}]} for i in range(3)]
                    + [{"type": "PLANNER_RESPONSE", "created_at": iso(40), "tool_calls": [{"name": "send_message"}]}],
                )
            self.assertIsNone(wh.trivial_workers(brain, ids))
            self.assertIsNone(wh.trivial_workers(brain, ids[:1]))

    def test_idle_budget(self):
        launches = [{"ts": BASE, "step": 1, "count": 3}]
        msgs = [(BASE + 800, "w1"), (BASE + 850, "w2")]
        self.assertIn("Idle budget", wh.idle_budget({"launch_nodes": launches, "worker_msgs": msgs}))
        self.assertIsNone(wh.idle_budget({"launch_nodes": launches, "worker_msgs": [(BASE + 20, "w1")]}))
        self.assertIsNone(wh.idle_budget({"launch_nodes": [], "worker_msgs": []}))

    def test_rates_and_recommendation(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            nodes = [{"type": "PLANNER_RESPONSE", "model": "m-good", "created_at": iso(i)} for i in range(120)]
            nodes += [{"type": "PLANNER_RESPONSE", "model": "m-bad", "created_at": iso(i)} for i in range(120)]
            nodes += [
                {
                    "type": "ERROR_MESSAGE",
                    "created_at": iso(i),
                    "error": "HTTP 503: No capacity available for model m-bad on the server",
                }
                for i in range(12)
            ]
            write_transcript(home / "brain", "cccccccc-0000-0000-0000-000000000000", nodes)
            rates = wh.compute_model_error_rates(home / "brain")
            self.assertEqual(rates["m-bad"]["per100"], 10.0)
            self.assertEqual(rates["m-good"]["per100"], 0.0)
            self.assertTrue(wh.recommend_model(rates).startswith("m-good"))
            self.assertTrue(wh.recommend_model(rates, avoid="m-good").startswith("m-bad"))
            _, stale = wh.load_rates(home)
            self.assertTrue(stale)
            wh.save_rates(home, rates)
            loaded, stale = wh.load_rates(home)
            self.assertFalse(stale)
            self.assertEqual(loaded["m-bad"]["steps"], 120)

    def test_loop_thrash_workers(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            wid = "dddddddd-0000-0000-0000-000000000000"
            nodes = [
                {"type": "PLANNER_RESPONSE", "created_at": iso(i), "tool_calls": [{"name": "edit_file"}, {"name": "run_command"}]}
                for i in range(13)
            ]
            write_transcript(brain, wid, nodes)
            msg = wh.loop_thrash_workers(brain, [wid])
            self.assertIsNotNone(msg)
            self.assertIn("Loop thrash", msg)
            self.assertIsNone(wh.loop_thrash_workers(brain, [wid], reported={wid}))

    def test_swarm_report_tools_camelcase_and_preload(self):
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td)
            w_post = "11111111-0000-0000-0000-000000000000"
            w_wait = "22222222-0000-0000-0000-000000000000"
            w_stalled_swarm = "33333333-0000-0000-0000-000000000000"
            p1 = write_transcript(
                brain,
                w_post,
                [
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(0), "toolCalls": [{"name": "read_file"}]},
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(5), "toolCalls": [{"name": "read_file"}]},
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(10), "toolCalls": [{"name": "post_message"}]},
                ],
            )
            p2 = write_transcript(
                brain,
                w_wait,
                [
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(0), "toolCalls": [{"name": "read_file"}]},
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(5), "toolCalls": [{"name": "read_file"}]},
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(10), "toolCalls": [{"name": "swarm_wait"}]},
                ],
            )
            p3 = write_transcript(
                brain,
                w_stalled_swarm,
                [
                    {"type": "USER_INPUT", "createdAt": iso(0), "content": "<swarm_worker>work</swarm_worker>"},
                    {"type": "PLANNER_RESPONSE", "createdAt": iso(5), "toolCalls": [{"name": "read_board"}]},
                ],
            )
            preloaded = wh.preload_worker_nodes(brain, [w_post, w_wait, w_stalled_swarm])
            self.assertTrue(wh.worker_finished(preloaded[w_post]))
            self.assertTrue(wh.worker_finished(preloaded[w_wait]))
            self.assertTrue(wh._delivered_report(preloaded[w_post]))
            self.assertTrue(wh._delivered_report(preloaded[w_wait]))
            self.assertIsNone(wh.trivial_workers(brain, [w_post, w_wait], worker_nodes=preloaded))
            self.assertIsNone(wh.stalled_workers(brain, [w_post, w_wait], now=p1.stat().st_mtime + 300, worker_nodes=preloaded))
            stalled_msg = wh.stalled_workers(
                brain, [w_stalled_swarm], now=p3.stat().st_mtime + 300, worker_nodes=preloaded
            )
            self.assertIsNotNone(stalled_msg)
            self.assertIn("swarm/read_board", stalled_msg)
            self.assertFalse((brain.parent / "agy_scope_model_error_rates.tmp").exists())
            wh.save_rates(brain, {"m": {"steps": 1, "errors": 0, "per100": 0.0}})
            self.assertFalse((brain / "agy_scope_model_error_rates.tmp").exists())


if __name__ == "__main__":
    unittest.main()
