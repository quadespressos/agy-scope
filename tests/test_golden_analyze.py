"""Golden-output regression test for analyze_transcript.

A deterministic synthetic transcript is analysed and compared against
fixtures/golden_analyze.json. Any change to the metrics, alerts or result shape
fails this test; if the change is intended, regenerate with:

    UPDATE_GOLDEN=1 python3 -m unittest plugins/agy-scope/tests/test_golden_analyze.py
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import transcript_metrics as tm  # noqa: E402

GOLDEN = Path(__file__).resolve().parent / "fixtures" / "golden_analyze.json"
T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _planner(sec: int, model: str, inp: int, cached: int, out: int, tool: tuple[str, dict] | None = None) -> dict:
    row = {
        "type": "PLANNER_RESPONSE",
        "created_at": _ts(sec),
        "model": model,
        "input_tokens": inp,
        "cache_read_tokens": cached,
        "output_tokens": out,
    }
    if tool:
        row["tool_calls"] = [{"name": tool[0], "arguments": tool[1]}]
    return row


def build_rows() -> list[dict]:
    flash = "gemini-4-flash"
    rows: list[dict] = [{"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "<USER_REQUEST>Refactor the parser</USER_REQUEST>"}]
    # Warm, growing context with varied tools.
    ctx, sec = 20_000, 5
    for i in range(6):
        rows.append(_planner(sec, flash, 2_000, ctx, 300, ("view_file", {"AbsolutePath": f"/repo/mod{i % 2}.py"})))
        rows.append({"type": "TOOL_RESULT", "created_at": _ts(sec + 1), "tool_name": "view_file", "content": "x" * 2_000})
        ctx += 6_000
        sec += 10
    # Large tool dump.
    rows.append(_planner(sec, flash, 3_000, ctx, 250, ("run_command", {"CommandLine": "cat big.log"})))
    rows.append({"type": "TOOL_RESULT", "created_at": _ts(sec + 1), "tool_name": "run_command", "content": "y" * 60_000})
    sec += 15
    # Repeated identical tool call (loop signal) with a long gap and cache collapse.
    for _ in range(4):
        rows.append(_planner(sec, flash, 70_000, 0, 200, ("edit_file", {"Path": "/repo/parser.py"})))
        rows.append({"type": "TOOL_RESULT", "created_at": _ts(sec + 1), "tool_name": "edit_file", "content": "Command exited with code 1"})
        sec += 75
    # Model switch.
    rows.append(_planner(sec, "gemini-4-hydrogen-medium", 8_000, 62_000, 400, ("write_file", {"Path": "/repo/out.py"})))
    return rows


class GoldenAnalyze(unittest.TestCase):
    def _analyze(self) -> dict:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = Path(td) / "brain" / "golden-conv" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text("\n".join(json.dumps(r) for r in build_rows()) + "\n", encoding="utf-8")
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
        res.pop("path", None)
        return json.loads(json.dumps(res, sort_keys=True, default=str))

    def test_matches_golden(self) -> None:
        actual = self._analyze()
        self.assertEqual(self._analyze(), actual, "analysis must be deterministic")
        if os.environ.get("UPDATE_GOLDEN"):
            GOLDEN.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
        if actual != expected:
            changed = sorted(k for k in set(actual) | set(expected) if actual.get(k) != expected.get(k))
            self.fail(f"analyze_transcript output changed in: {changed}. Regenerate with UPDATE_GOLDEN=1 if intended.")

    def test_golden_exercises_key_signals(self) -> None:
        actual = self._analyze()
        self.assertTrue(actual["found"])
        self.assertTrue(actual["model_switches"], "fixture should contain a model switch")
        self.assertIn("tool_thrashing", actual["anomalies"])
        self.assertTrue(any(("bloat" in a.lower() or "context rot" in a.lower()) for a in actual["alerts"]))
        self.assertTrue(actual["recent_turns"])


if __name__ == "__main__":
    unittest.main()
