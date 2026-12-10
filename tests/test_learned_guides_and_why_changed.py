import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import telemetry_learner as tl
import transcript_metrics as tm


class TestLearnedGuidesAndWhyChanged(unittest.TestCase):
    def test_compaction_guides_pool_effort_variants_and_median(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "stats.db"
            tl.record_model_ceiling_observation(
                "gemini-4-neon-high", 410_000, pre_compaction_tokens=410_000, db_path=db_path
            )
            tl.record_model_ceiling_observation(
                "gemini-4-neon-medium", 440_000, pre_compaction_tokens=440_000, db_path=db_path
            )
            tl.record_model_ceiling_observation(
                "gemini-4-neon-low", 420_000, pre_compaction_tokens=420_000, db_path=db_path
            )
            guides = tl.get_compaction_guides("gemini-4-neon-high", 512_000, db_path=db_path)
            self.assertEqual(guides["pool_key"], "gemini-4-neon")
            self.assertEqual(guides["observed_compaction_tokens"], 420_000)
            self.assertEqual(guides["getting_heavy_tokens"], 315_000)
            self.assertGreaterEqual(guides["compaction_samples"], 3)

    def test_fullness_tier_and_replies_left(self) -> None:
        self.assertEqual(tm._fullness_tier(100_000, 420_000, 315_000), "Plenty of room")
        self.assertEqual(tm._fullness_tier(220_000, 420_000, 315_000), "Past halfway")
        self.assertEqual(tm._fullness_tier(330_000, 420_000, 315_000), "Getting close to compact")
        self.assertEqual(tm._fullness_tier(380_000, 420_000, 315_000), "Nearly full")
        self.assertEqual(tm._fullness_tier(450_000, 420_000, 315_000), "Past window")

        turns = [{"delta_tokens": 10_000}, {"delta_tokens": 20_000}, {"delta_tokens": 15_000}]
        self.assertEqual(tm._estimate_replies_left(turns, 150_000), 10)

    def test_payload_chips_and_why_changed(self) -> None:
        node = {
            "parts": [{"inlineData": {"mimeType": "image/png", "data": "abc"}}],
            "toolCalls": [
                {"name": "read_file", "result": "x" * 16384},
                {"name": "edit_file", "result": "ok"},
            ],
        }
        chips = tm._extract_turn_payload_chips(node)
        self.assertIn("1 image", chips)
        self.assertIn("read_file 16 KB", chips)
        self.assertIn("edit_file", chips)

        # Steady turn -> None
        steady = [
            {"total_context_tokens": 50_000, "cache_read_tokens": 45_000, "delta_tokens": 3_000},
            {"total_context_tokens": 53_000, "cache_read_tokens": 48_000, "delta_tokens": 3_000},
        ]
        self.assertIsNone(tm._compute_why_changed(steady, latest_model_switch=None, gap_threshold=40.0))

        # Image spike -> spike note
        spike = [
            {"total_context_tokens": 50_000, "cache_read_tokens": 45_000, "delta_tokens": 3_000},
            {
                "total_context_tokens": 74_800,
                "cache_read_tokens": 45_000,
                "delta_tokens": 24_800,
                "payload_chips": ["1 image", "read_file 16 KB"],
            },
        ]
        why = tm._compute_why_changed(spike, latest_model_switch=None, gap_threshold=40.0)
        self.assertIsNotNone(why)
        self.assertEqual(why["kind"], "spike")
        self.assertIn("1 image", why["title"])

        # Cooldown -> cooldown note
        cooldown = [
            {"total_context_tokens": 50_000, "cache_read_tokens": 45_000, "delta_tokens": 3_000},
            {"total_context_tokens": 52_000, "cache_read_tokens": 0, "delta_tokens": 2_000, "gap_seconds": 65.0},
        ]
        why_cd = tm._compute_why_changed(cooldown, latest_model_switch=None, gap_threshold=40.0)
        self.assertEqual(why_cd["kind"], "cooldown")

    def test_viewer_html_inline_scripts_parse_cleanly(self) -> None:
        import re
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        viewer_path = Path(__file__).resolve().parent.parent / "ui" / "viewer.html"
        html = viewer_path.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 1)
        with tempfile.TemporaryDirectory() as tmp:
            for idx, body in enumerate(scripts):
                js_path = Path(tmp) / f"script_{idx}.js"
                js_path.write_text(body, encoding="utf-8")
                res = subprocess.run([node, "--check", str(js_path)], capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, msg=f"viewer.html script {idx} syntax error:\n{res.stderr}")


if __name__ == "__main__":
    unittest.main()
