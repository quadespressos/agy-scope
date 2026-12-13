import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))

import transcript_metrics as tm  # noqa: E402


def _scan(**kw):
    base = dict(
        react_error_streak=0,
        invoke_subagent_in_window=0,
        saw_swarm_tool=False,
        saw_invoke_subagent=False,
        subagent_msg_count=0,
        steps_since_user=0,
    )
    return SimpleNamespace(**{**base, **kw})


def _walk(**kw):
    base = dict(recent_sigs=[], roi_tool_turns=0, roi_edit_turns=0, recent_turns=[])
    return SimpleNamespace(**{**base, **kw})


def _classify(scan=None, walk=None, **kw):
    args = dict(
        alerts=[],
        compaction_pending_turn=False,
        context_breakdown={},
        context_rot_alerted=False,
        effective_error_turns=0,
        mcp_server_breakdown=[],
        model_name="gemini-4-flash",
        prefix_invalidation_alerted=False,
        repeated_streak=0,
        repeated_tool="",
        session_cost=0.0,
        subagent_rollup={"subagents": []},
        t_level="",
        thrashing_detected=False,
        total_context=50_000,
    )
    args.update(kw)
    res = tm._classify_agentic_patterns(scan or _scan(), walk or _walk(), **args)
    return res, args["alerts"]


def _turns(inputs):
    return [{"input_tokens": n} for n in inputs]


class ClassifyAgenticPatterns(unittest.TestCase):
    def test_baseline_is_quiet_single_agent(self):
        res, alerts = _classify()
        self.assertEqual(res.anomalies, [])
        self.assertEqual(res.orchestration_pattern, "single_agent")
        self.assertEqual(alerts, [])

    def test_react_cascade_boundary_and_compaction_suppression(self):
        res, alerts = _classify(_scan(react_error_streak=3))
        self.assertIn("react_cascade", res.anomalies)
        self.assertTrue(any("ReAct error cascade" in a for a in alerts))
        self.assertNotIn("react_cascade", _classify(_scan(react_error_streak=2))[0].anomalies)
        self.assertNotIn(
            "react_cascade", _classify(_scan(react_error_streak=5), compaction_pending_turn=True)[0].anomalies
        )

    def test_tool_thrashing_alert_only_below_streak_four(self):
        res, alerts = _classify(thrashing_detected=True, repeated_streak=4)
        self.assertIn("tool_thrashing", res.anomalies)
        self.assertEqual(alerts, [], "streak>=4 is reported by the core alerts, not duplicated here")
        res, alerts = _classify(
            thrashing_detected=True, repeated_streak=2, effective_error_turns=2, repeated_tool="edit_file"
        )
        self.assertIn("tool_thrashing", res.anomalies)
        self.assertTrue(any("'edit_file'" in a for a in alerts))
        # thrashing flag alone, without a supporting streak/sigs/errors, is not enough
        self.assertNotIn("tool_thrashing", _classify(thrashing_detected=True)[0].anomalies)

    def test_parallel_collision_needs_two_concurrent(self):
        res, _ = _classify(_scan(invoke_subagent_in_window=2))
        self.assertIn("parallel_collision", res.anomalies)
        self.assertEqual(res.orchestration_pattern, "parallel")
        res, _ = _classify(_scan(invoke_subagent_in_window=1))
        self.assertNotIn("parallel_collision", res.anomalies)
        self.assertEqual(res.concurrent_subagents, 1)

    def test_swarm_pingpong_requires_cycle_and_climb(self):
        climbing = _walk(recent_turns=_turns([10_000, 12_000, 14_000, 16_000]))
        res, alerts = _classify(walk=climbing, repeated_streak=3)
        self.assertTrue(res.swarm_pingpong)
        self.assertTrue(any("ping-pong" in a for a in alerts))
        self.assertFalse(_classify(walk=climbing)[0].swarm_pingpong, "climb without a cycle signal")
        flat = _walk(recent_turns=_turns([10_000, 10_000, 10_000, 10_000]))
        self.assertFalse(_classify(walk=flat, repeated_streak=3)[0].swarm_pingpong)
        small = _walk(recent_turns=_turns([10_000, 10_100, 10_200, 10_300]))
        self.assertFalse(_classify(walk=small, repeated_streak=3)[0].swarm_pingpong, "net climb under 1000")

    def test_orchestration_precedence(self):
        self.assertEqual(_classify(_scan(saw_swarm_tool=True, invoke_subagent_in_window=2))[0].orchestration_pattern, "swarm")
        self.assertEqual(_classify(_scan(invoke_subagent_in_window=2))[0].orchestration_pattern, "parallel")
        self.assertEqual(_classify(_scan(saw_invoke_subagent=True))[0].orchestration_pattern, "coordinator")
        self.assertEqual(_classify(repeated_streak=4)[0].orchestration_pattern, "loop")
        self.assertEqual(_classify(_scan(steps_since_user=tm.DEFAULT_LOOP_STEPS))[0].orchestration_pattern, "loop")

    def test_tool_bloat_boundaries(self):
        self.assertIn("tool_bloat", _classify(context_breakdown={"mcp_tools": 8000})[0].anomalies)
        self.assertIn("tool_bloat", _classify(context_breakdown={"system_rules": 8000})[0].anomalies)
        self.assertIn("tool_bloat", _classify(mcp_server_breakdown=[{}] * 5)[0].anomalies)
        self.assertNotIn("tool_bloat", _classify(context_breakdown={"mcp_tools": 7999})[0].anomalies)

    def test_over_tiered_single_agent(self):
        walk = _walk(recent_turns=_turns([1, 2, 3]))
        res, alerts = _classify(walk=walk, model_name="gemini-4-carbon")
        self.assertIn("over_tiered", res.anomalies)
        self.assertTrue(res.model_tiering_advisory)
        self.assertIn(res.model_tiering_advisory, alerts)
        self.assertNotIn("over_tiered", _classify(walk=walk, model_name="gemini-4-flash")[0].anomalies)
        self.assertNotIn("over_tiered", _classify(walk=walk, model_name="gemini-4-carbon", total_context=60_000)[0].anomalies)
        self.assertNotIn(
            "over_tiered",
            _classify(walk=walk, model_name="gemini-4-carbon", compaction_pending_turn=True)[0].anomalies,
        )
        self.assertNotIn(
            "over_tiered",
            _classify(walk=walk, model_name="gemini-4-neon-medium", t_level="medium")[0].anomalies,
        )
        res_hi, _ = _classify(walk=walk, model_name="gemini-4-neon-high", t_level="high")
        self.assertIn("over_tiered", res_hi.anomalies)
        self.assertIn("Hydrogen/Flash", res_hi.model_tiering_advisory)
        self.assertIn("Medium thinking", res_hi.model_tiering_advisory)


class IterJsonlBackward(unittest.TestCase):
    def _write(self, td, data: bytes) -> Path:
        p = Path(td) / "t.jsonl"
        p.write_bytes(data)
        return p

    def test_reverse_order_across_tiny_chunks_unicode_and_crlf(self):
        rows = [{"i": i, "s": "héllo ✓ " * (i % 5 + 1)} for i in range(60)]
        data = b"\r\n".join(json.dumps(r, ensure_ascii=False).encode("utf-8") for r in rows) + b"\r\n"
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, data)
            for initial, maxb in ((7, 16), (64, 64), (1, 3), (4096, 4096)):
                got = list(tm.iter_jsonl_backward(p, initial_bytes=initial, max_bytes=maxb))
                self.assertEqual(got, list(reversed(rows)), (initial, maxb))

    def test_no_trailing_newline_and_blank_lines(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, b'{"a": 1}\n\n   \n{"a": 2}')
            self.assertEqual([r["a"] for r in tm.iter_jsonl_backward(p, initial_bytes=4, max_bytes=8)], [2, 1])

    def test_partial_last_line_skipped_and_counted(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, b'{"a": 1}\n{"a": 2}\n{"a": 3, "b": "unfini')
            stats: dict[str, int] = {}
            got = list(tm.iter_jsonl_backward(p, initial_bytes=8, max_bytes=16, stats=stats))
            self.assertEqual([r["a"] for r in got], [2, 1])
            self.assertEqual(stats, {"malformed": 1})

    def test_non_dict_json_is_skipped_but_not_malformed(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, b'[1, 2]\n"str"\n{"a": 1}\n42\n')
            stats: dict[str, int] = {}
            self.assertEqual(list(tm.iter_jsonl_backward(p, stats=stats)), [{"a": 1}])
            self.assertEqual(stats, {})

    def test_empty_missing_and_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            empty = self._write(td, b"")
            self.assertEqual(list(tm.iter_jsonl_backward(empty)), [])
            self.assertEqual(list(tm.iter_jsonl_backward(Path(td) / "missing.jsonl")), [])
            real = Path(td) / "real.jsonl"
            real.write_bytes(b'{"a": 1}\n')
            link = Path(td) / "link.jsonl"
            link.symlink_to(real)
            self.assertEqual(list(tm.iter_jsonl_backward(link)), [])

    def test_invalid_utf8_does_not_raise(self):
        with tempfile.TemporaryDirectory() as td:
            p = self._write(td, b'{"a": "\xff\xfe"}\n{"a": 2}\n')
            got = list(tm.iter_jsonl_backward(p))
            self.assertEqual(got[0], {"a": 2})
            self.assertEqual(len(got), 2)


class MalformedLinesDegraded(unittest.TestCase):
    def _analyze(self, garbage_lines: int):
        rows = [
            json.dumps({"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z"}),
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-02T10:00:05Z",
                    "model": "gemini-4-flash",
                    "input_tokens": 5000,
                    "cache_read_tokens": 45000,
                    "output_tokens": 400,
                }
            ),
        ] + ["{not json"] * garbage_lines
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "brain" / "c1" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text("\n".join(rows) + "\n", encoding="utf-8")
            return tm.analyze_transcript(
                transcript_path=tp, db_path=Path(td) / "s.db", include_quota=False, hook_mode=True
            )

    def test_single_bad_line_is_tolerated(self):
        res = self._analyze(1)
        self.assertEqual(res["degraded"], [])
        self.assertFalse(res["context_health_summary"]["degraded"])

    def test_several_bad_lines_flag_format_drift(self):
        res = self._analyze(3)
        self.assertEqual(res["degraded"], ["malformed_lines"])
        self.assertTrue(res["context_health_summary"]["degraded"])
        self.assertEqual(res["total_context_tokens"], 50_000, "good lines are still analysed")


class TokenMisuseAndProgressSuppression(unittest.TestCase):
    def _run_rows(self, rows: list[dict]):
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td) / "brain" / "c-misuse" / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            return tm.analyze_transcript(
                transcript_path=tp, db_path=Path(td) / "s.db", include_quota=False, hook_mode=True
            )

    def test_output_spike_ratio_and_absolute(self):
        walk_ratio = _walk(
            recent_turns=[
                {"output_tokens": 500},
                {"output_tokens": 600},
                {"output_tokens": 550},
                {"output_tokens": 9_000},
            ]
        )
        res, alerts = _classify(walk=walk_ratio)
        self.assertIn("output_spike", res.anomalies)
        self.assertTrue(any(a.startswith("Output spike:") for a in alerts))

        walk_abs = _walk(recent_turns=[{"output_tokens": 16_500}])
        res_abs, _ = _classify(walk=walk_abs)
        self.assertIn("output_spike", res_abs.anomalies)

        walk_ok = _walk(
            recent_turns=[
                {"output_tokens": 4_000},
                {"output_tokens": 4_500},
                {"output_tokens": 4_200},
                {"output_tokens": 8_500},
            ]
        )
        res_ok, _ = _classify(walk=walk_ok)
        self.assertNotIn("output_spike", res_ok.anomalies)

    def test_no_progress_spin_same_target_and_verbose_no_tool(self):
        walk_same = _walk(
            recent_turn_signals=[
                {"sig": "edit_file:/repo/a.py", "is_edit": True, "output_tokens": 1_200},
                {"sig": "view_file:/repo/a.py", "is_edit": False, "output_tokens": 200},
                {"sig": "edit_file:/repo/a.py", "is_edit": True, "output_tokens": 1_200},
                {"sig": "edit_file:/repo/a.py", "is_edit": True, "output_tokens": 1_200},
            ]
        )
        res_same, alerts_same = _classify(walk=walk_same, repeated_streak=2)
        self.assertIn("no_progress_spin", res_same.anomalies)
        self.assertTrue(any(a.startswith("Spinning / no-progress rewrites:") for a in alerts_same))

        walk_notool = _walk(
            recent_turn_signals=[
                {"sig": "", "is_edit": False, "output_tokens": 2_600},
                {"sig": "", "is_edit": False, "output_tokens": 2_600},
                {"sig": "", "is_edit": False, "output_tokens": 2_600},
            ]
        )
        res_notool, _ = _classify(walk=walk_notool)
        self.assertIn("no_progress_spin", res_notool.anomalies)

    def test_active_forward_progress_suppresses_false_positive_runaway_loop(self):
        rows = [{"type": "USER_EXPLICIT", "created_at": "2026-12-02T10:00:00Z"}]
        for i in range(28):
            rows.append(
                {
                    "type": "PLANNER_RESPONSE",
                    "created_at": f"2026-12-02T10:00:{10 + i:02d}Z",
                    "model": "gemini-4-hydrogen-medium",
                    "input_tokens": 2_000,
                    "cache_read_tokens": 35_000,
                    "output_tokens": 350,
                    "tool_calls": [{"name": "edit_file", "arguments": {"Path": f"/repo/mod_{i % 5}.py"}}],
                }
            )
        res = self._run_rows(rows)
        self.assertFalse(any(a.startswith("Runaway-loop warning:") for a in res["alerts"]))
        self.assertNotEqual(res["orchestration_pattern"], "loop")


if __name__ == "__main__":
    unittest.main()
