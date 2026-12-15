"""Lock in hook-startup latency wins: lazy imports per event, cheap DB init, no heavy stdlib on the hot path."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import hook_runner as hr  # noqa: E402
import telemetry_learner as tl  # noqa: E402
import transcript_metrics as tm  # noqa: E402

_PROBE = r"""
import io, json, sys
sys.path.insert(0, sys.argv[1])
event, payload = sys.argv[2], sys.argv[3]
sys.argv = ["hook_runner.py", event]
sys.stdin = io.StringIO(payload)
out = io.StringIO()
real_stdout, sys.stdout = sys.stdout, out
import hook_runner
hook_runner.main()
sys.stdout = real_stdout
print(json.dumps({"out": out.getvalue(), "modules": sorted(sys.modules)}))
"""


def _run_probe(event: str, payload: dict, home: str) -> dict:
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE, str(ROOT / "scripts"), event, json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=30,
        env=_isolated_env.isolated_env(home),
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


class HotPathImportTests(unittest.TestCase):
    HEAVY = ("transcript_metrics", "pricing_and_cost", "dataclasses", "tempfile", "inspect", "latency_breakdown")

    def test_pretooluse_allow_path_skips_heavy_modules(self):
        with tempfile.TemporaryDirectory() as home:
            payload = {"conversationId": "conv-lat", "toolCall": {"id": "t1", "name": "run_command", "args": {"CommandLine": "ls -la"}}}
            res = _run_probe("PreToolUse", payload, home)
        self.assertEqual(res["out"], "")  # allow == no stdout
        for mod in self.HEAVY + ("subprocess",):
            self.assertNotIn(mod, res["modules"], f"PreToolUse allow path imported {mod}")
        if "_sha1" in res["modules"]:
            self.assertNotIn("hashlib", res["modules"])

    def test_pretooluse_unmatched_tool_skips_heavy_modules(self):
        with tempfile.TemporaryDirectory() as home:
            payload = {"conversationId": "conv-lat", "toolCall": {"id": "g1", "name": "grep_search", "args": {"Query": "x"}}}
            res = _run_probe("PreToolUse", payload, home)
        self.assertEqual(res["out"], "")
        for mod in self.HEAVY:
            self.assertNotIn(mod, res["modules"])

    def test_stop_skips_transcript_and_sqlite(self):
        with tempfile.TemporaryDirectory() as home:
            res = _run_probe("Stop", {"conversationId": "c"}, home)
        self.assertEqual(json.loads(res["out"]), {"decision": "allow"})
        for mod in self.HEAVY + ("sqlite3", "telemetry_learner"):
            self.assertNotIn(mod, res["modules"])

    def test_pretooluse_deny_still_works_without_transcript_metrics(self):
        with tempfile.TemporaryDirectory() as home:
            payload = {"conversationId": "dead-conv-1", "toolCall": {"id": "k1", "name": "run_command", "args": {"CommandLine": "ls"}}}
            tm.record_killed_subagents(["dead-conv-1"], ledger_file=Path(home) / "agy_scope_killed_subagents.json")
            res = _run_probe("PreToolUse", payload, home)
        self.assertEqual(json.loads(res["out"])["decision"], "deny")
        self.assertNotIn("transcript_metrics", res["modules"])

    def test_transcript_metrics_import_is_light(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import transcript_metrics; "
            "print(','.join(m for m in ('dataclasses', 'tempfile', 'inspect', 'hashlib', 'shutil') if m in sys.modules))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code, str(ROOT / "scripts")],
            capture_output=True, text=True, timeout=30, env=_isolated_env.isolated_env(),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "")


class LazyModuleTests(unittest.TestCase):
    def test_patch_object_reaches_real_module(self):
        with mock.patch.object(hr.tm, "is_killed_subagent", return_value=True):
            self.assertTrue(sys.modules["transcript_metrics"].is_killed_subagent("x"))
            self.assertTrue(hr._is_killed_subagent("x"))
        self.assertFalse(hr._is_killed_subagent("definitely-not-killed"))
        self.assertIs(hr.tm.analyze_transcript, tm.analyze_transcript)

    def test_patchable_stdlib_names(self):
        with mock.patch.object(hr.subprocess, "Popen") as pop:
            self.assertIs(sys.modules["subprocess"].Popen, pop)
        self.assertIs(hr.sqlite3.connect, sqlite3.connect)

    def test_sha1_matches_hashlib(self):
        for data in (b"", b"run_command:{}", "ü".encode()):
            self.assertEqual(hr._sha1_hex(data), hashlib.sha1(data).hexdigest())

    def test_local_atomic_write_matches_tm(self):
        payload = {"b": [1, 2.5, None], "a": "ü"}
        with tempfile.TemporaryDirectory() as td:
            p1, p2 = Path(td) / "x" / "one.json", Path(td) / "two.json"
            with mock.patch.object(hr, "_tm_if_loaded", return_value=None):
                self.assertTrue(hr._atomic_write_json(p1, payload, prefix=".agy_t_"))
            self.assertTrue(tm._atomic_write_json(p2, payload, prefix=".agy_t_"))
            self.assertEqual(p1.read_bytes(), p2.read_bytes())
            self.assertEqual(json.loads(p1.read_text(encoding="utf-8")), payload)
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(p1.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(p2.stat().st_mode), 0o600)
            leftovers = [f for f in Path(td).rglob(".agy_t_*")]
            self.assertEqual(leftovers, [])


class RecordStandInTests(unittest.TestCase):
    def test_behaves_like_dataclass(self):
        @tm._record
        class _R:
            a: int
            b: int = 2

        self.assertEqual(_R(a=1).b, 2)
        self.assertEqual(_R(1, 3).b, 3)
        self.assertEqual(_R(1), _R(a=1, b=2))
        self.assertNotEqual(_R(1), _R(2))
        self.assertIn("a=1", repr(_R(1)))
        with self.assertRaises(TypeError):
            _R()
        with self.assertRaises(TypeError):
            _R(1, c=3)
        with self.assertRaises(TypeError):
            hash(_R(1))


class SchemaFingerprintTests(unittest.TestCase):
    def test_fresh_db_gets_fingerprint_and_reconnect_skips_ddl(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "s.db"
            tl._connect(db).close()
            with sqlite3.connect(str(db)) as c:
                self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], tl._schema_fingerprint())
                c.execute("DROP TABLE guardrail_blocks")
            tl._INITIALIZED_DBS.discard(str(db.resolve()))
            conn = tl._connect(db)  # fingerprint matches -> no DDL re-run
            try:
                names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                conn.close()
            self.assertNotIn("guardrail_blocks", names)
            self.assertIn("tool_call_streaks", names)

    def test_old_db_without_fingerprint_is_migrated(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "old.db"
            with sqlite3.connect(str(db)) as c:
                c.execute("CREATE TABLE turn_telemetry (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, conversation_id TEXT NOT NULL, model TEXT NOT NULL, total_context_tokens INTEGER NOT NULL, input_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL, cache_hit_pct REAL NOT NULL, inter_turn_gap_s REAL, is_cache_miss INTEGER NOT NULL)")
            tl._INITIALIZED_DBS.discard(str(db.resolve()))
            conn = tl._connect(db)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(turn_telemetry)")}
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
            self.assertIn("weighted_burn_tokens", cols)
            self.assertEqual(version, tl._schema_fingerprint())
            self.assertEqual(tl.record_and_check_tool_streak("c", "s", db_path=db), 1)
            self.assertEqual(tl.record_and_check_tool_streak("c", "s", db_path=db), 2)

    def test_fingerprint_is_stable_positive_int32(self):
        fp = tl._schema_fingerprint()
        self.assertEqual(fp, tl._schema_fingerprint())
        self.assertTrue(0 < fp < 2**31)


if __name__ == "__main__":
    unittest.main()
