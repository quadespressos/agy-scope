"""Regression tests for quota/pricing/telemetry/latency numerical fixes (swarm audit, Dec 15)."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import benchmark_ab  # noqa: E402
import latency_breakdown as lb  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import quota_collector as qc  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import worker_health as wh  # noqa: E402


def _no_homes() -> list[Path]:
    return []


class CustomPricingTests(unittest.TestCase):
    def setUp(self) -> None:
        pc._CUSTOM_PRICING_CACHE.clear()
        self.addCleanup(pc._CUSTOM_PRICING_CACHE.clear)

    def _homes_with(self, payload: object) -> tuple[tempfile.TemporaryDirectory, list[Path]]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home = Path(td.name)
        (home / "agy_scope_pricing.json").write_text(json.dumps(payload), encoding="utf-8")
        return td, [home]

    def test_more_specific_custom_key_wins_regardless_of_file_order(self) -> None:
        # Before: the generic "gemini-4" key (written first) shadowed "gemini-4-neon".
        _, homes = self._homes_with({"gemini-4": [1.0, 0.1, 2.0, "G4"], "gemini-4-neon": [9.0, 0.9, 18.0, "Neon"]})
        rates = pc._resolve_pricing("gemini-4-neon-high", lambda: homes)
        self.assertEqual(rates, (9.0, 0.9, 18.0, "Neon"))
        self.assertEqual(pc._resolve_pricing("gemini-4-carbon", lambda: homes)[3], "G4")

    def test_invalid_custom_rates_are_rejected(self) -> None:
        _, homes = self._homes_with(
            {
                "neg-model": [-1.0, 0.1, 2.0],
                "": [1.0, 1.0, 1.0],
                "obj-model": {"input": 2.0, "cached": 0.5, "output": 8.0, "label": "Obj"},
            }
        )
        # The negative entry is skipped (default pricing applies), the empty key never matches everything.
        self.assertEqual(pc._resolve_pricing("neg-model", lambda: homes), pc._DEFAULT_PRICING)
        self.assertEqual(pc._resolve_pricing("obj-model-x", lambda: homes), (2.0, 0.5, 8.0, "Obj"))
        cost, _, _ = pc.estimate_turn_cost("neg-model", 1_000_000, 0, 0, lambda: homes)
        self.assertGreaterEqual(cost, 0.0)

    def test_nan_custom_rate_rejected(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home = Path(td.name)
        (home / "agy_scope_pricing.json").write_text('{"nan-model": [NaN, 0.1, 1.0]}', encoding="utf-8")
        self.assertEqual(pc._resolve_pricing("nan-model", lambda: [home]), pc._DEFAULT_PRICING)


class BuiltinPricingTests(unittest.TestCase):
    def test_every_builtin_needle_resolves_to_its_own_entry(self) -> None:
        for needles, rates in pc._MODEL_PRICING:
            for needle in needles:
                self.assertEqual(pc._resolve_pricing(needle, _no_homes), rates, needle)

    def test_other_omni_versions_not_priced_as_generic_flash(self) -> None:
        rates = pc._resolve_pricing("gemini-omni-1.1-flash", _no_homes)
        self.assertEqual(rates[3], "Gemini Omni 1.2 Flash")  # was "Flash" at $0.30 vs $1.50 input

    def test_hand_verified_turn_cost(self) -> None:
        # Claude Sonnet 5.5: $2 in / $0.20 cached / $10 out per 1M, writes at 1.25x input.
        cost, savings, tier = pc.estimate_turn_cost(
            "claude-sonnet-5-5", 100_000, 400_000, 10_000, _no_homes, cache_write_tokens=20_000
        )
        expected = (100_000 * 2.0 + 400_000 * 0.20 + 20_000 * 2.0 * 1.25 + 10_000 * 10.0) / 1e6
        self.assertAlmostEqual(cost, expected, places=6)  # 0.43
        self.assertAlmostEqual(savings, 400_000 * (2.0 - 0.20) / 1e6, places=6)  # 0.72
        self.assertEqual(tier, "Claude Sonnet")

    def test_as_of_date_uses_utc_day_for_offset_timestamps(self) -> None:
        # 2027-01-11T20:00-08:00 is 2027-01-12T04:00Z: the Gemini 4 write surcharge is in effect.
        self.assertEqual(pc._parse_as_of_date("2027-01-11T20:00:00-08:00"), date(2027, 1, 12))
        self.assertEqual(pc.cache_write_multiplier("gemini-4-neon", as_of_date="2027-01-11T20:00:00-08:00"), 1.25)
        self.assertEqual(pc.cache_write_multiplier("gemini-4-neon", as_of_date="2027-01-11T23:59:59Z"), 1.0)
        epoch_ms = datetime(2027, 1, 12, 1, tzinfo=timezone.utc).timestamp() * 1000
        self.assertEqual(pc._parse_as_of_date(epoch_ms), date(2027, 1, 12))
        self.assertEqual(pc._parse_as_of_date("2027-01-12"), date(2027, 1, 12))


def _snap(captured: str, frac: float, reset: str, pool: str = "Gemini 4") -> dict:
    return {
        "capturedAt": captured,
        "lsVersion": "v1",
        "pools": [{"poolName": pool, "remainingFraction": frac, "remainingPct": frac * 100, "resetTimeIso": reset}],
    }


class QuotaWindowTests(unittest.TestCase):
    def test_rolling_reset_drift_is_not_a_new_window(self) -> None:
        # Idle pool at 100%: reset rolls with "now + 5h" on every poll.
        self.assertFalse(
            qc._reset_window_rolled("2026-12-15T11:15:33Z", "2026-12-15T11:20:32Z", qc._parse_iso_ms("2026-12-15T06:20:50Z"), 1.0, 1.0)
        )
        # Previous reset passed before the later capture: new window.
        self.assertTrue(
            qc._reset_window_rolled("2026-12-15T07:20:50Z", "2026-12-15T12:30:00Z", qc._parse_iso_ms("2026-12-15T07:30:00Z"), 0.4, 0.9)
        )

    def test_weekly_window_count_ignores_idle_reset_drift(self) -> None:
        ref_ms = datetime(2026, 12, 15, 12, tzinfo=timezone.utc).timestamp() * 1000
        snaps = [_snap(f"2026-12-15T06:{m:02d}:00Z", 1.0, f"2026-12-15T11:{m:02d}:00Z", "Claude") for m in range(0, 50, 5)]
        snaps += [
            _snap("2026-12-15T06:00:00Z", 1.0, "2026-12-15T11:00:00Z"),
            _snap("2026-12-15T06:05:00Z", 0.98, "2026-12-15T11:04:00Z"),  # first use: reset pinned, 2% used
            _snap("2026-12-15T07:00:00Z", 0.90, "2026-12-15T11:04:00Z"),
        ]
        out = {r["poolName"]: r for r in qc.compute_weekly_quota_summary(snaps, now_ms=ref_ms, db_path=Path(tempfile.mkdtemp()) / "s.db")}
        self.assertEqual(out["Claude"]["windowCount"], 0)  # was 10 (one per drifting reset string)
        self.assertEqual(out["Claude"]["pctUsed"], 0.0)
        self.assertEqual(out["Gemini 4"]["windowCount"], 1)
        self.assertAlmostEqual(out["Gemini 4"]["pctUsed"], 10.0, places=2)

    def test_calibration_keeps_first_drop_interval_despite_reset_drift(self) -> None:
        snaps = [
            _snap("2026-12-15T06:00:00Z", 1.0, "2026-12-15T11:00:00Z"),
            _snap("2026-12-15T06:10:00Z", 0.99, "2026-12-15T11:05:00Z"),
        ]
        t = datetime(2026, 12, 15, 6, 5, tzinfo=timezone.utc).timestamp() * 1000
        turns = [{"epochMs": t, "modelLabel": "gemini-4-hydrogen-medium", "weightedBurnTokens": 1_000_000}]
        rows = qc.compute_quota_calibration(snaps, turns)
        self.assertEqual(len(rows), 1)  # was [] (interval dropped for differing reset strings)
        self.assertEqual(rows[0]["estimatedPoolCapacityWtTokens"], 100_000_000)

    def test_calibration_still_skips_interval_spanning_a_reset(self) -> None:
        snaps = [
            _snap("2026-12-15T06:00:00Z", 0.10, "2026-12-15T07:00:00Z"),
            _snap("2026-12-15T07:30:00Z", 0.05, "2026-12-15T12:30:00Z"),
        ]
        t = datetime(2026, 12, 15, 6, 30, tzinfo=timezone.utc).timestamp() * 1000
        turns = [{"epochMs": t, "modelLabel": "gemini-4-hydrogen-medium", "weightedBurnTokens": 1_000_000}]
        self.assertEqual(qc.compute_quota_calibration(snaps, turns), [])

    def test_idle_drain_detected_on_first_drop_with_drifting_reset(self) -> None:
        snaps = [
            _snap("2026-12-15T06:00:00Z", 1.0, "2026-12-15T11:00:00Z"),
            _snap("2026-12-15T06:10:00Z", 0.95, "2026-12-15T11:06:00Z"),
        ]
        res = qc.compute_quota_anomalies(snaps, local_turns_since_prev=0)
        self.assertTrue(res["idle_drain_detected"])

    def test_parse_user_status_clamps_and_fills_reset(self) -> None:
        raw = {
            "userStatus": {
                "cascadeModelConfigData": {
                    "clientModelConfigs": [
                        {"label": "Gemini 4 Neon (High)", "quotaInfo": {"remainingFraction": 1.2}},
                        {"label": "Gemini 4 Neon (Low)", "quotaInfo": {"remainingFraction": 1.5, "resetTime": "2026-12-15T11:00:00Z"}},
                        {"label": "Claude Opus 5.5 (High)", "quotaInfo": {"remainingFraction": -0.1}},
                    ]
                }
            }
        }
        snap = qc.parse_user_status_quota_response(raw, captured_at="2026-12-15T06:00:00Z")
        pools = {p["poolName"]: p for p in snap["pools"]}
        self.assertEqual(pools["Gemini 4"]["remainingFraction"], 1.0)
        self.assertEqual(pools["Gemini 4"]["resetTimeIso"], "2026-12-15T11:00:00Z")
        self.assertEqual(pools["Claude"]["remainingPct"], 0.0)

    def test_pool_runway_nan_and_overflow(self) -> None:
        self.assertIsNone(qc.estimate_pool_runway("Gemini 4", float("nan")))
        full = qc.estimate_pool_runway("Gemini 4", 150.0)
        self.assertEqual(full["remainingWt"], qc.CALIBRATED_POOL_CAPACITY_WT["Gemini 4"])


class QuotaSnapshotFileTests(unittest.TestCase):
    def test_torn_tail_line_does_not_defeat_dedupe_or_corrupt_next_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fp = root / qc.QUOTA_SNAPSHOTS_FILENAME
            good = _snap("2026-12-15T06:00:00Z", 0.9, "2026-12-15T11:00:00Z")
            fp.write_text(json.dumps(good) + "\n" + '{"capturedAt":"2026-12-15T06:0', encoding="utf-8")
            self.assertEqual(qc._read_last_snapshot(fp)["capturedAt"], "2026-12-15T06:00:00Z")
            # Same pools 30s later: deduped against the last good record (was appended every poll).
            same = _snap("2026-12-15T06:00:30Z", 0.9, "2026-12-15T11:00:00Z")
            self.assertFalse(qc.append_quota_snapshot_if_changed(same, primary_root=root))
            changed = _snap("2026-12-15T06:01:00Z", 0.8, "2026-12-15T11:00:00Z")
            self.assertTrue(qc.append_quota_snapshot_if_changed(changed, primary_root=root))
            loaded = qc.load_quota_snapshots([root])
            self.assertEqual([s["capturedAt"] for s in loaded], ["2026-12-15T06:00:00Z", "2026-12-15T06:01:00Z"])

    def test_long_snapshot_line_beyond_initial_window(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / qc.QUOTA_SNAPSHOTS_FILENAME
            big = _snap("2026-12-15T06:00:00Z", 0.9, "2026-12-15T11:00:00Z")
            big["pools"][0]["modelLabels"] = [f"label-{i}" * 5 for i in range(600)]  # > 8 KB line
            fp.write_text(json.dumps({"capturedAt": "old", "pools": []}) + "\n" + json.dumps(big) + "\n", encoding="utf-8")
            self.assertEqual(qc._read_last_snapshot(fp)["capturedAt"], "2026-12-15T06:00:00Z")

    def test_backwards_clock_still_writes_heartbeat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            qc.append_quota_snapshot_if_changed(_snap("2026-12-15T12:00:00Z", 0.9, "R"), primary_root=root)
            # Clock stepped back an hour, nothing changed: heartbeat is due rather than suppressed.
            self.assertTrue(qc.append_quota_snapshot_if_changed(_snap("2026-12-15T11:00:00Z", 0.9, "R"), primary_root=root))


class TelemetryLearnerTests(unittest.TestCase):
    def test_record_new_turns_keeps_analyzer_cost(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            turns = [
                {
                    "created_at": "2026-12-15T06:00:00Z",
                    "model": "claude-sonnet-5-5",
                    "input_tokens": 1000,
                    "cache_read_tokens": 9000,
                    "output_tokens": 100,
                    "cost_usd": 0.123456,  # includes a cache-write surcharge invisible to the token re-estimate
                    "cache_savings_usd": 0.0162,
                },
                {
                    "created_at": "2026-12-15T06:01:00Z",
                    "model": "claude-sonnet-5-5",
                    "input_tokens": 1000,
                    "cache_read_tokens": 9000,
                    "output_tokens": 100,
                },
            ]
            self.assertEqual(tl.record_new_turns("c1", turns, db_path=db), 2)
            with sqlite3.connect(db) as conn:
                rows = conn.execute("SELECT cost_usd, cache_savings_usd FROM turn_telemetry ORDER BY id").fetchall()
            self.assertAlmostEqual(rows[0][0], 0.123456, places=6)
            self.assertAlmostEqual(rows[0][1], 0.0162, places=6)
            expected, _, _ = pc.estimate_turn_cost("claude-sonnet-5-5", 1000, 9000, 100, _no_homes)
            self.assertAlmostEqual(rows[1][0], expected, places=6)

    def test_infinite_compaction_history_does_not_crash_or_drop_samples(self) -> None:
        self.assertEqual(tl._json_int_list("[Infinity, NaN, 300000, true]"), [300000])
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            with tl._open_conn(db) as conn:
                conn.execute(
                    "INSERT INTO model_ceilings (model, compaction_samples, compaction_history_json) VALUES (?, ?, ?)",
                    ("gemini-4-neon", 3, "[300000, Infinity, 320000, 310000]"),
                )
                conn.commit()
            guides = tl.get_compaction_guides("gemini-4-neon", 512_000, db_path=db)
            self.assertEqual(guides["observed_compaction_tokens"], 310_000)


class LatencyTests(unittest.TestCase):
    def test_out_of_order_nodes_do_not_exceed_wall_clock(self) -> None:
        nodes = [
            {"type": "PLANNER_RESPONSE", "created_at": "2026-12-15T06:00:00Z"},
            {"type": "GENERIC", "created_at": "2026-12-15T06:01:40Z"},
            {"type": "GENERIC", "created_at": "2026-12-15T06:00:50Z"},  # late-written parallel step
            {"type": "PLANNER_RESPONSE", "created_at": "2026-12-15T06:02:00Z"},
        ]
        res = lb.analyze_latency(nodes)
        self.assertEqual(res["wall_s"], 120)
        self.assertEqual(sum(res["seconds_by_category"].values()), 120)  # was 170 (pct summed to 141%)
        self.assertLessEqual(sum(res["pct_by_category"].values()), 100.1)

    def test_generic_step_capacity_errors_are_counted(self) -> None:
        err = (
            "transport error (Unavailable, HTTP 503): No capacity available for model gemini-3.5-flash-lite "
            "on the server: UNAVAILABLE"
        )
        node = {"type": "GENERIC", "status": "ERROR", "error": err, "created_at": "2026-12-15T06:00:00Z"}
        perr = lb.parse_error(node)
        self.assertIsNotNone(perr)
        self.assertEqual(perr["model"], "gemini-3.5-flash-lite")
        self.assertEqual(perr["http"], 503)
        # Text that merely quotes the message (tool output, model prose) is not an error.
        self.assertIsNone(lb.parse_error({"type": "GENERIC", "content": err}))
        self.assertIsNone(lb.parse_error({"type": "PLANNER_RESPONSE", "content": err}))
        self.assertIsNone(lb.parse_error({"type": "GENERIC", "error": "file not found"}))


class WorkerHealthTests(unittest.TestCase):
    def test_load_rates_tolerates_malformed_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            path = wh.rates_cache_path(home)
            for payload in ("[]", '{"computed_at": null, "rates": {"m": {}}}', '{"computed_at": "x", "rates": []}'):
                path.write_text(payload, encoding="utf-8")
                rates, stale = wh.load_rates(home, now=1_000_000.0)
                self.assertTrue(stale, payload)
                self.assertIsInstance(rates, dict)
            path.write_text(json.dumps({"computed_at": 2_000_000.0, "rates": {}}), encoding="utf-8")
            self.assertTrue(wh.load_rates(home, now=1_000_000.0)[1])  # future stamp is not fresh forever
            path.write_text(json.dumps({"computed_at": 999_000.0, "rates": {"m": {"steps": 1}}}), encoding="utf-8")
            self.assertEqual(wh.load_rates(home, now=1_000_000.0), ({"m": {"steps": 1}}, False))


class BenchmarkTests(unittest.TestCase):
    def test_nearest_rank_p95_index(self) -> None:
        self.assertEqual(benchmark_ab._nearest_rank_index(20, 0.95), 18)  # was 19 (the max)
        self.assertEqual(benchmark_ab._nearest_rank_index(5, 0.95), 4)
        self.assertEqual(benchmark_ab._nearest_rank_index(1, 0.95), 0)
        self.assertEqual(benchmark_ab._nearest_rank_index(0, 0.95), 0)

    def test_kpi_benchmark_does_not_touch_live_home(self) -> None:
        import benchmark_agy_scope

        with tempfile.TemporaryDirectory() as td:
            live = Path(td) / "live_home"
            live.mkdir()
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_HOME": str(live)}), mock.patch.object(
                benchmark_agy_scope.tm, "candidate_antigravity_homes", lambda: [live]
            ):
                with benchmark_agy_scope._isolated_state(Path(td) / "bench") as home:
                    self.assertEqual(benchmark_agy_scope.tm.candidate_antigravity_homes(), [home])
                    self.assertNotEqual(tl.default_db_path().parent.parent.parent, live)
            self.assertEqual(list(live.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
