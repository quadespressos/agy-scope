import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import telemetry_learner as tl
import transcript_metrics as tm


class IncrementalPrefixTailTests(unittest.TestCase):
    def test_append_only_tail_and_partial_line_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "stats.db"
            tx = root / "conv1" / ".system_generated" / "logs" / "transcript.jsonl"
            tx.parent.mkdir(parents=True, exist_ok=True)

            line1 = json.dumps({
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 10000,
                "cache_read_tokens": 5000,
                "output_tokens": 500,
            }) + "\n"
            tx.write_text(line1, encoding="utf-8")

            tot1, off1 = tm._scan_transcript_totals_range(tx, start_offset=0, seed_totals=None, fallback_model="gemini-4-hydrogen-medium")
            self.assertEqual(off1, len(line1.encode("utf-8")))
            self.assertEqual(tot1["total_inp"], 10000)
            self.assertEqual(tot1["total_cached"], 5000)

            tl.save_cached_session_totals("conv1", off1, tx.stat().st_mtime_ns, tot1, db_path=db_path)
            loaded = tl.get_session_prefix_state("conv1", db_path=db_path)
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["file_size"], off1)

            # Append a complete line AND a partial trailing line without '\n'
            line2 = json.dumps({
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-hydrogen-medium",
                "input_tokens": 2000,
                "cache_read_tokens": 10000,
                "output_tokens": 200,
            }) + "\n"
            partial = '{"type": "PLANNER_RESPONSE", "input_tokens": 999'
            with tx.open("a", encoding="utf-8") as fh:
                fh.write(line2 + partial)

            tot2, off2 = tm._scan_transcript_totals_range(
                tx,
                start_offset=loaded["file_size"],
                seed_totals=loaded,
                fallback_model="gemini-4-hydrogen-medium",
            )
            self.assertEqual(off2, off1 + len(line2.encode("utf-8")))
            self.assertEqual(tot2["total_inp"], 12000)
            self.assertEqual(tot2["total_cached"], 15000)

            # Finish the partial line and scan from off2
            rest = ', "cache_read_tokens": 0, "output_tokens": 100}\n'
            with tx.open("a", encoding="utf-8") as fh:
                fh.write(rest)
            tot3, off3 = tm._scan_transcript_totals_range(
                tx,
                start_offset=off2,
                seed_totals=tot2,
                fallback_model="gemini-4-hydrogen-medium",
            )
            self.assertEqual(off3, tx.stat().st_size)
            self.assertEqual(tot3["total_inp"], 12999)
            self.assertEqual(tot3["total_cached"], 15000)

    def _planner_line(self, inp: int, cached: int, out: int = 100) -> str:
        return json.dumps({
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-hydrogen-medium",
            "created_at": "2026-12-04T10:00:00Z",
            "input_tokens": inp,
            "cache_read_tokens": cached,
            "output_tokens": out,
        }) + "\n"

    def _analyze_totals(self, tx: Path, db_path: Path) -> tuple[int, int]:
        res = tm.analyze_transcript(tx, db_path=db_path, max_nodes=3, include_quota=False)
        self.assertTrue(res["found"])
        full, _ = tm._scan_transcript_totals_range(tx, start_offset=0, seed_totals=None, fallback_model="gemini-4-hydrogen-medium")
        self.assertAlmostEqual(res["session_cost_usd"], full["session_cost_usd"], places=5)
        return full["total_inp"], full["total_cached"]

    def test_resume_survives_append_but_not_in_place_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "stats.db"
            tx = root / "conv-rw" / ".system_generated" / "logs" / "transcript.jsonl"
            tx.parent.mkdir(parents=True, exist_ok=True)

            tx.write_text("".join(self._planner_line(1000 + i, 500) for i in range(10)), encoding="utf-8")
            self._analyze_totals(tx, db_path)
            state = tl.get_session_prefix_state("conv-rw", db_path=db_path)
            assert state is not None
            self.assertNotEqual(state["tail_hash"], "")
            self.assertEqual(state["inode"], tx.stat().st_ino)

            # Append: incremental resume must match a fresh full scan.
            with tx.open("a", encoding="utf-8") as fh:
                fh.write("".join(self._planner_line(2000 + i, 900) for i in range(4)))
            inp, _ = self._analyze_totals(tx, db_path)
            self.assertEqual(inp, sum(1000 + i for i in range(10)) + sum(2000 + i for i in range(4)))

            # Rewrite in place (same inode) with different, larger content: stale offset must be rejected.
            with tx.open("r+", encoding="utf-8") as fh:
                fh.write("".join(self._planner_line(7000 + i, 100) for i in range(40)))
                fh.truncate()
            inp, _ = self._analyze_totals(tx, db_path)
            self.assertEqual(inp, sum(7000 + i for i in range(40)))

    def test_legacy_row_without_fingerprint_rescans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "stats.db"
            tx = root / "conv-legacy" / ".system_generated" / "logs" / "transcript.jsonl"
            tx.parent.mkdir(parents=True, exist_ok=True)
            tx.write_text("".join(self._planner_line(1000, 0) for _ in range(6)), encoding="utf-8")
            bogus = {"session_cost_usd": 99.0, "session_savings_usd": 0.0, "session_cold_penalty_usd": 0.0,
                     "total_inp": 999999, "total_cached": 0, "compaction_count": 0}
            tl.save_cached_session_totals("conv-legacy", 10, tx.stat().st_mtime_ns - 1, bogus, db_path=db_path)
            inp, _ = self._analyze_totals(tx, db_path)
            self.assertEqual(inp, 6000)

    def test_reexports_work(self) -> None:
        cost, savings, tier = tm.estimate_turn_cost("gemini-4-hydrogen-medium", 1000, 9000, 100)
        self.assertGreater(cost, 0.0)
        self.assertGreater(savings, 0.0)
        self.assertIn("Hydrogen", tier)
        res = tm.audit_rule_bloat(None)
        self.assertIn("total_chars", res)


if __name__ == "__main__":
    unittest.main()
