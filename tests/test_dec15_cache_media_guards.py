"""Tests for Dec 15 Antigravity KV-cache & multimodal bloat guards."""

from __future__ import annotations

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
import _isolated_env  # noqa: E402,F401
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import hook_runner  # noqa: E402
import transcript_metrics as tm  # noqa: E402

T0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)


def _ts(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_transcript(td: str, conv_id: str, rows: list[dict]) -> Path:
    tp = Path(td) / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    tp.parent.mkdir(parents=True, exist_ok=True)
    tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return tp


def _extract_hook_msg(hook_out: dict) -> str:
    steps = hook_out.get("injectSteps") or []
    if not steps:
        return ""
    sm = steps[0].get("systemMessage") or {}
    return str(sm.get("systemMessage") or "")


class TestPlanExecuteSplitModelGuard(unittest.TestCase):
    def test_exit_plan_mode_followed_by_cold_model_switch_flags_split_wipe(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Plan and implement feature X"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "gemini-4-neon-high",
                "input_tokens": 5_000,
                "cache_read_tokens": 60_000,
                "output_tokens": 400,
                "tool_calls": [{"name": "exit_plan_mode", "arguments": {}}],
            },
            {
                "type": "TOOL_RESULT",
                "created_at": _ts(11),
                "tool_name": "exit_plan_mode",
                "content": "Plan approved.",
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(20),
                "model": "gemini-4-flash",
                "input_tokens": 68_000,
                "cache_read_tokens": 0,
                "output_tokens": 300,
                "tool_calls": [{"name": "edit_file", "arguments": {"Path": "/repo/app.py"}}],
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_HOME": td, "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1"},
        ):
            tp = _write_transcript(td, "split-wipe-conv", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            lms = res["latest_model_switch"]
            self.assertIsNotNone(lms)
            self.assertTrue(lms.get("plan_execute_split_wipe"))
            self.assertEqual(lms.get("rebilled_tokens"), 68_000)
            self.assertEqual(lms.get("plan_mode_tool"), "exit_plan_mode")
            self.assertEqual(res["cache_miss_attribution"]["cause"], "plan_execute_split_model")
            self.assertEqual(res["why_changed"]["kind"], "plan_execute_split_wipe")

            split_alerts = [a for a in res["alerts"] if "Plan/Execute split-model KV-cache wipe" in a]
            self.assertEqual(len(split_alerts), 1, f"Expected split-model wipe alert, got: {res['alerts']}")
            self.assertIn("68,000", split_alerts[0])
            self.assertIn("same model", split_alerts[0].lower())

            # Verify PreInvocation hook surfaces it even on invocationNum=2.
            hook_out = hook_runner.handle_pre_invocation(
                {
                    "conversationId": "split-wipe-conv",
                    "transcriptPath": str(tp),
                    "invocationNum": 2,
                }
            )
            msg = _extract_hook_msg(hook_out)
            self.assertIn("Plan/Execute split-model KV-cache wipe", msg)

    def test_normal_model_switch_without_plan_mode_not_flagged_as_split_wipe(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Refactor module"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "gemini-4-neon-high",
                "input_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "output_tokens": 200,
                "tool_calls": [{"name": "read_file", "arguments": {"Path": "/repo/a.py"}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(20),
                "model": "gemini-4-flash",
                "input_tokens": 56_000,
                "cache_read_tokens": 0,
                "output_tokens": 200,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = _write_transcript(td, "normal-switch-conv", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            self.assertNotIn("plan_execute_split_wipe", res["latest_model_switch"])
            self.assertFalse(any("Plan/Execute split-model" in a for a in res["alerts"]))
            self.assertTrue(any("Model/effort switch detected" in a for a in res["alerts"]))

    def test_plan_mode_switch_with_warm_cache_not_flagged_as_split_wipe(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Plan feature"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "gemini-4-neon-high",
                "input_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "output_tokens": 200,
                "tool_calls": [{"name": "enter_plan_mode", "arguments": {}}],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(20),
                "model": "gemini-4-flash",
                "input_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "output_tokens": 200,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = _write_transcript(td, "warm-plan-switch-conv", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            self.assertNotIn("plan_execute_split_wipe", res["latest_model_switch"])
            self.assertFalse(any("Plan/Execute split-model" in a for a in res["alerts"]))


class TestColdResumeLargeThreadGuard(unittest.TestCase):
    def test_live_cold_resume_large_thread_emits_warning(self) -> None:
        old_ts = (datetime.now(timezone.utc) - timedelta(seconds=420)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [
            {"type": "USER_EXPLICIT", "created_at": old_ts, "content": "Continue big refactor"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": old_ts,
                "model": "claude-opus-4-6",
                "input_tokens": 10_000,
                "cache_read_tokens": 210_000,
                "output_tokens": 300,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_HOME": td, "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1"},
        ):
            tp = _write_transcript(td, "cold-resume-live", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_live_idle_gap=True,
                include_quota=False,
                hook_mode=True,
            )
            cold_alerts = [a for a in res["alerts"] if a.startswith("Cold resume on large thread:")]
            self.assertEqual(len(cold_alerts), 1, f"Expected cold-resume alert, got: {res['alerts']}")
            self.assertIn("/compact", cold_alerts[0])
            self.assertIn("300K-500K", cold_alerts[0])

            hook_out = hook_runner.handle_pre_invocation(
                {
                    "conversationId": "cold-resume-live",
                    "transcriptPath": str(tp),
                    "invocationNum": 1,
                }
            )
            self.assertIn("Cold resume on large thread:", _extract_hook_msg(hook_out))

    def test_completed_turn_cold_resume_large_thread_emits_warning(self) -> None:
        rows = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Big session"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "claude-opus-4-6",
                "input_tokens": 10_000,
                "cache_read_tokens": 195_000,
                "output_tokens": 250,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(360),
                "model": "claude-opus-4-6",
                "input_tokens": 215_000,
                "cache_read_tokens": 0,
                "output_tokens": 250,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = _write_transcript(td, "cold-resume-turn", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            self.assertTrue(any(a.startswith("Cold resume on large thread:") for a in res["alerts"]))

    def test_no_cold_resume_warning_below_thresholds(self) -> None:
        # 1) Gap < 300s at 250K tokens -> no warning.
        rows_short_gap = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Short gap"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "claude-opus-4-6",
                "input_tokens": 10_000,
                "cache_read_tokens": 240_000,
                "output_tokens": 200,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(250),
                "model": "claude-opus-4-6",
                "input_tokens": 255_000,
                "cache_read_tokens": 0,
                "output_tokens": 200,
            },
        ]
        # 2) Gap >= 300s at 150K tokens (< 200K) -> no warning.
        rows_small_ctx = [
            {"type": "USER_EXPLICIT", "created_at": _ts(0), "content": "Small ctx"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "claude-opus-4-6",
                "input_tokens": 10_000,
                "cache_read_tokens": 140_000,
                "output_tokens": 200,
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(400),
                "model": "claude-opus-4-6",
                "input_tokens": 155_000,
                "cache_read_tokens": 0,
                "output_tokens": 200,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp1 = _write_transcript(td, "short-gap", rows_short_gap)
            res1 = tm.analyze_transcript(transcript_path=tp1, db_path=Path(td) / "s1.db", include_quota=False, hook_mode=True)
            self.assertFalse(any(a.startswith("Cold resume on large thread:") for a in res1["alerts"]))

            tp2 = _write_transcript(td, "small-ctx", rows_small_ctx)
            res2 = tm.analyze_transcript(transcript_path=tp2, db_path=Path(td) / "s2.db", include_quota=False, hook_mode=True)
            self.assertFalse(any(a.startswith("Cold resume on large thread:") for a in res2["alerts"]))


class TestInlineMediaBloatGuard(unittest.TestCase):
    def test_inline_media_bloat_triggers_at_4mib_and_surfaces_in_pre_invocation(self) -> None:
        chunk_b64 = "A" * (2 * 1024 * 1024 + 200_000)  # ~2.2 MiB each -> ~4.4 MiB total
        rows = [
            {
                "type": "USER_EXPLICIT",
                "created_at": _ts(0),
                "content": [
                    {"type": "text", "text": "Inspect these screenshots"},
                    {"inline_data": {"mime_type": "image/png", "data": chunk_b64}},
                ],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "gemini-4-flash",
                "input_tokens": 4_000,
                "cache_read_tokens": 20_000,
                "output_tokens": 150,
            },
            {
                "type": "TOOL_RESULT",
                "created_at": _ts(15),
                "tool_name": "take_screenshot",
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": chunk_b64}},
                ],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(25),
                "model": "gemini-4-flash",
                "input_tokens": 5_000,
                "cache_read_tokens": 24_000,
                "output_tokens": 150,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {"ANTIGRAVITY_HOME": td, "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1"},
        ):
            tp = _write_transcript(td, "media-bloat-conv", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            self.assertEqual(res.get("inline_media_count"), 2)
            self.assertEqual(res.get("inline_media_bytes"), len(chunk_b64) * 2)
            media_alerts = [a for a in res["alerts"] if a.startswith("Inline media bloat:")]
            self.assertEqual(len(media_alerts), 1, f"Expected inline media bloat alert, got: {res['alerts']}")
            self.assertIn("47-59s", media_alerts[0])
            self.assertIn("/compact", media_alerts[0])

            hook_out = hook_runner.handle_pre_invocation(
                {
                    "conversationId": "media-bloat-conv",
                    "transcriptPath": str(tp),
                    "invocationNum": 2,
                }
            )
            self.assertIn("Inline media bloat:", _extract_hook_msg(hook_out))

    def test_inline_media_below_4mib_tracks_bytes_without_warning(self) -> None:
        small_b64 = "B" * (1024 * 1024)  # 1 MiB (< 4 MiB)
        rows = [
            {
                "type": "USER_EXPLICIT",
                "created_at": _ts(0),
                "content": [
                    {"type": "text", "text": "Small screenshot"},
                    {"inline_data": {"mime_type": "image/png", "data": small_b64}},
                ],
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": _ts(10),
                "model": "gemini-4-flash",
                "input_tokens": 3_000,
                "cache_read_tokens": 10_000,
                "output_tokens": 120,
            },
        ]
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": td}):
            tp = _write_transcript(td, "media-small-conv", rows)
            res = tm.analyze_transcript(
                transcript_path=tp,
                db_path=Path(td) / "stats.db",
                include_quota=False,
                hook_mode=True,
            )
            self.assertEqual(res.get("inline_media_count"), 1)
            self.assertEqual(res.get("inline_media_bytes"), len(small_b64))
            self.assertFalse(any(a.startswith("Inline media bloat:") for a in res["alerts"]))


if __name__ == "__main__":
    unittest.main()
