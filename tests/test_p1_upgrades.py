import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import mcp_server  # noqa: E402
import transcript_metrics as tm  # noqa: E402


class TestP1Upgrades(unittest.TestCase):
    def test_top_context_eaters_ranks_files_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            nodes = [
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:00Z",
                    "toolCalls": [
                        {"name": "read_file", "args": {"Path": "/repo/src/huge.py"}},
                        {"name": "run_command", "args": {"CommandLine": "npm test -- --watch=false"}},
                    ],
                },
                {"type": "TOOL_RESULT", "created_at": "2026-12-07T10:00:01Z", "content": "a" * 12000},
                {"type": "TOOL_RESULT", "created_at": "2026-12-07T10:00:02Z", "content": "b" * 40000},
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            eaters = tm.compute_top_context_eaters(tp, limit=5)
            self.assertEqual(len(eaters), 2)
            self.assertIn("npm test", eaters[0]["label"])
            self.assertEqual(eaters[0]["tokens"], 10000)
            self.assertEqual(eaters[1]["label"], "read_file: huge.py")
            self.assertEqual(eaters[1]["tokens"], 3000)

    def test_dashboard_includes_top_context_eaters(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tp = home / "brain" / "conv-eater" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            nodes = [
                {"type": "USER_EXPLICIT", "created_at": "2026-12-07T10:00:00Z"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:01Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 5000,
                    "cache_read_tokens": 20000,
                    "output_tokens": 300,
                    "toolCalls": [{"name": "read_file", "args": {"Path": "/repo/big.ts"}}],
                },
                {"type": "TOOL_RESULT", "created_at": "2026-12-07T10:00:02Z", "content": "x" * 16000},
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                res = mcp_server._handle_tool_call("app_get_dashboard", {"transcript_path": str(tp)})
                eaters = res["structuredContent"]["top_context_eaters"]
                self.assertTrue(any(e["label"] == "read_file: big.ts" for e in eaters))
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_personal_roi_aggregates_recent_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tp = home / "brain" / "conv-roi" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True, exist_ok=True)
            nodes = [
                {"type": "USER_EXPLICIT", "created_at": "2026-12-07T10:00:00Z", "content": "Audit"},
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:05Z",
                    "model": "gemini-4-neon-medium",
                    "input_tokens": 2000,
                    "cache_read_tokens": 48000,
                    "output_tokens": 400,
                },
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            orig_homes = tm.candidate_antigravity_homes
            tm.candidate_antigravity_homes = lambda: [home]
            try:
                roi = tm.compute_personal_roi(days=7, max_sessions=5)
                self.assertEqual(roi["sessions_analyzed"], 1)
                self.assertEqual(roi["total_turns"], 1)
                self.assertGreater(roi["total_cache_savings_usd"], 0.0)
                self.assertGreater(roi["avg_cache_hit_pct"], 90.0)
            finally:
                tm.candidate_antigravity_homes = orig_homes

    def test_viewer_html_p1_elements_present(self) -> None:
        html = (ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn('id="cacheTtlFill"', html)
        self.assertIn('id="topEatersCard"', html)
        self.assertIn('id="parentCrumb"', html)
        self.assertIn('id="backToParentBtn"', html)
        self.assertIn('id="copyCompactBtn"', html)
        self.assertIn("<textarea class=\"handoff-pre handoff-textarea\" id=\"handoffText\"", html)
        self.assertIn("saveUiPref(", html)
        self.assertIn("copyTextWithFallback(", html)
        self.assertIn("execCommand('copy')", html)

    def test_top_context_eaters_strips_quotes_and_newlines(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "transcript.jsonl"
            nodes = [
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-07T10:00:00Z",
                    "toolCalls": [
                        {"name": "read_file", "args": {"Path": '"/repo/favorite_case_studies.md"'}},
                        {"name": "run_command", "args": {"CommandLine": "python3 -c '\\nimport sys\\nprint(1)'"}},
                    ],
                },
                {"type": "TOOL_RESULT", "created_at": "2026-12-07T10:00:01Z", "content": "a" * 4000},
                {"type": "TOOL_RESULT", "created_at": "2026-12-07T10:00:02Z", "content": "b" * 8000},
            ]
            tp.write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")
            eaters = tm.compute_top_context_eaters(tp, limit=5)
            labels = [e["label"] for e in eaters]
            self.assertIn("read_file: favorite_case_studies.md", labels)
            self.assertIn("run_command: python3 -c ' import sys print(1)'", labels)


if __name__ == "__main__":
    unittest.main()
