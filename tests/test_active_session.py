from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import transcript_metrics as tm  # noqa: E402

CID_A = "aaaaaaaa-0000-0000-0000-000000000001"
CID_B = "bbbbbbbb-0000-0000-0000-000000000002"
CID_SUB = "cccccccc-0000-0000-0000-000000000003"


def _mk(home: Path, cid: str, rows: list[dict]) -> Path:
    d = home / "brain" / cid / ".system_generated" / "logs"
    d.mkdir(parents=True)
    tp = d / "transcript.jsonl"
    tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return tp


def _user(ts: str) -> dict:
    return {"source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": ts, "content": "hi"}


class ActiveSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.home = Path(self._td.name)
        self._orig = tm.candidate_antigravity_homes
        tm.candidate_antigravity_homes = lambda: [self.home]
        tm._USER_TS_CACHE.clear()
        tm._SUBAGENT_CACHE.clear()

    def tearDown(self) -> None:
        tm.candidate_antigravity_homes = self._orig
        self._td.cleanup()

    def test_last_user_step_ts_tail_and_cache(self) -> None:
        rows = [_user("2026-01-01T00:00:00Z")] + [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-01-02T00:00:00Z", "content": "x" * 2000}
            for _ in range(300)
        ]
        tp = _mk(self.home, CID_A, rows)
        expect = tm._parse_iso_ts("2026-01-01T00:00:00Z")
        self.assertEqual(tm.last_user_step_ts(tp), expect)  # beyond first tail window
        self.assertIn(str(tp), tm._USER_TS_CACHE)
        with tp.open("a") as fh:
            fh.write(json.dumps(_user("2026-03-01T00:00:00Z")) + "\n")
        self.assertEqual(tm.last_user_step_ts(tp), tm._parse_iso_ts("2026-03-01T00:00:00Z"))

    def test_follow_latest_prefers_user_step_over_busy_and_subagent(self) -> None:
        _mk(self.home, CID_A, [_user("2026-01-01T00:00:00Z")])
        _mk(self.home, CID_B, [_user("2026-02-01T00:00:00Z")])
        # subagent: most recent mtime and later user-like timestamps
        _mk(
            self.home,
            CID_SUB,
            [
                {"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "[Message] sender=x", "created_at": "2026-05-01T00:00:00Z"},
                {"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-05-01T00:00:01Z"},
            ],
        )
        # busy conversation A: touch after B
        with (self.home / "brain" / CID_A / ".system_generated/logs/transcript.jsonl").open("a") as fh:
            fh.write(json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-06-01T00:00:00Z"}) + "\n")
        recent = tm.list_recent_conversations(limit=5)
        self.assertEqual(recent[0]["conversation_id"], CID_B)
        self.assertEqual(recent[-1]["conversation_id"], CID_SUB)
        self.assertEqual(tm.get_active_session()["conversation_id"], CID_B)

    def test_record_skips_subagent_and_keys_by_workspace(self) -> None:
        tp_sub = _mk(
            self.home,
            CID_SUB,
            [{"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "content": "[Message] hi"}],
        )
        tm.record_active_session(CID_SUB, workspace_path="/ws1", transcript_path=str(tp_sub))
        f = self.home / "agy_scope_active_session.json"
        self.assertFalse(f.exists())
        tm.record_active_session(CID_A, workspace_path="/ws1")
        tm.record_active_session(CID_B, workspace_path="/ws2")
        data = json.loads(f.read_text())
        self.assertEqual(data["conversation_id"], CID_B)  # legacy key
        self.assertEqual(data["by_workspace"]["/ws1"]["conversation_id"], CID_A)
        self.assertEqual(tm._read_active_session_file("/ws1")["conversation_id"], CID_A)
        self.assertEqual(tm._read_active_session_file()["conversation_id"], CID_B)

    def test_get_active_session_falls_back_to_file(self) -> None:
        tm.record_active_session("conv-legacy", workspace_path="/ws")
        self.assertEqual(tm.get_active_session()["conversation_id"], "conv-legacy")


if __name__ == "__main__":
    unittest.main()
