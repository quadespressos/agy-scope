import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401
sys.path.insert(0, str(ROOT / "scripts"))

import doctor  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import transcript_metrics as tm  # noqa: E402

_NO_HOMES = lambda: []  # noqa: E731


class TestModelDeprecations(unittest.TestCase):
    def test_argon_deprecation(self) -> None:
        for model in ("gemini-4-argon", "gemini-4-argon-high", "GEMINI-4-ARGON"):
            info = pc.get_model_deprecation_info(model)
            self.assertIsNotNone(info, model)
            assert info is not None
            self.assertEqual(info["model"], "gemini-4-argon")
            self.assertEqual(info["status"], "deprecated")
            self.assertEqual(info["shutdown_date"], "2026-12-15")
            self.assertEqual(info["replacement"], "gemini-4-carbon")
            self.assertTrue(info["auto_routes"])
            self.assertIn("2026-12-15", info["message"])

    def test_gemini_25_deprecations_and_flash_lite_exclusion(self) -> None:
        for model in ("gemini-2.5-pro", "gemini-2.5-pro-medium", "gemini-2.5-pro-preview-06-05", "gemini-2.5-flash"):
            info = pc.get_model_deprecation_info(model)
            self.assertIsNotNone(info, model)
            assert info is not None
            self.assertEqual(info["status"], "deprecated")
            self.assertEqual(info["shutdown_date"], "2026-12-01")
            self.assertEqual(info["replacement"], "gemini-3.8-flash")
            self.assertTrue(info["auto_routes"])

        # gemini-2.5-flash-lite remains supported and must not be flagged
        self.assertIsNone(pc.get_model_deprecation_info("gemini-2.5-flash-lite"))

    def test_current_models_not_flagged_and_copy_returned(self) -> None:
        for model in (
            "",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-4-neon",
            "gemini-3.8-flash",
            "gemini-transcribe-1",
            "gemini-nano-banana-3",
            "gemini-omni-1.2-flash",
            "genie-4",
            "claude-opus-4-6",
        ):
            self.assertIsNone(pc.get_model_deprecation_info(model), model)

        first = pc.get_model_deprecation_info("gemini-4-argon")
        assert first is not None
        first["replacement"] = "mutated"
        second = pc.get_model_deprecation_info("gemini-4-argon")
        assert second is not None
        self.assertEqual(second["replacement"], "gemini-4-carbon")


class TestDec2026PricingAlignment(unittest.TestCase):
    def test_dec_2026_models_resolve_accurately(self) -> None:
        expected = {
            "gemini-3.8-flash": (0.75, 0.075, 3.75, "Gemini 3.8 Flash"),
            "gemini-3.5-flash-lite": (0.30, 0.03, 2.50, "Gemini 3.5 Flash-Lite"),
            "gemini-omni-1.2-flash": (1.50, 0.15, 9.00, "Gemini Omni 1.2 Flash"),
            "gemini-transcribe-1": (1.25, 0.125, 7.50, "Gemini Transcribe 1"),
            "gemini-transcribe-live-1": (2.50, 0.25, 15.00, "Gemini Transcribe Live 1"),
            "gemini-nano-banana-3": (1.50, 0.15, 7.50, "Gemini Nano Banana 3"),
            "genie-4": (1.50, 0.15, 9.00, "Genie 4"),
            "gemini-4-hydrogen-medium": (1.50, 0.075, 7.50, "Gemini 4 Hydrogen"),
            "gemini-4-carbon": (4.00, 0.20, 20.00, "Gemini 4 Carbon/Argon"),
            "gemini-4-neon": (3.00, 0.15, 15.00, "Gemini 4 Neon"),
        }
        for model, rates in expected.items():
            self.assertEqual(pc._resolve_pricing(model, _NO_HOMES), rates, model)

    def test_omni_flash_not_misclassified_as_generic_flash(self) -> None:
        cost, _, tier = pc.estimate_turn_cost("gemini-omni-1.2-flash", 1_000_000, 0, 1_000_000, _NO_HOMES)
        self.assertEqual(tier, "Gemini Omni 1.2 Flash")
        self.assertAlmostEqual(cost, 10.50)


class TestDoctorDeprecationChecks(unittest.TestCase):
    def test_doctor_clean_when_only_current_models(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tp = home / "brain" / "conv-clean" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-4-hydrogen"}) + "\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"AGY_MODEL": "", "GEMINI_MODEL": ""}, clear=False), \
                 patch.object(tm, "candidate_antigravity_homes", return_value=[home]):
                report = doctor.run_doctor()
            dep = next(c for c in report["checks"] if c["name"] == "model_deprecations")
            self.assertEqual(dep["status"], "ok")

    def test_doctor_warns_on_env_and_transcript_and_pricing_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tp = home / "brain" / "conv-old" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            tp.write_text(
                json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-2.5-pro"}) + "\n",
                encoding="utf-8",
            )
            (home / "agy_scope_pricing.json").write_text(
                json.dumps({"gemini-2.5-flash": [0.30, 0.075, 2.50, "Legacy Flash"]}),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"AGY_MODEL": "gemini-4-argon"}, clear=False), \
                 patch.object(tm, "candidate_antigravity_homes", return_value=[home]):
                report = doctor.run_doctor()
            self.assertTrue(report["ok"])
            dep = next(c for c in report["checks"] if c["name"] == "model_deprecations")
            self.assertEqual(dep["status"], "warn")
            self.assertIn("gemini-4-argon", dep["detail"])
            self.assertIn("gemini-4-carbon", dep["detail"])
            self.assertIn("gemini-2.5-pro", dep["detail"])
            self.assertIn("gemini-2.5-flash", dep["detail"])
            self.assertIn("gemini-3.8-flash", dep["detail"])


if __name__ == "__main__":
    unittest.main()
