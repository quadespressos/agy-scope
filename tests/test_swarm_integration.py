"""Regression tests for cross-module fixes applied while integrating the Dec 15 swarm changes."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import hook_runner as hr  # noqa: E402
import quota_collector as qc  # noqa: E402
import telemetry_learner as tl  # noqa: E402
from unittest import mock  # noqa: E402

PARENT = "11111111-1111-4111-8111-111111111111"
CHILD = "22222222-2222-4222-8222-222222222222"
OTHER = "33333333-3333-4333-8333-333333333333"


class WorkerIdsSkipParentSender(unittest.TestCase):
    """A subagent's "[Message] sender=<parent>" must not make the parent look like its worker."""

    def test_parent_sender_excluded_but_child_sender_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            brain = Path(tmp) / "brain"
            child_logs = brain / CHILD / ".system_generated" / "logs"
            child_logs.mkdir(parents=True)
            transcript = child_logs / "transcript.jsonl"
            transcript.write_text("", encoding="utf-8")
            spawned = brain / PARENT / ".system_generated" / "subagents"
            spawned.mkdir(parents=True)
            (spawned / f"{CHILD}.json").write_text("{}", encoding="utf-8")

            nodes = [
                {"type": "SYSTEM_MESSAGE", "content": f"[Message] sender={PARENT} please run invoke_subagent"},
                {"type": "SYSTEM_MESSAGE", "content": f"[Message] sender={OTHER} done via invoke_subagent"},
            ]
            ids = hr._extract_subagent_ids_from_nodes(nodes, conversation_id=CHILD, transcript_path=transcript)
            self.assertNotIn(PARENT, ids)
            self.assertIn(OTHER, ids)
            # Without a transcript path the legacy behaviour is unchanged.
            legacy = hr._extract_subagent_ids_from_nodes(nodes, conversation_id=CHILD)
            self.assertIn(PARENT, legacy)


class ToolStreakIsAtomic(unittest.TestCase):
    """Parallel PreToolUse calls with the same signature must each get a distinct streak count."""

    def test_parallel_streak_increments_are_not_lost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "stats.db"
            tl.record_and_check_tool_streak("conv", "sig", db_path=db)
            results: list[int] = []
            errors: list[BaseException] = []

            def worker() -> None:
                try:
                    results.append(tl.record_and_check_tool_streak("conv", "sig", db_path=db))
                except (sqlite3.Error, OSError) as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertEqual(sorted(results), list(range(2, 10)))


class PidProbeNeverSignalsOnWindows(unittest.TestCase):
    """On Windows os.kill(pid, 0) sends CTRL_C_EVENT; the probe must never call os.kill there."""

    def test_windows_path_does_not_call_os_kill(self) -> None:
        with mock.patch.object(qc.os, "name", "nt"), mock.patch.object(qc.os, "kill") as kill, mock.patch.object(
            qc, "_win_pid_exists", return_value=True
        ) as probe:
            self.assertTrue(qc._is_pid_alive(1234))
        kill.assert_not_called()
        probe.assert_called_once_with(1234)

    def test_posix_probe(self) -> None:
        import os

        self.assertTrue(qc.pid_exists(os.getpid()))
        self.assertFalse(qc.pid_exists(0))


class DashboardEtagNeverOutrunsData(unittest.TestCase):
    """A turn appended while the dashboard builds must not be hidden behind an "unchanged" etag."""

    def test_append_during_build_is_seen_on_next_poll(self) -> None:
        import json
        import os
        import uuid

        import mcp_server as ms
        import transcript_metrics as tm

        cid = str(uuid.uuid4())
        logs = Path(os.environ["ANTIGRAVITY_HOME"]) / "brain" / cid / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        tp = logs / "transcript.jsonl"

        def node(i: int, inp: int) -> str:
            return json.dumps({
                "type": "PLANNER_RESPONSE", "step_index": i, "model": "gemini-3-pro", "input_tokens": inp,
                "cache_read_tokens": 0, "output_tokens": 10, "created_at": f"2026-12-15T00:00:0{i}Z",
            }) + "\n"

        tp.write_text(node(1, 1000), encoding="utf-8")
        orig = tm.analyze_transcript

        def racing(*a, **k):
            res = orig(*a, **k)
            with tp.open("a", encoding="utf-8") as fh:
                fh.write(node(2, 50000))
            return res

        with mock.patch.object(tm, "analyze_transcript", racing):
            first = ms._build_dashboard_payload({"conversation_id": cid})
        second = ms._build_dashboard_payload({"conversation_id": cid, "etag": first["etag"]})
        self.assertFalse(second.get("unchanged"))
        self.assertEqual(second["metrics"].get("total_context_tokens"), 50000)


if __name__ == "__main__":
    unittest.main()
