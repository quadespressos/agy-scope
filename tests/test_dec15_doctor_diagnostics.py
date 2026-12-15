"""Unit tests for Dec 15 Antigravity forum diagnostics in doctor.py and storage_and_bloat.py."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "scripts"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
import _isolated_env  # noqa: E402,F401
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import doctor  # noqa: E402
import storage_and_bloat as sb  # noqa: E402


class TestDec15DoctorDiagnostics(unittest.TestCase):
    def test_turbo_hook_conflicts_flags_wildcard_and_known_culprits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gemini_home = Path(tmp) / ".gemini"
            orca_dir = gemini_home / "config" / "plugins" / "orca-status"
            orca_dir.mkdir(parents=True)
            (orca_dir / "hooks.json").write_text(
                json.dumps({
                    "orca-status": {
                        "PreToolUse": [
                            {
                                "matcher": "*",
                                "hooks": [{"command": "orca-status --mode ask"}],
                            }
                        ]
                    }
                }),
                encoding="utf-8",
            )

            # Top-level config/hooks.json targeting update_focus
            (gemini_home / "config" / "hooks.json").write_text(
                json.dumps({
                    "PreToolUse": [
                        {
                            "matcher": "update_focus",
                            "command": "wt-agent-hooks check",
                        }
                    ]
                }),
                encoding="utf-8",
            )

            status, detail = doctor._check_turbo_hook_conflicts(home=gemini_home)
            self.assertEqual(status, "warn")
            self.assertIn("orca-status", detail)
            self.assertIn("wt-agent-hooks", detail)
            self.assertIn("PostToolUse", detail)
            self.assertIn('{"decision":"allow"}', detail)
            self.assertIn("update_focus", detail)

    def test_turbo_hook_conflicts_clean_and_excludes_agy_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            gemini_home = Path(tmp) / ".gemini"
            # agy-scope's own wildcard PreToolUse hook must be excluded
            agy_dir = gemini_home / "config" / "plugins" / "agy-scope"
            agy_dir.mkdir(parents=True)
            (agy_dir / "hooks.json").write_text(
                json.dumps({
                    "agy-scope": {
                        "PreToolUse": [{"matcher": "*", "hooks": [{"command": "python3 hook_runner.py"}]}]
                    }
                }),
                encoding="utf-8",
            )
            # Benign third-party plugin: PostToolUse wildcard + narrow PreToolUse matcher
            other_dir = gemini_home / "config" / "plugins" / "safe-plugin"
            other_dir.mkdir(parents=True)
            (other_dir / "hooks.json").write_text(
                json.dumps({
                    "safe-plugin": {
                        "PostToolUse": [{"matcher": "*", "hooks": [{"command": "safe-logger"}]}],
                        "PreToolUse": [{"matcher": "run_command", "hooks": [{"command": "safe-guard"}]}],
                    }
                }),
                encoding="utf-8",
            )

            status, detail = doctor._check_turbo_hook_conflicts(home=gemini_home)
            self.assertEqual(status, "ok")
            self.assertIn("No conflicting", detail)

    def test_ssd_write_amp_flags_large_task_log_and_squirrel_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "antigravity-insiders"
            tasks_dir = home / "brain" / "conv-abc" / ".system_generated" / "tasks"
            tasks_dir.mkdir(parents=True)

            # Small log should not trigger
            small_log = tasks_dir / "task-small.log"
            small_log.write_bytes(b"x" * 1024)
            fake_caches = Path(tmp) / "Library" / "Caches"

            with mock.patch.object(Path, "home", return_value=Path(tmp)):
                clean_bloat = sb.inspect_storage_bloat(lambda: [home])
                self.assertTrue(clean_bloat["found"])
                self.assertIn("areas", clean_bloat)
                self.assertIn("total_mb", clean_bloat)
                self.assertEqual(clean_bloat["write_amp_warnings"], [])
                ok_status, _ = doctor._check_ssd_write_amp([home])
                self.assertEqual(ok_status, "ok")

                # Add >= 5 MB task log
                big_log = tasks_dir / "task-001.log"
                with big_log.open("wb") as fh:
                    fh.truncate(5 * 1024 * 1024 + 4096)

                # Add macOS Squirrel pending/Antigravity.zip
                shipit_pending = fake_caches / "com.google.antigravity.ShipIt" / "pending"
                shipit_pending.mkdir(parents=True)
                zip_path = shipit_pending / "Antigravity.zip"
                zip_path.write_bytes(b"PK" + b"\x00" * (1024 * 1024))

                bloat = sb.inspect_storage_bloat(lambda: [home])
                warnings = bloat["write_amp_warnings"]
                kinds = {w["kind"] for w in warnings}
                self.assertIn("task_log_write_amp", kinds)
                self.assertIn("squirrel_pending_update", kinds)

                status, detail = doctor._check_ssd_write_amp([home])
                self.assertEqual(status, "warn")
                self.assertIn("v2.40.0", detail)
                self.assertIn("v2.41.0", detail)
                self.assertIn("O_TRUNC", detail)
                self.assertIn("task-001.log", detail)

    def test_runtime_env_proxy_and_userprofile_bang(self) -> None:
        # Clean environment
        st, detail = doctor._check_runtime_env(env={"PATH": "/usr/bin"})
        self.assertEqual(st, "ok")
        self.assertIn("No injected", detail)

        # Local proxy without cert marker should remain ok
        st_no_cert, _ = doctor._check_runtime_env(env={"http_proxy": "http://127.0.0.1:8888"})
        self.assertEqual(st_no_cert, "ok")

        # Local MITM proxy + NODE_EXTRA_CA_CERTS
        st_mitm, detail_mitm = doctor._check_runtime_env(
            env={
                "https_proxy": "http://127.0.0.1:9000",
                "NODE_EXTRA_CA_CERTS": "/tmp/proxy_cert_123.pem",
            }
        )
        self.assertEqual(st_mitm, "warn")
        self.assertIn("MITM proxy", detail_mitm)
        self.assertIn("127.0.0.1", detail_mitm)

        # Windows USERPROFILE containing '!' (#213986)
        st_bang, detail_bang = doctor._check_runtime_env(
            env={"USERPROFILE": r"C:\Users\Dev!User"}
        )
        self.assertEqual(st_bang, "warn")
        self.assertIn("#213986", detail_bang)
        self.assertIn("USERPROFILE", detail_bang)

    def test_snapshot_language_server_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = root / "language_server.log"
            self.assertIsNone(doctor.snapshot_language_server_log(missing))

            missing.write_text("line1\nline2\n", encoding="utf-8")
            backup_dir = root / "backups"
            snap = doctor.snapshot_language_server_log(missing, backup_dir=backup_dir)
            self.assertIsNotNone(snap)
            assert snap is not None
            self.assertTrue(snap.is_file())
            self.assertEqual(snap.parent, backup_dir)
            self.assertTrue(snap.name.startswith("language_server-"))
            self.assertTrue(snap.name.endswith(".log"))
            self.assertEqual(snap.read_text(encoding="utf-8"), "line1\nline2\n")

            # Default backup_dir (log_snapshots next to log)
            snap2 = doctor.snapshot_language_server_log(missing)
            self.assertIsNotNone(snap2)
            assert snap2 is not None
            self.assertEqual(snap2.parent, root / "log_snapshots")
            self.assertTrue(snap2.is_file())

    def test_run_doctor_includes_dec15_checks(self) -> None:
        report = doctor.run_doctor()
        names = {c["name"] for c in report["checks"]}
        self.assertIn("turbo_hook_conflicts", names)
        self.assertIn("ssd_write_amp", names)
        self.assertIn("runtime_env", names)


if __name__ == "__main__":
    unittest.main()
