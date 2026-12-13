"""Tests for TPU/vLLM/SGLang-inspired telemetry: local engine pricing, prefill/decode profiling, and prefix sharing."""

import sys
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401

sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import latency_breakdown as lb  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class InferenceEngineInsightsTests(unittest.TestCase):
    def test_local_engine_pricing_is_zero_cost(self) -> None:
        for model in (
            "vllm/qwen-3-32b",
            "sglang/deepseek-v4",
            "litert-lm/gemma-4",
            "ollama/llama-4",
            "http://localhost:8000/v1/models/test",
        ):
            self.assertTrue(pc.is_local_model(model), model)
            cost, savings, tier = pc.estimate_turn_cost(model, 10_000, 50_000, 1_000, lambda: [])
            self.assertEqual(cost, 0.0, model)
            self.assertEqual(savings, 0.0, model)
            self.assertEqual(tier, "Local / Self-Hosted ($0)", model)

        self.assertFalse(pc.is_local_model("gemini-4-hydrogen-medium"))

    def test_latency_inference_profile_prefill_decode_and_rehydration(self) -> None:
        nodes = [
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-11T10:00:00Z",
                "input_tokens": 45_000,
                "cache_read_tokens": 0,
                "output_tokens": 200,
            },
            {
                "type": "GENERIC",
                "created_at": "2026-12-11T10:00:25Z",  # 25s prefill-bound
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-11T10:06:00Z",  # >300s after previous planner response
                "input_tokens": 1_200,
                "cache_read_tokens": 45_000,
                "output_tokens": 2_200,
            },
            {
                "type": "GENERIC",
                "created_at": "2026-12-11T10:06:10Z",  # 10s decode-bound + rehydration hit
            },
        ]
        res = lb.analyze_latency(nodes)
        prof = res["inference_profile"]
        self.assertEqual(prof["prefill_bound_turns"], 1)
        self.assertEqual(prof["prefill_bound_s"], 25.0)
        self.assertEqual(prof["decode_bound_turns"], 1)
        self.assertEqual(prof["decode_bound_s"], 10.0)
        self.assertEqual(prof["rehydration_hits"], 1)
        self.assertEqual(prof["dominant_bottleneck"], "prefill")
        report = lb.format_report(res)
        self.assertIn("Inference profile (prefill):", report)
        self.assertIn("1 tiered-cache rehydration hits", report)

    def test_cross_agent_prefix_sharing_summary(self) -> None:
        subagents = [
            {"model": "gemini-4-hydrogen-low", "cache_hit_pct": 88.5, "total_context": 40_000},
            {"model": "gemini-4-hydrogen-medium", "cache_hit_pct": 62.0, "total_context": 30_000},
            {"model": "gemini-4-neon-high", "cache_hit_pct": 5.0, "total_context": 25_000},
        ]
        summary = tm._summarize_prefix_sharing(subagents, "gemini-4-hydrogen-high")
        self.assertEqual(summary["workers"], 3)
        self.assertEqual(summary["warm_prefix_workers"], 2)
        self.assertEqual(summary["cold_prefix_workers"], 1)
        self.assertEqual(summary["same_model_workers"], 2)

    def test_best_fork_point_recommendation(self) -> None:
        recent_turns = [
            {"turn": 4, "status": "Warning", "total_context_tokens": 160_000, "cache_hit_pct": 12.0, "created_at": "2026-12-11T10:04:00Z"},
            {"turn": 3, "status": "Warm", "total_context_tokens": 135_000, "cache_hit_pct": 85.0, "created_at": "2026-12-11T10:03:00Z"},
            {"turn": 2, "status": "Healthy", "total_context_tokens": 60_000, "cache_hit_pct": 92.0, "created_at": "2026-12-11T10:02:00Z"},
            {"turn": 1, "status": "Healthy", "total_context_tokens": 20_000, "cache_hit_pct": 0.0, "created_at": "2026-12-11T10:01:00Z"},
        ]
        fp = tm._recommend_best_fork_point(
            recent_turns,
            compaction_ceiling=200_000,
            context_pct=80.0,
            repeated_streak=0,
            zero_cache_streak=0,
        )
        self.assertIsNotNone(fp)
        assert fp is not None
        self.assertEqual(fp["turn"], 2)
        self.assertEqual(fp["total_context_tokens"], 60_000)

        healthy_fp = tm._recommend_best_fork_point(
            [recent_turns[2], recent_turns[3]],
            compaction_ceiling=200_000,
            context_pct=30.0,
            repeated_streak=0,
            zero_cache_streak=0,
        )
        self.assertIsNone(healthy_fp)


if __name__ == "__main__":
    unittest.main()
