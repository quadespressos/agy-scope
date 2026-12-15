"""Wave 3 regressions: latency idle attribution, lazy import, tool-backend error rates, 3.10 ISO parsing."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import latency_breakdown as lb  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import worker_health as wh  # noqa: E402

BASE = 1_796_300_000.0


def _ts(off: float) -> str:
    return datetime.fromtimestamp(BASE + off, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _user(off: float) -> dict:
    # Real transcript shape: type USER_INPUT, source USER_EXPLICIT.
    return {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": _ts(off), "content": "<USER_REQUEST>go</USER_REQUEST>"}


class LatencyIdleTests(unittest.TestCase):
    def _check_sums(self, res: dict) -> None:
        self.assertLessEqual(sum(res["seconds_by_category"].values()), res["wall_s"] + len(res["seconds_by_category"]))
        self.assertLessEqual(sum(res["pct_by_category"].values()), 100.5)

    def test_gap_before_real_user_input_is_user_idle(self):
        # d322d415 shape: PLANNER_RESPONSE then a USER_INPUT ~4 days later was 99.2% model_thinking.
        nodes = [
            _user(0),
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": _ts(10)},
            {"type": "GENERIC", "source": "MODEL", "created_at": _ts(20)},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": _ts(30)},
            _user(30 + 332_365),
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": _ts(30 + 332_375)},
        ]
        res = lb.analyze_latency(nodes)
        sec = res["seconds_by_category"]
        self.assertEqual(sec["user_idle"], 332_365)
        # 10s after each user turn + 10s planner->generic... model time stays small.
        self.assertEqual(sec["model_thinking"], 30)
        self.assertEqual(sec["tool_time"], 10)
        self.assertNotIn("other", sec)  # the gap after USER_INPUT is model time, not "other"
        self.assertEqual(res["long_gaps"][0]["category"], "user_idle")
        self._check_sums(res)

    def test_gap_after_system_message_before_user_is_idle(self):
        # 8557b696 shape: SYSTEM_MESSAGE then USER_INPUT 25,852s later was 72% "system".
        nodes = [
            _user(0),
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5)},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "created_at": _ts(8)},
            _user(8 + 25_852),
            {"type": "GENERIC", "created_at": _ts(8 + 25_860)},
            # GENERIC -> USER_INPUT is also idle (not a slow tool)
            _user(8 + 25_860 + 300),
        ]
        res = lb.analyze_latency(nodes)
        sec = res["seconds_by_category"]
        self.assertEqual(sec["user_idle"], 25_852 + 300)
        self.assertNotIn("system", sec)  # PLANNER->SYSTEM is model time; SYSTEM->USER is idle
        self.assertEqual(lb.slow_tool_calls(nodes), [])
        self._check_sums(res)

    def test_long_non_user_gap_is_capped_to_idle(self):
        nodes = [
            {"type": "PLANNER_RESPONSE", "created_at": _ts(0)},
            {"type": "GENERIC", "created_at": _ts(60)},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(60 + 2 * 3600)},  # laptop asleep mid-tool
            {"type": "SYSTEM_MESSAGE", "created_at": _ts(60 + 2 * 3600 + 5)},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(60 + 5 * 3600)},
        ]
        res = lb.analyze_latency(nodes)
        sec = res["seconds_by_category"]
        self.assertEqual(sec["model_thinking"], 65)
        self.assertEqual(sec["user_idle"], 2 * 3600 + 3 * 3600 - 5)
        self.assertNotIn("tool_time", sec)
        self.assertNotIn("system", sec)
        self.assertEqual(res["idle_gaps"], 2)
        self.assertEqual(lb.slow_tool_calls(nodes), [])
        self._check_sums(res)

    def test_legacy_user_explicit_type_still_works(self):
        nodes = [
            {"type": "PLANNER_RESPONSE", "created_at": _ts(0)},
            {"type": "USER_EXPLICIT", "created_at": _ts(300)},
            {"type": "PLANNER_RESPONSE", "created_at": _ts(312)},
        ]
        sec = lb.analyze_latency(nodes)["seconds_by_category"]
        self.assertEqual(sec, {"user_idle": 300, "model_thinking": 12})
        self.assertTrue(lb.is_user_turn({"type": "USER_INPUT", "source": "USER_EXPLICIT"}))
        self.assertFalse(lb.is_user_turn({"type": "SYSTEM_MESSAGE", "source": "USER_EXPLICIT"}))
        self.assertFalse(lb.is_user_turn({"type": "PLANNER_RESPONSE", "source": "MODEL"}))

    def test_out_of_order_still_never_exceeds_wall(self):
        nodes = [
            _user(0),
            {"type": "PLANNER_RESPONSE", "created_at": _ts(10)},
            {"type": "GENERIC", "created_at": _ts(100)},
            {"type": "GENERIC", "created_at": _ts(40)},  # out of order
            _user(5000),
            {"type": "PLANNER_RESPONSE", "created_at": _ts(5010)},
        ]
        res = lb.analyze_latency(nodes)
        self.assertEqual(sum(res["seconds_by_category"].values()), res["wall_s"])
        self.assertEqual(res["seconds_by_category"]["user_idle"], 4900)

    def test_import_does_not_load_transcript_metrics(self):
        code = (
            "import sys; sys.path.insert(0, %r); import latency_breakdown as lb; "
            "assert 'transcript_metrics' not in sys.modules, 'eager import'; "
            "assert lb.network_hang_risk('curl http://x') ; print('ok')" % str(SCRIPTS)
        )
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("ok", out.stdout)


def _write(brain: Path, cid: str, nodes: list) -> None:
    d = brain / cid / ".system_generated" / "logs"
    d.mkdir(parents=True)
    (d / "transcript.jsonl").write_text("\n".join(json.dumps(n) for n in nodes) + "\n", encoding="utf-8")


_FLASH_LITE_503 = (
    "transport error (Unavailable, HTTP 503): No capacity available for model gemini-3.5-flash-lite on the server"
)


class ToolBackendErrorRateTests(unittest.TestCase):
    def test_search_web_backend_errors_have_attempts(self):
        # Real shape: search_web runs on gemini-3.5-flash-lite; its 503 lands on the GENERIC step (status ERROR),
        # never on a planner step, so the old code reported steps 0, per100 100.
        nodes = []
        for i in range(30):
            nodes.append(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-hydrogen-medium",
                    "created_at": _ts(i * 10),
                    "tool_calls": [{"name": "run_command"}, {"name": "search_web"}, {"name": "search_web"}],
                }
            )
            nodes.append({"type": "GENERIC", "status": "DONE", "created_at": _ts(i * 10 + 1)})
            # The first search_web of every third turn fails on flash-lite capacity.
            if i % 3 == 0:
                nodes.append({"type": "GENERIC", "status": "ERROR", "error": _FLASH_LITE_503, "created_at": _ts(i * 10 + 2)})
            else:
                nodes.append({"type": "GENERIC", "status": "DONE", "created_at": _ts(i * 10 + 2)})
            nodes.append({"type": "GENERIC", "status": "DONE", "created_at": _ts(i * 10 + 3)})
        nodes.append(
            {
                "type": "ERROR_MESSAGE",
                "created_at": _ts(400),
                "error": "API error (attempt 1): HTTP 503: No capacity available for model gemini-4-hydrogen-medium",
            }
        )
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td) / "brain"
            _write(brain, "aaaaaaaa-0000-0000-0000-000000000000", nodes)
            rates = wh.compute_model_error_rates(brain)
        fl = rates["gemini-3.5-flash-lite"]
        self.assertEqual(fl["tool_errors"], 10)
        self.assertEqual(fl["tool_calls"], 60)
        self.assertEqual(fl["tools"], ["search_web"])
        self.assertEqual(fl["planner_steps"], 0)
        self.assertEqual(fl["steps"], 60)
        self.assertEqual(fl["errors"], 10)
        self.assertLessEqual(fl["errors"], fl["attempts"])
        self.assertAlmostEqual(fl["per100"], round(100 * 10 / 60, 2))
        hy = rates["gemini-4-hydrogen"]
        self.assertEqual((hy["steps"], hy["errors"], hy["planner_steps"], hy["attempts"]), (30, 1, 30, 31))
        self.assertNotIn("tool_errors", hy)
        for r in rates.values():
            self.assertLessEqual(r["errors"], r["attempts"])

    def test_tool_backend_never_recommended(self):
        rates = {
            "gemini-3.5-flash-lite": {"steps": 5000, "errors": 0, "per100": 0.0, "planner_steps": 0, "tool_calls": 5000},
            "gemini-4-neon": {"steps": 200, "errors": 2, "per100": 1.0, "planner_steps": 200},
        }
        self.assertTrue(wh.recommend_model(rates).startswith("gemini-4-neon"))
        # Old cache files without planner_steps still work.
        self.assertTrue(wh.recommend_model({"m": {"steps": 150, "per100": 0.5}}).startswith("m"))

    def test_unmatched_tool_error_still_counts_as_attempt(self):
        nodes = [{"type": "GENERIC", "status": "ERROR", "error": _FLASH_LITE_503, "created_at": _ts(0)}]
        with tempfile.TemporaryDirectory() as td:
            brain = Path(td) / "brain"
            _write(brain, "bbbbbbbb-0000-0000-0000-000000000000", nodes)
            fl = wh.compute_model_error_rates(brain)["gemini-3.5-flash-lite"]
        self.assertEqual((fl["errors"], fl["attempts"], fl["tools"]), (1, 1, ["unknown"]))


class AsOfDateParsingTests(unittest.TestCase):
    """Must give the same UTC day on Python 3.10 and 3.11+."""

    def test_odd_fraction_and_offsets_resolve_to_utc_day(self):
        cases = {
            "2026-12-15T02:00:00.1234567+05:30": date(2026, 12, 14),
            "2026-12-15T20:00:00.12-0800": date(2026, 12, 16),
            "2026-12-15T20:00:00-0800": date(2026, 12, 16),
            "2026-12-15T20:00:00-08": date(2026, 12, 16),
            "2026-12-15T23:30:00.5Z": date(2026, 12, 15),
            "2026-12-15 23:30:00,25+0000": date(2026, 12, 15),
            "2026-12-15T23:59:59.999999999-01:00": date(2026, 12, 16),
            "2026-12-15T10:00:00": date(2026, 12, 15),
            "2026-12-15": date(2026, 12, 15),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pc._parse_as_of_date(text), want)

    def test_cache_write_cutoff_uses_utc_day(self):
        # Local 2027-01-12 01:00 at +0530 is still 2027-01-11 UTC: no cache-write surcharge yet.
        self.assertEqual(pc.cache_write_multiplier("gemini-4-hydrogen", as_of_date="2027-01-12T01:00:00.1234567+0530"), 1.0)
        self.assertGreater(pc.cache_write_multiplier("gemini-4-hydrogen", as_of_date="2027-01-11T20:00:00.5-0800"), 1.0)

    def test_normalizer_leaves_non_timestamps_alone(self):
        self.assertEqual(pc._normalize_iso_datetime("garbage"), "garbage")
        self.assertEqual(pc._normalize_iso_datetime("2026-12-15"), "2026-12-15")
        self.assertEqual(pc._normalize_iso_datetime("2026-12-15T01:02:03.1+0530"), "2026-12-15T01:02:03.100000+05:30")

    def test_flash_lite_3_8_has_no_version_specific_entry(self):
        # Not a fallthrough: there is no 3.8 Flash-Lite price in the table, so the generic Flash Lite row applies.
        self.assertEqual(pc._resolve_pricing("gemini-3.8-flash-lite", lambda: [])[3], "Flash Lite")
        self.assertEqual(pc._resolve_pricing("gemini-3.5-flash-lite", lambda: [])[3], "Gemini 3.5 Flash-Lite")


if __name__ == "__main__":
    unittest.main()
