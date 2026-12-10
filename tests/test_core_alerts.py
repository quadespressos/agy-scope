import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import transcript_metrics as tm  # noqa: E402


def _scan(**kw):
    base = dict(
        idle_30m_wakeup_detected=False,
        interrupted_subagent_resume_detected=False,
        ui_models_rev=[],
        dynamic_prefix_suspected=False,
        steps_since_user=0,
    )
    return SimpleNamespace(**{**base, **kw})


def _walk(**kw):
    base = dict(
        cache_miss_attribution=None,
        chrono_nodes=[],
        prefix_invalidation_detected=False,
        prefix_invalidation_detail=None,
        server_cache_reset_suspected=False,
        recent_turns=[],
        latest_model_switch=None,
    )
    return SimpleNamespace(**{**base, **kw})


def _alerts(scan=None, walk=None, **kw):
    ceiling = kw.pop("compaction_ceiling", 200_000)
    t = tm.thresholds_for_ceiling(ceiling)
    args = dict(
        cached=0,
        compaction_ceiling=ceiling,
        compaction_pending_turn=False,
        db_path=None,
        eof_tokens=t.eof_tokens,
        gap_seconds=None,
        gap_threshold=40.0,
        idle_since_last_turn_s=None,
        include_live_idle_gap=False,
        model_name="gemini-4-flash",
        repeated_streak=0,
        resolved_conv_id="c",
        total_context=10_000,
        urgent_tokens=t.urgent_tokens,
        use_cooldowns=False,
        warn_tokens=t.warn_tokens,
        zero_cache_streak=0,
    )
    args.update(kw)
    return tm._build_core_alerts(scan or _scan(), walk or _walk(), **args)


def _has(res, needle):
    return any(needle in a for a in res.alerts)


class Thresholds(unittest.TestCase):
    def test_200k_uses_defaults(self):
        t = tm.thresholds_for_ceiling(200_000)
        self.assertEqual(
            t,
            (tm.DEFAULT_WARN_TOKENS, tm.DEFAULT_EOF_CHUNK_TOKENS, tm.DEFAULT_URGENT_TOKENS, 300_000),
        )

    def test_other_ceilings_scale_and_eof_is_capped(self):
        t = tm.thresholds_for_ceiling(128_000)
        self.assertEqual((t.warn_tokens, t.eof_tokens, t.urgent_tokens), (76_800, 89_600, 102_400))
        big = tm.thresholds_for_ceiling(1_000_000)
        self.assertEqual(big.eof_tokens, tm.DEFAULT_EOF_CHUNK_TOKENS)
        self.assertEqual(big.bloat_tokens, 1_150_000)

    def test_bloat_has_a_floor(self):
        self.assertEqual(tm.thresholds_for_ceiling(100_000).bloat_tokens, 300_000)


class ContextSizeAlerts(unittest.TestCase):
    def test_tier_boundaries(self):
        t = tm.thresholds_for_ceiling(200_000)
        self.assertEqual(_alerts(total_context=t.warn_tokens - 1).alerts, [])
        self.assertTrue(_has(_alerts(total_context=t.warn_tokens), "Plan a /compact"))
        self.assertTrue(_has(_alerts(total_context=t.eof_tokens), "Chunk any write_file"))
        self.assertTrue(_has(_alerts(total_context=t.urgent_tokens - 1), "Chunk any write_file"))
        self.assertTrue(_has(_alerts(total_context=t.urgent_tokens), "URGENT"))
        self.assertTrue(_has(_alerts(total_context=t.bloat_tokens - 1), "URGENT"))
        self.assertTrue(_has(_alerts(total_context=t.bloat_tokens), "CRITICAL SILENT BLOAT"))

    def test_only_one_size_alert_at_a_time(self):
        res = _alerts(total_context=400_000)
        size = [a for a in res.alerts if a.startswith(("CRITICAL", "URGENT", "Context at"))]
        self.assertEqual(len(size), 1)
        self.assertEqual(res.bloat_threshold, 300_000)

    def test_scaled_ceiling_applies(self):
        t = tm.thresholds_for_ceiling(128_000)
        self.assertEqual(_alerts(compaction_ceiling=128_000, total_context=t.warn_tokens - 1).alerts, [])
        self.assertTrue(_has(_alerts(compaction_ceiling=128_000, total_context=t.warn_tokens), "Plan a /compact"))


class CacheAndGapAlerts(unittest.TestCase):
    def test_zero_cache_streak_boundary(self):
        self.assertFalse(_has(_alerts(zero_cache_streak=1), "Cache-miss streak"))
        self.assertTrue(_has(_alerts(zero_cache_streak=2), "Cache-miss streak"))

    def test_zero_cache_streak_names_cause(self):
        walk = _walk(cache_miss_attribution={"cause": "ttl_expiry", "turn": 3}, chrono_nodes=[0, 1, 2])
        res = _alerts(walk=walk, zero_cache_streak=3)
        self.assertTrue(_has(res, "(cause: ttl_expiry)"))
        self.assertTrue(walk.cache_miss_attribution["is_latest_turn"])

    def test_inter_turn_gap_boundaries(self):
        self.assertFalse(_has(_alerts(gap_seconds=39.9, total_context=40_000), "Inter-turn gap"))
        self.assertTrue(_has(_alerts(gap_seconds=40.0, total_context=40_000), "Inter-turn gap"))
        self.assertFalse(_has(_alerts(gap_seconds=90.0, total_context=29_999), "Inter-turn gap"), "small contexts are cheap")
        self.assertFalse(_has(_alerts(gap_seconds=None, total_context=40_000), "Inter-turn gap"))

    def test_live_idle_gap_only_when_requested(self):
        kw = dict(idle_since_last_turn_s=120.0, total_context=40_000)
        self.assertFalse(_has(_alerts(**kw), "Idle gap before turn"))
        self.assertTrue(_has(_alerts(include_live_idle_gap=True, **kw), "Idle gap before turn"))
        self.assertFalse(_has(_alerts(include_live_idle_gap=True, idle_since_last_turn_s=10.0, total_context=40_000), "Idle gap"))

    def test_gap_warning_respects_cooldown(self):
        with mock.patch.object(tm.tl, "check_and_mark_gap_warning", return_value=False) as m:
            res = _alerts(gap_seconds=90.0, total_context=40_000, use_cooldowns=True)
        self.assertFalse(_has(res, "Inter-turn gap"))
        m.assert_called_once()
        with mock.patch.object(tm.tl, "check_and_mark_gap_warning", return_value=True):
            self.assertTrue(_has(_alerts(gap_seconds=90.0, total_context=40_000, use_cooldowns=True), "Inter-turn gap"))


class LoopAndSwitchAlerts(unittest.TestCase):
    def test_runaway_loop_boundary(self):
        n = tm.DEFAULT_LOOP_STEPS
        self.assertFalse(_has(_alerts(_scan(steps_since_user=n - 1)), "Runaway-loop"))
        self.assertTrue(_has(_alerts(_scan(steps_since_user=n)), "Runaway-loop"))

    def test_identical_tool_loop_boundary(self):
        self.assertFalse(_has(_alerts(repeated_streak=3), "Identical tool-call loop"))
        self.assertTrue(_has(_alerts(repeated_streak=4), "Identical tool-call loop"))

    def test_high_thinking_level_needs_five_steps(self):
        self.assertTrue(_has(_alerts(_scan(steps_since_user=5), model_name="gemini-4-neon-high"), "Thinking level 'high'"))
        self.assertFalse(_has(_alerts(_scan(steps_since_user=4), model_name="gemini-4-neon-high"), "Thinking level"))
        self.assertFalse(_has(_alerts(_scan(steps_since_user=9), model_name="gemini-4-neon-low"), "Thinking level"))

    def test_model_mismatch(self):
        res = _alerts(_scan(ui_models_rev=["gemini-4-neon"]), model_name="gemini-4-flash")
        self.assertTrue(res.model_mismatch_detected)
        self.assertTrue(_has(res, "Model mismatch"))
        self.assertEqual(res.selected_model_ui, "gemini-4-neon")
        same = _alerts(_scan(ui_models_rev=["gemini-4-flash"]), model_name="gemini-4-flash")
        self.assertFalse(same.model_mismatch_detected)
        self.assertEqual(_alerts().selected_model_ui, "")

    def test_model_switch_alert_reports_cache_state(self):
        walk = _walk(
            recent_turns=[{"model_switched": True}],
            latest_model_switch={"from": "gemini-4-flash", "to": "gemini-4-neon"},
        )
        res = _alerts(walk=walk, cached=62_000, total_context=70_000)
        self.assertTrue(_has(res, "gemini-4-flash -> gemini-4-neon"))
        self.assertTrue(_has(res, "cache_read_tokens=62,000"))

    def test_wakeup_and_resume_flags(self):
        res = _alerts(_scan(idle_30m_wakeup_detected=True, interrupted_subagent_resume_detected=True))
        self.assertTrue(_has(res, "30m idle wakeup"))
        self.assertTrue(_has(res, "Interrupted subagent auto-resume"))


class PrefixInvalidationAlerts(unittest.TestCase):
    def _walk(self, **kw):
        return _walk(prefix_invalidation_detected=True, prefix_invalidation_detail=(50_000, 0), **kw)

    def test_needs_zero_cache_streak_when_nothing_was_re_cached(self):
        self.assertFalse(_alerts(walk=self._walk(), zero_cache_streak=1).prefix_invalidation_alerted)
        self.assertTrue(_alerts(walk=self._walk(), zero_cache_streak=2).prefix_invalidation_alerted)

    def test_partial_drop_alerts_immediately(self):
        walk = _walk(prefix_invalidation_detected=True, prefix_invalidation_detail=(50_000, 12_000))
        res = _alerts(walk=walk)
        self.assertTrue(res.prefix_invalidation_alerted)
        self.assertTrue(_has(res, "from 50,000 to 12,000"))

    def test_cause_hints(self):
        res = _alerts(_scan(dynamic_prefix_suspected=True), self._walk(), zero_cache_streak=2)
        self.assertTrue(_has(res, "dynamic timestamp/UUID"))
        res = _alerts(walk=self._walk(server_cache_reset_suspected=True), zero_cache_streak=2)
        self.assertTrue(_has(res, "server-side cache reset"))


class CompactionPendingSuppression(unittest.TestCase):
    def test_pending_compaction_silences_turn_level_rules(self):
        scan = _scan(steps_since_user=99, idle_30m_wakeup_detected=True)
        walk = _walk(
            prefix_invalidation_detected=True,
            prefix_invalidation_detail=(50_000, 0),
            recent_turns=[{"model_switched": True}],
            latest_model_switch={"from": "a", "to": "b"},
        )
        res = _alerts(
            scan,
            walk,
            compaction_pending_turn=True,
            zero_cache_streak=5,
            repeated_streak=9,
            gap_seconds=300.0,
            total_context=40_000,
            model_name="gemini-4-neon-high",
        )
        for needle in ("Cache-miss streak", "Inter-turn gap", "Runaway-loop", "Identical tool-call", "Prefix invalidation", "Thinking level", "switch detected"):
            self.assertFalse(_has(res, needle), needle)
        self.assertTrue(_has(res, "30m idle wakeup"), "environment signals are not suppressed")


if __name__ == "__main__":
    unittest.main()
