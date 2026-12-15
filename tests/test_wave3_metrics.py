"""Wave 3 regressions found by replaying 42 real Antigravity sessions through the hooks.

1. steps_since_user is counted back to the last user prompt (not capped by the tail window), and the critical
   runaway-loop alert escalates at 1x/2x/4x the limit on the hook path instead of firing every invocation.
2. A user-initiated /compact is never learned as the model's auto-compaction point, and implausible (legacy,
   possibly manual) samples are ignored.
3. The silent-bloat alert follows the reconciled context window (claude-sonnet-5-5 runs at 744K of 1M).
4. A single cache miss is not reported as swarm/loop ping-pong.
5. parse_timestamp accepts '+HHMM' offsets on Python 3.10.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402

T0 = datetime(2026, 11, 20, 4, 0, 0, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user(step: int, text: str = "do the thing") -> dict:
    return {
        "step_index": step,
        "source": "USER_EXPLICIT",
        "type": "USER_INPUT",
        "created_at": _ts(step),
        "content": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>",
    }


def _planner(step: int, inp: int = 2_000, cached: int = 40_000, model: str = "gemini-4-carbon-medium") -> dict:
    return {
        "step_index": step,
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "created_at": _ts(step),
        "model": model,
        "input_tokens": inp,
        "cache_read_tokens": cached,
        "output_tokens": 200,
        "tool_calls": [{"name": "read_file", "args": {"Path": f"/repo/f{step}.py", "StartLine": 1, "EndLine": 50}}],
    }


def _tool(step: int) -> dict:
    return {"step_index": step, "source": "MODEL", "type": "GENERIC", "created_at": _ts(step), "content": "ok"}


def _write(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _autonomous_run(steps: int) -> list[dict]:
    rows: list[dict] = [_user(0)]
    for i in range(steps):
        rows.append(_planner(1 + 2 * i))
        rows.append(_tool(2 + 2 * i))
    return rows


class _TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.db = self.root / "stats.db"

    def tearDown(self) -> None:
        self._td.cleanup()

    def analyze(self, path: Path, **kw) -> dict:
        kw.setdefault("include_subagents", False)
        kw.setdefault("include_quota", False)
        return tm.analyze_transcript(transcript_path=path, db_path=self.db, **kw)


class StepsSinceUserCount(_TmpCase):
    """Real session 8557b696 line 263: '34 model steps' at a true 76, shrinking (40 -> 25) as the run went on."""

    def test_count_is_not_capped_by_the_tail_window(self) -> None:
        path = _write(self.root / "run" / "transcript.jsonl", _autonomous_run(76))
        res = self.analyze(path, max_nodes=120, hook_mode=True)
        self.assertEqual(res["steps_since_user_turn"], 76)

    def test_count_grows_monotonically_through_a_long_run(self) -> None:
        rows = _autonomous_run(130)
        seen = []
        for n in (30, 60, 90, 130):
            path = _write(self.root / f"grow{n}" / "transcript.jsonl", rows[: 1 + 2 * n])
            seen.append(self.analyze(path, max_nodes=40, hook_mode=True)["steps_since_user_turn"])
        self.assertEqual(seen, [30, 60, 90, 130])

    def test_notices_subagent_messages_and_blocked_attempts_do_not_end_or_inflate_the_run(self) -> None:
        rows = _autonomous_run(60)
        rows.insert(10, {"type": "USER_INPUT", "content": "[Notice] background task finished"})
        rows.insert(20, {"type": "USER_INPUT", "content": "[Message] sender=worker-1 done"})
        rows.insert(30, {"type": "PLANNER_RESPONSE", "status": "ERROR", "error": "blocked"})
        path = _write(self.root / "mixed" / "transcript.jsonl", rows)
        self.assertEqual(self.analyze(path, max_nodes=20, hook_mode=True)["steps_since_user_turn"], 60)

    def test_without_any_user_prompt_the_bounded_count_is_kept(self) -> None:
        rows = [_planner(i) for i in range(30)]
        path = _write(self.root / "sub" / "transcript.jsonl", rows)
        self.assertEqual(self.analyze(path, max_nodes=5, hook_mode=True)["steps_since_user_turn"], 5)


class RunawayEscalation(_TmpCase):
    """The runaway alert bypasses hook dedup: it fired on 52 consecutive invocations in 8557b696."""

    def test_level_helper(self) -> None:
        base = tm.DEFAULT_LOOP_STEPS
        self.assertEqual(tm._runaway_loop_level(base - 1, base), -1)
        self.assertEqual(tm._runaway_loop_level(base, base), 0)
        self.assertEqual(tm._runaway_loop_level(2 * base - 1, base), 0)
        self.assertEqual(tm._runaway_loop_level(2 * base, base), 1)
        self.assertEqual(tm._runaway_loop_level(4 * base, base), 2)
        self.assertEqual(tm._runaway_loop_level(base, 2 * base), -1, "forward progress doubles the limit")

    def test_hook_path_fires_once_per_milestone_and_resets_on_a_new_run(self) -> None:
        base = tm.DEFAULT_LOOP_STEPS
        fired = []
        for steps in range(0, 4 * base + 10):
            level = tm._runaway_loop_level(steps, base)
            if tl.check_and_mark_loop_level("conv-loop", steps, level, db_path=self.db):
                fired.append(steps)
        self.assertEqual(fired, [base, 2 * base, 4 * base])
        # A new user prompt starts a new run: the count drops, then the limit alerts again.
        again = [s for s in range(0, base + 3) if tl.check_and_mark_loop_level("conv-loop", s, tm._runaway_loop_level(s, base), db_path=self.db)]
        self.assertEqual(again, [base])

    def test_skipped_invocations_still_escalate(self) -> None:
        base = tm.DEFAULT_LOOP_STEPS
        fired = [s for s in (3, base + 4, base + 9, 2 * base + 7) if tl.check_and_mark_loop_level("c2", s, tm._runaway_loop_level(s, base), db_path=self.db)]
        self.assertEqual(fired, [base + 4, 2 * base + 7])

    def test_limit_flapping_on_forward_progress_does_not_refire(self) -> None:
        base = tm.DEFAULT_LOOP_STEPS
        fired = [
            s
            for s, limit in ((base, base), (base + 1, 2 * base), (base + 2, base), (base + 3, 2 * base))
            if tl.check_and_mark_loop_level("c3", s, tm._runaway_loop_level(s, limit), db_path=self.db)
        ]
        self.assertEqual(fired, [base])

    def test_analyze_escalates_with_cooldowns_and_reports_status_without(self) -> None:
        base = tm.DEFAULT_LOOP_STEPS
        rows = _autonomous_run(2 * base)

        def runaway(n: int, **kw) -> list[str]:
            path = _write(self.root / "esc" / "transcript.jsonl", rows[: 1 + 2 * n])
            res = self.analyze(path, conversation_id="conv-esc", hook_mode=True, **kw)
            return [a for a in res.get("alerts", []) if a.startswith("Runaway-loop warning:")]

        self.assertEqual(len(runaway(base, use_cooldowns=True)), 1)
        self.assertEqual(runaway(base + 1, use_cooldowns=True), [])
        self.assertEqual(len(runaway(base + 1)), 1, "UI/MCP status keeps showing the active loop")
        doubled = runaway(2 * base, use_cooldowns=True)
        self.assertEqual(len(doubled), 1)
        self.assertIn("(2x the", doubled[0])
        self.assertTrue(doubled[0].startswith("Runaway-loop warning:"), "critical prefix kept")


def _compaction_rows(manual: bool) -> list[dict]:
    rows: list[dict] = [_user(0)]
    for i in range(1, 6):
        rows.append(_planner(i, 2_500, 140_000 + i * 2_000, model="gemini-4-hydrogen-medium"))
    if manual:
        rows.append(_user(10, "/compact "))
        rows.append({"step_index": 11, "type": "SYSTEM_MESSAGE", "source": "SYSTEM_SDK", "content": "<SYSTEM_MESSAGE>x"})
    else:
        rows.append(_tool(10))
    rows.append({"step_index": 12, "type": "CHECKPOINT", "source": "SYSTEM", "created_at": _ts(12),
                 "content": "# Resuming from a compaction\n\nYou are continuing work"})
    rows.append(_user(13, "find more"))
    rows.append(_planner(14, 25_000, 0, model="gemini-4-hydrogen-medium"))
    return rows


class ManualCompactionIsNotLearned(_TmpCase):
    """1bbf6862 ran /compact at 150K; averaged with 413K it set hydrogen's auto-compaction point to 280,792."""

    def test_event_key_marks_manual_compaction(self) -> None:
        manual = self.analyze(_write(self.root / "m" / "transcript.jsonl", _compaction_rows(True)))
        auto = self.analyze(_write(self.root / "a" / "transcript.jsonl", _compaction_rows(False)))
        self.assertEqual(manual["compaction_event_key"], "manual|step_index:12")
        self.assertEqual(auto["compaction_event_key"], "step_index:12")
        self.assertEqual(manual["pre_compaction_tokens"], 2_500 + 150_000)

    def test_manual_request_detection(self) -> None:
        self.assertTrue(tm._is_manual_compact_request("<USER_REQUEST>\n/compact \n</USER_REQUEST>"))
        self.assertTrue(tm._is_manual_compact_request("/compact focus on the parser"))
        self.assertFalse(tm._is_manual_compact_request("<USER_REQUEST>why did /compact run?</USER_REQUEST>"))
        self.assertFalse(tm._is_manual_compact_request("/compactor"))

    def test_learner_skips_manual_and_learns_auto(self) -> None:
        model = "gemini-4-hydrogen-medium"
        tl.record_model_ceiling_observation(model, 150_793, pre_compaction_tokens=150_793, conversation_id="c1",
                                            compaction_key="manual|step_index:242", db_path=self.db)
        guides = tl.get_compaction_guides(model, 512_000, db_path=self.db)
        self.assertIsNone(guides["observed_compaction_tokens"])
        for i, pre in enumerate((505_000, 509_000)):
            tl.record_model_ceiling_observation(model, pre, pre_compaction_tokens=pre, conversation_id=f"a{i}",
                                                compaction_key="step_index:9", db_path=self.db)
        self.assertEqual(tl.get_compaction_guides(model, 512_000, db_path=self.db)["observed_compaction_tokens"], 507_000)

    def test_end_to_end_hook_metrics_do_not_poison_the_ceiling(self) -> None:
        res = self.analyze(_write(self.root / "e2e" / "transcript.jsonl", _compaction_rows(True)))
        tl.record_model_ceiling_observation(
            res["model"], res["total_context_tokens"], pre_compaction_tokens=res["pre_compaction_tokens"],
            conversation_id="conv-e2e", compaction_key=res["compaction_event_key"], db_path=self.db,
        )
        self.assertIsNone(tl.get_compaction_guides(res["model"], 512_000, db_path=self.db)["observed_compaction_tokens"])

    def _seed_history(self, model: str, history: list[int]) -> None:
        with tl._open_conn(self.db) as conn:
            conn.execute(
                "INSERT INTO model_ceilings (model, compaction_samples, compaction_history_json) VALUES (?, ?, ?)",
                (model, len(history), json.dumps(history)),
            )
            conn.commit()

    def test_already_poisoned_rows_are_revalidated(self) -> None:
        # Exactly the replayed DB row: [1bbf6862 manual 150,793, d7d44c29 410,791] -> median 280,792 before.
        self._seed_history("gemini-4-hydrogen", [150_793, 410_791])
        guides = tl.get_compaction_guides("gemini-4-hydrogen-medium", 512_000, db_path=self.db)
        self.assertEqual(guides["observed_compaction_tokens"], 410_791)
        self.assertEqual(tl.learned_compaction_ceiling("gemini-4-hydrogen-medium", 512_000, db_path=self.db), 512_000)

    def test_lone_low_sample_is_not_trusted(self) -> None:
        self._seed_history("gemini-4-neon", [300_000])
        self.assertIsNone(tl.get_compaction_guides("gemini-4-neon", 512_000, db_path=self.db)["observed_compaction_tokens"])
        self.assertEqual(tl._plausible_compaction_samples([300_000, 320_000], "gemini-4-neon"), [300_000, 320_000])

    def test_headroom_uses_real_window_after_poisoning(self) -> None:
        # d27554f6: 243,872 tokens on hydrogen showed 12,664 headroom against the poisoned 280,792.
        self._seed_history("gemini-4-hydrogen", [150_793, 410_791])
        rows = [_user(0), _planner(1, 3_000, 240_872, model="gemini-4-hydrogen-medium")]
        res = self.analyze(_write(self.root / "d27" / "transcript.jsonl", rows))
        self.assertEqual(res["total_context_tokens"], 243_872)
        self.assertGreater(res["headroom_tokens"], 150_000)


class BloatFollowsReconciledWindow(_TmpCase):
    def test_sonnet_at_744k_is_not_silent_bloat(self) -> None:
        rows = [_user(0), _planner(1, 1_805, 736_088, model="claude-sonnet-5-5-medium"),
                _planner(2, 940, 743_074, model="claude-sonnet-5-5-medium")]
        res = self.analyze(_write(self.root / "s" / "transcript.jsonl", rows))
        self.assertTrue(res["context_window_inferred"])
        self.assertFalse(any("CRITICAL SILENT BLOAT" in a for a in res["alerts"]))
        self.assertLess(res["total_context_tokens"] / res["compaction_ceiling"], 0.75)

    def test_bloat_still_fires_on_a_window_that_was_not_widened(self) -> None:
        rows = [_user(0), _planner(1, 10_000, 300_000, model="gemini-3-flash")]
        res = self.analyze(_write(self.root / "f" / "transcript.jsonl", rows))
        self.assertFalse(res["context_window_inferred"])
        self.assertTrue(any("CRITICAL SILENT BLOAT" in a for a in res["alerts"]))

    def test_small_sonnet_session_keeps_table_thresholds(self) -> None:
        rows = [_user(0), _planner(1, 5_000, 160_000, model="claude-sonnet-5-5-medium")]
        res = self.analyze(_write(self.root / "small" / "transcript.jsonl", rows))
        self.assertEqual(res["compaction_ceiling"], 200_000)
        self.assertTrue(any(a.startswith("URGENT:") for a in res["alerts"]))


def _classify(turns: list[dict], **scan_kw) -> tuple[object, list[str]]:
    scan = SimpleNamespace(**{**dict(react_error_streak=0, invoke_subagent_in_window=0, saw_swarm_tool=False,
                                     saw_invoke_subagent=False, subagent_msg_count=0, steps_since_user=40), **scan_kw})
    walk = SimpleNamespace(recent_sigs=[], roi_tool_turns=0, roi_edit_turns=0, recent_turns=turns, cache_miss_attribution=None)
    alerts: list[str] = []
    res = tm._classify_agentic_patterns(
        scan, walk, alerts=alerts, compaction_pending_turn=False, context_breakdown={}, context_rot_alerted=False,
        effective_error_turns=0, mcp_server_breakdown=[], model_name="gemini-4-carbon-medium",
        prefix_invalidation_alerted=False, repeated_streak=0, repeated_tool="", session_cost=0.0,
        subagent_rollup={"subagents": []}, t_level="", thrashing_detected=False, total_context=50_000,
    )
    return res, alerts


def _t(inp: int, cached: int) -> dict:
    return {"input_tokens": inp, "cache_read_tokens": cached, "gap_seconds": 5.0}


class PingPongNeedsARepeatedPattern(unittest.TestCase):
    def test_single_prefix_mutation_miss_is_not_pingpong(self) -> None:
        # 8557b696 line 255: one 382K re-bill after warm turns was reported as "+382,259 tokens climbing".
        turns = [_t(1_200, 380_000), _t(1_900, 381_000), _t(1_500, 382_000), _t(2_400, 383_000), _t(3_100, 383_500),
                 _t(385_000, 0)]
        res, alerts = _classify(turns)
        self.assertFalse(res.swarm_pingpong)
        self.assertFalse(any("ping-pong" in a for a in alerts))

    def test_repeated_misses_still_fire(self) -> None:
        turns = [_t(20_000, 0), _t(22_000, 0), _t(24_000, 0), _t(90_000, 0)]
        res, alerts = _classify(turns, saw_swarm_tool=True)
        self.assertTrue(res.swarm_pingpong)
        self.assertTrue(any("Swarm/loop ping-pong:" in a for a in alerts))

    def test_steady_spread_climb_still_fires(self) -> None:
        turns = [_t(4_000 + i * 1_500, 20_000) for i in range(5)]
        self.assertTrue(_classify(turns, saw_swarm_tool=True)[0].swarm_pingpong)

    def test_one_miss_among_warm_turns_with_a_cycle_signal(self) -> None:
        turns = [_t(1_000, 50_000), _t(1_200, 50_500), _t(1_400, 51_000), _t(60_000, 0)]
        self.assertFalse(_classify(turns, saw_swarm_tool=True)[0].swarm_pingpong)


class OffsetWithoutColon(unittest.TestCase):
    def test_hhmm_offsets_parse(self) -> None:
        want = datetime(2026, 12, 15, 4, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(tm.parse_timestamp("2026-12-15T10:00:00+0530"), want)
        self.assertAlmostEqual(tm.parse_timestamp("2026-12-15T10:00:00.12+0530"), want + 0.12, places=6)
        self.assertAlmostEqual(tm.parse_timestamp("2026-12-14T20:30:00.12-0800"), want + 0.12, places=6)
        self.assertEqual(tm.parse_timestamp("2026-12-15T10:00:00+05:30"), want)
        self.assertEqual(tm.parse_timestamp("2026-12-15T04:30:00Z"), want)

    def test_normalizer_leaves_other_forms_alone(self) -> None:
        self.assertEqual(tm._normalize_iso_offset("10:00:00+0530"), "10:00:00+05:30")
        self.assertEqual(tm._normalize_iso_offset("2026-12-15"), "2026-12-15")
        self.assertEqual(tm._normalize_iso_offset("2026-12-15T10:00:00+05:30"), "2026-12-15T10:00:00+05:30")
        self.assertIsNotNone(tm.parse_timestamp("2026-12-15"))


if __name__ == "__main__":
    unittest.main()
