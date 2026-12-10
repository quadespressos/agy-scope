"""Regression tests for metric accuracy fixes (cache %, milestones, compaction dedupe, burn rate, pricing,
timestamps, quota weighting, cold penalty, turn_count)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import latency_breakdown as lb  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import quota_collector as qc  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402

_NO_HOMES = lambda: []  # noqa: E731


def _write_session(root: Path, conv_id: str, n_turns: int, *, out_tok: int = 10_000) -> Path:
    path = root / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "USER_INPUT", "content": "<USER_REQUEST>hi</USER_REQUEST>", "created_at": "2026-12-01T00:00:00Z"}) + "\n")
        for i in range(n_turns):
            fh.write(
                json.dumps(
                    {
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 95_000,
                        "output_tokens": out_tok,
                        "created_at": f"2026-12-01T{i // 360:02d}:{(i // 6) % 60:02d}:{(i % 6) * 10:02d}Z",
                    }
                )
                + "\n"
            )
    return path


class EffectiveCacheConsistencyTests(unittest.TestCase):
    def test_short_and_truncated_sessions_use_the_same_formula(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, db = Path(td), Path(td) / "t.db"
            short = tm.analyze_transcript(
                transcript_path=_write_session(root, "short", 50), db_path=db, include_subagents=False, include_quota=False
            )
            long = tm.analyze_transcript(
                transcript_path=_write_session(root, "long", 200), db_path=db, include_subagents=False, include_quota=False
            )
            self.assertAlmostEqual(short["effective_cache_hit_pct"], 90.25, delta=0.06)
            self.assertAlmostEqual(long["effective_cache_hit_pct"], short["effective_cache_hit_pct"], delta=0.11)
            self.assertFalse(any("Effective cache efficiency" in a for a in long["alerts"]))

    def test_turn_count_reports_session_total_when_tail_truncated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = tm.analyze_transcript(
                transcript_path=_write_session(Path(td), "conv", 200),
                db_path=Path(td) / "t.db",
                include_subagents=False,
                include_quota=False,
            )
            self.assertEqual(res["turn_count"], 200)

    def test_stale_session_cache_row_is_rebuilt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            path = _write_session(Path(td), "conv", 200)
            st = path.stat()
            # Pre-upgrade row: right size/mtime but no input-cost/turn-count columns filled in.
            tl.save_cached_session_totals(
                "conv",
                st.st_size,
                st.st_mtime_ns,
                {"session_cost_usd": 1.0, "session_savings_usd": 1.0, "session_cold_penalty_usd": 0.0,
                 "total_inp": 1, "total_cached": 1, "compaction_count": 0},
                db_path=db,
            )
            with tl._open_conn(db) as conn:
                conn.execute("UPDATE session_prefix_cache SET totals_version = 0")
                conn.commit()
            res = tm.analyze_transcript(transcript_path=path, db_path=db, include_subagents=False, include_quota=False)
            self.assertEqual(res["turn_count"], 200)
            self.assertGreater(res["effective_cache_hit_pct"], 85.0)


class MilestoneTests(unittest.TestCase):
    def test_warn_milestone_reachable_on_512k_ceiling(self) -> None:
        t = tm.thresholds_for_ceiling(512_000)
        self.assertLess(t.eof_tokens, t.warn_tokens)
        at_eof = tl.milestone_flags(150_000, warn_tokens=t.warn_tokens, eof_tokens=t.eof_tokens, urgent_tokens=t.urgent_tokens)
        self.assertEqual(at_eof, {"show_120k": False, "show_140k": True})
        at_warn = tl.milestone_flags(
            t.warn_tokens + 1_000, warn_tokens=t.warn_tokens, eof_tokens=t.eof_tokens,
            urgent_tokens=t.urgent_tokens, warned_eof=True,
        )
        self.assertEqual(at_warn, {"show_120k": True, "show_140k": False})

    def test_cooldown_path_fires_each_milestone_once_on_1m_ceiling(self) -> None:
        t = tm.thresholds_for_ceiling(1_048_576)
        kw = {"warn_tokens": t.warn_tokens, "eof_tokens": t.eof_tokens, "urgent_tokens": t.urgent_tokens}
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            self.assertEqual(tl.check_and_mark_milestones("c", 150_000, db_path=db, **kw), {"show_120k": False, "show_140k": True})
            self.assertEqual(tl.check_and_mark_milestones("c", 300_000, db_path=db, **kw), {"show_120k": False, "show_140k": False})
            self.assertEqual(tl.check_and_mark_milestones("c", t.warn_tokens + 5, db_path=db, **kw), {"show_120k": True, "show_140k": False})
            self.assertEqual(tl.check_and_mark_milestones("c", t.warn_tokens + 9, db_path=db, **kw), {"show_120k": False, "show_140k": False})

    def test_200k_behaviour_unchanged(self) -> None:
        t = tm.thresholds_for_ceiling(200_000)
        kw = {"warn_tokens": t.warn_tokens, "eof_tokens": t.eof_tokens, "urgent_tokens": t.urgent_tokens}
        self.assertEqual(tl.milestone_flags(125_000, **kw), {"show_120k": True, "show_140k": False})
        self.assertEqual(tl.milestone_flags(145_000, **kw), {"show_120k": False, "show_140k": True})
        self.assertEqual(tl.milestone_flags(165_000, **kw), {"show_120k": False, "show_140k": False})


class CompactionDedupeTests(unittest.TestCase):
    def test_same_compaction_reported_repeatedly_counts_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            for _ in range(3):
                tl.record_model_ceiling_observation("gemini-4-hydrogen", 150_000, pre_compaction_tokens=600_000, db_path=db)
            guides = tl.get_compaction_guides("gemini-4-hydrogen", 512_000, db_path=db)
            self.assertEqual(guides["compaction_samples"], 1)
            self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen", 512_000, db_path=db), 512_000)

    def test_dedupe_by_conversation_and_compaction_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            for key in ("step_index:10", "step_index:10", "step_index:90"):
                tl.record_model_ceiling_observation(
                    "gemini-4-hydrogen", 150_000, pre_compaction_tokens=600_000,
                    conversation_id="conv", compaction_key=key, db_path=db,
                )
            self.assertEqual(tl.get_compaction_guides("gemini-4-hydrogen", 512_000, db_path=db)["compaction_samples"], 2)
            self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen", 512_000, db_path=db), 600_000)

    def test_single_spike_does_not_raise_ceiling_and_env_is_authoritative(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            tl.record_model_ceiling_observation("gemini-4-hydrogen", 700_000, db_path=db)
            tl.record_model_ceiling_observation("gemini-4-hydrogen", 700_000, db_path=db)
            self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen", 512_000, db_path=db), 512_000)
            tl.record_model_ceiling_observation("gemini-4-hydrogen", 650_000, db_path=db)
            self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen", 512_000, db_path=db), 650_000)
            with mock.patch.dict(os.environ, {"AGY_COMPACTION_CEILING": "400000"}):
                self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen", 400_000, db_path=db), 400_000)


class BurnRateTests(unittest.TestCase):
    def test_burn_rate_excludes_first_turn(self) -> None:
        turns = [
            {"created_at": "2026-12-01T00:00:00Z", "input_tokens": 100, "output_tokens": 0, "cost_usd": 1.0, "cache_hit_pct": 0},
            {"created_at": "2026-12-01T00:01:00Z", "input_tokens": 100, "output_tokens": 0, "cost_usd": 1.0, "cache_hit_pct": 0},
        ]
        tokens_per_min, cost_per_hour, _ = tm._burn_rate(turns, 1.0)
        self.assertEqual(cost_per_hour, 60.0)
        self.assertEqual(tokens_per_min, 100.0)


class PricingTests(unittest.TestCase):
    def test_claude_tiers_by_parsed_version(self) -> None:
        cases = {
            "claude-opus-4-5": (5.00, 25.00),
            "claude-opus-4-7": (5.00, 25.00),
            "claude-opus-5": (5.00, 25.00),
            "claude-opus-5-5": (4.00, 20.00),
            "claude-opus-7": (5.00, 25.00),  # unknown future Opus -> current tier
            "claude-opus-4-1-20250805": (15.00, 75.00),
            "claude-opus-4-20250514": (15.00, 75.00),
            "claude-3-opus-20240229": (15.00, 75.00),
            "claude-haiku-4-5": (1.00, 5.00),
            "claude-3-5-haiku-20241022": (0.80, 4.00),
            "claude-sonnet-4-6": (3.00, 15.00),
            "claude-sonnet-5-5-medium": (2.00, 10.00),
            "Claude Opus 4.6 (Thinking)": (5.00, 25.00),
        }
        for model, (inp, out) in cases.items():
            rates = pc._resolve_pricing(model, _NO_HOMES)
            self.assertEqual((rates[0], rates[2]), (inp, out), model)
            if model != "claude-opus-5-5":
                self.assertAlmostEqual(rates[1], inp * 0.1, places=6, msg=model)

    def test_gemini_unchanged(self) -> None:
        self.assertEqual(pc._resolve_pricing("gemini-4-hydrogen-medium", _NO_HOMES), (1.50, 0.075, 7.50, "Gemini 4 Hydrogen"))
        self.assertEqual(pc._resolve_pricing("o3-pro", _NO_HOMES)[3], "GPT / Reasoning")

    def test_cache_write_cost(self) -> None:
        cost, _, _ = pc.estimate_turn_cost("claude-sonnet-4-6", 0, 0, 0, _NO_HOMES, cache_write_tokens=1_000_000)
        self.assertAlmostEqual(cost, 3.75)
        g_cost, _, _ = pc.estimate_turn_cost("gemini-4-hydrogen", 0, 0, 0, _NO_HOMES, cache_write_tokens=1_000_000)
        self.assertAlmostEqual(g_cost, 1.50)


class TimestampTests(unittest.TestCase):
    def test_naive_iso_is_utc(self) -> None:
        self.assertEqual(tm.parse_timestamp("2026-12-01T00:00:00"), tm.parse_timestamp("2026-12-01T00:00:00Z"))

    def test_epoch_seconds_and_ms(self) -> None:
        self.assertEqual(tm.parse_timestamp(1764547200), 1764547200.0)
        self.assertEqual(tm.parse_timestamp(1764547200000), 1764547200.0)
        self.assertEqual(tm.parse_timestamp("1764547200000"), 1764547200.0)
        self.assertIsNone(tm.parse_timestamp(True))
        self.assertIsNone(tm.parse_timestamp("not a date"))
        self.assertEqual(tm._node_user_ts({"type": "USER_INPUT", "created_at": 1764547200000}), 1764547200.0)

    def test_parsers_agree(self) -> None:
        for raw in ("2026-12-01T00:00:00Z", "2026-12-01T00:00:00", 1764547200000):
            sec = tm.parse_timestamp(raw)
            self.assertEqual(lb._parse_ts(raw), sec)
            self.assertEqual(qc._parse_iso_ms(raw), sec * 1000.0)


class QuotaWeightingTests(unittest.TestCase):
    def test_legacy_rows_use_shared_weighting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            with tl._open_conn(db) as conn:
                conn.execute(
                    "INSERT INTO turn_telemetry (conversation_id, model, total_context_tokens, input_tokens, cache_read_tokens, "
                    "cache_hit_pct, inter_turn_gap_s, is_cache_miss, output_tokens, weighted_burn_tokens) "
                    "VALUES ('c', 'gemini-4-neon', 11000, 1000, 10000, 90.9, NULL, 0, 100, 0)"
                )
                conn.commit()
            rows = tl.query_recent_turns_for_calibration(db_path=db)
            self.assertEqual(rows[0]["weightedBurnTokens"], qc.compute_weighted_burn_tokens(1000, 10000, 100, "gemini-4-neon"))

    def test_record_new_turns_backfills_and_is_idempotent(self) -> None:
        turns = [
            {"created_at": f"2026-12-01T00:00:{s:02d}Z", "model": "gemini-4-hydrogen", "input_tokens": 1000,
             "cache_read_tokens": 9000, "output_tokens": 50, "total_context_tokens": 10000, "gap_seconds": 10.0}
            for s in (0, 10, 20)
        ]
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            self.assertEqual(tl.record_new_turns("c", turns[:2], db_path=db), 2)
            self.assertEqual(tl.record_new_turns("c", list(reversed(turns)), db_path=db), 1)
            self.assertEqual(tl.record_new_turns("c", turns, db_path=db), 0)
            with tl._open_conn(db) as conn:
                n, wt = conn.execute("SELECT COUNT(*), MIN(weighted_burn_tokens) FROM turn_telemetry").fetchone()
            self.assertEqual(n, 3)
            self.assertEqual(wt, qc.compute_weighted_burn_tokens(1000, 9000, 50, "gemini-4-hydrogen"))


class ColdPenaltyAndHelpersTests(unittest.TestCase):
    def test_first_turn_and_post_compaction_turn_not_penalised(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            rows = [
                {"type": "PLANNER_RESPONSE", "created_at": "2026-12-02T10:00:00Z", "model": "gemini-4-hydrogen",
                 "input_tokens": 50_000, "cache_read_tokens": 0},
                {"type": "CHECKPOINT", "created_at": "2026-12-02T10:00:05Z", "step_index": 7},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-12-02T10:00:10Z", "model": "gemini-4-hydrogen",
                 "input_tokens": 40_000, "cache_read_tokens": 0},
                {"type": "PLANNER_RESPONSE", "created_at": "2026-12-02T10:00:20Z", "model": "gemini-4-hydrogen",
                 "input_tokens": 41_000, "cache_read_tokens": 0},
            ]
            tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(transcript_path=tp, db_path=Path(td) / "t.db", include_subagents=False, include_quota=False)
            penalties = [t["cold_cache_penalty_usd"] for t in reversed(res["recent_turns"])]
            self.assertEqual(penalties[0], 0.0)
            self.assertEqual(penalties[1], 0.0)
            self.assertGreater(penalties[2], 0.0)
            self.assertEqual(res["compaction_event_key"], "step_index:7")
            totals, _ = tm._scan_transcript_totals_range(tp)
            self.assertAlmostEqual(totals["session_cold_penalty_usd"], penalties[2], places=6)
            self.assertEqual(totals["turn_count"], 3)

    def test_effort_suffix_helper(self) -> None:
        self.assertEqual(pc.split_effort_suffix("gemini-4-hydrogen-XHIGH"), ("gemini-4-hydrogen", "xhigh"))
        self.assertEqual(tl._ceiling_pool_key("Gemini-4-Neon_low"), "gemini-4-neon")
        self.assertEqual(tm._extract_thinking_level("claude-opus-4-6-high"), "high")
        self.assertEqual(tm._classify_model_switch("gemini-4-hydrogen-high", "gemini-4-hydrogen-low"), "effort")

    def test_cache_ttl_cliff_never_below_learned_gap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = _write_session(Path(td), "conv", 3)
            with mock.patch.object(tl, "learned_gap_threshold", return_value=600.0):
                res = tm.analyze_transcript(transcript_path=tp, db_path=Path(td) / "t.db", include_subagents=False, include_quota=False)
            self.assertEqual(res["cache_ttl_cliff_s"], 600)

    def test_load_nodes_reads_tail_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "t.jsonl"
            tp.write_text("".join(json.dumps({"i": i}) + "\n" for i in range(50)) + "garbage\n", encoding="utf-8")
            self.assertEqual([n["i"] for n in lb.load_nodes(tp, max_lines=3)], [47, 48, 49])
            self.assertEqual(len(lb.load_nodes(tp)), 50)


if __name__ == "__main__":
    unittest.main()
