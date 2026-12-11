"""Unit tests for Gemini 4 Durable Implicit SSD Caching (12h) and Interactions API cache-miss refinement."""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import hook_runner  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


class DurableSSDCacheTests(unittest.TestCase):
    def test_model_tier_classification_and_ttls(self) -> None:
        for model in ("gemini-4-neon-high", "gemini-4-carbon-medium", "gemini-4-hydrogen-low"):
            self.assertTrue(tl.is_durable_ssd_model(model), model)
            self.assertTrue(tm.is_durable_ssd_model(model), model)
            self.assertEqual(tl.durable_ssd_ttl_s(model), 43_200, model)
        for model in ("gemini-4-argon", "gemini-2.5-flash", "claude-opus-4-6", "gpt-5"):
            self.assertFalse(tl.is_durable_ssd_model(model), model)
            self.assertFalse(tm.is_durable_ssd_model(model), model)
            self.assertIsNone(tl.durable_ssd_ttl_s(model), model)

    def test_warm_ssd_restore_after_300s_gap_on_gemini_4(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tp = tmp_path / "conv-ssd" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            db = tmp_path / "stats.db"
            _write_jsonl(
                tp,
                [
                    {"type": "USER_EXPLICIT", "created_at": "2026-12-10T10:00:00Z", "text": "Inspect"},
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:05Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 45_000,
                        "output_tokens": 300,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:25:05Z",  # 1,500s > 300s RAM cliff, <= 43,200s SSD TTL
                        "model": "gemini-4-neon-high",
                        "input_tokens": 4_000,
                        "cache_read_tokens": 46_000,
                        "output_tokens": 250,
                    },
                ],
            )
            res = tm.analyze_transcript(transcript_path=tp, db_path=db, include_quota=False, use_cooldowns=False)
            self.assertEqual(res["cache_ttl_cliff_s"], 300)
            self.assertEqual(res["durable_cache_ttl_s"], 43_200)
            self.assertTrue(res["durable_ssd_hit"])
            self.assertEqual(res["durable_ssd_hits"], 1)
            latest_turn = res["recent_turns"][0]
            self.assertTrue(latest_turn["durable_ssd_hit"])
            self.assertEqual(latest_turn["status"], "Healthy")
            self.assertTrue(any("Warm SSD restore (durable_ssd_hit)" in a for a in res["alerts"]))
            self.assertFalse(any("learned KV-cache eviction window" in a for a in res["alerts"]))
            self.assertEqual(res["why_changed"]["kind"], "durable_ssd_hit")
            self.assertIsNone(res["cache_miss_attribution"])

            orig_homes = tm.candidate_antigravity_homes
            orig_db = tl.default_db_path
            tm.candidate_antigravity_homes = lambda: [tmp_path]
            tl.default_db_path = lambda: db
            try:
                pre = hook_runner.handle_pre_invocation(
                    {"transcriptPath": str(tp), "conversationId": "conv-ssd", "invocationNum": 2}
                )
            finally:
                tm.candidate_antigravity_homes = orig_homes
                tl.default_db_path = orig_db
            msg = pre["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("SSD restore: durable_ssd_hit", msg)

    def test_exceeding_12h_ssd_ttl_or_non_ssd_model_not_classified_as_ssd_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "stats.db"

            # 1. Gemini 4 gap > 43,200s (13h = 46,800s) -> outside 12h SSD window
            tp_over = tmp_path / "over12h.jsonl"
            _write_jsonl(
                tp_over,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T01:00:00Z",
                        "model": "gemini-4-carbon-medium",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 45_000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T14:00:00Z",  # 46,800s > 43,200s
                        "model": "gemini-4-carbon-medium",
                        "input_tokens": 4_000,
                        "cache_read_tokens": 46_000,
                    },
                ],
            )
            res_over = tm.analyze_transcript(transcript_path=tp_over, db_path=db, include_quota=False, use_cooldowns=False)
            self.assertFalse(res_over["durable_ssd_hit"])
            self.assertEqual(res_over["durable_ssd_hits"], 0)
            self.assertEqual(res_over["recent_turns"][0]["status"], "TTL Risk")

            # 2. Non-SSD model (claude-opus-4-6) at 600s gap
            tp_non = tmp_path / "non_ssd.jsonl"
            _write_jsonl(
                tp_non,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:00Z",
                        "model": "claude-opus-4-6-thinking",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 45_000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:10:00Z",
                        "model": "claude-opus-4-6-thinking",
                        "input_tokens": 4_000,
                        "cache_read_tokens": 46_000,
                    },
                ],
            )
            res_non = tm.analyze_transcript(transcript_path=tp_non, db_path=db, include_quota=False, use_cooldowns=False)
            self.assertIsNone(res_non["durable_cache_ttl_s"])
            self.assertFalse(res_non["durable_ssd_hit"])

    def test_live_idle_gap_on_gemini_4_distinguishes_ram_vs_ssd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp) / "live_gap.jsonl"
            db = Path(tmp) / "stats.db"
            old_iso = (datetime.now(timezone.utc) - timedelta(seconds=600)).isoformat().replace("+00:00", "Z")
            _write_jsonl(
                tp,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": old_iso,
                        "model": "gemini-4-hydrogen-medium",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 45_000,
                        "output_tokens": 200,
                    }
                ],
            )
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=db,
                include_quota=False,
                include_live_idle_gap=True,
                use_cooldowns=False,
            )
            self.assertTrue(any("12h Durable SSD cache remains warm" in a for a in res["alerts"]))
            self.assertFalse(any("Expect cold-cache re-read on this turn." in a for a in res["alerts"]))

    def test_interactions_api_partial_prefix_update_not_false_flagged_as_prefix_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = tmp_path / "stats.db"

            # Mid-conversation instruction/tool update preserves 30,000 cached tokens (> 16,384 & 35.3% hit)
            tp_ok = tmp_path / "interactions_ok.jsonl"
            _write_jsonl(
                tp_ok,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:00Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 80_000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:10Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 55_000,
                        "cache_read_tokens": 30_000,
                    },
                ],
            )
            res_ok = tm.analyze_transcript(transcript_path=tp_ok, db_path=db, include_quota=False, use_cooldowns=False)
            self.assertFalse(res_ok["prefix_invalidation_detected"])
            self.assertIsNone(res_ok["cache_miss_attribution"])
            self.assertNotIn("prefix_mutation", res_ok["anomalies"])

            # Genuine severe cache bust (80,000 -> 4,000 cached tokens, 5% hit) still flags prefix_mutation
            tp_bust = tmp_path / "interactions_bust.jsonl"
            _write_jsonl(
                tp_bust,
                [
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:00Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 5_000,
                        "cache_read_tokens": 80_000,
                    },
                    {
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-10T10:00:10Z",
                        "model": "gemini-4-neon-high",
                        "input_tokens": 76_000,
                        "cache_read_tokens": 4_000,
                    },
                ],
            )
            res_bust = tm.analyze_transcript(transcript_path=tp_bust, db_path=db, include_quota=False, use_cooldowns=False)
            self.assertTrue(res_bust["prefix_invalidation_detected"])
            self.assertEqual(res_bust["cache_miss_attribution"]["cause"], "prefix_mutation")


if __name__ == "__main__":
    unittest.main()
