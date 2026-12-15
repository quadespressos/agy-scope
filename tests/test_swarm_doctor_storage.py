"""Regression tests for doctor.py / storage_and_bloat.py / diagnostics.py / sync_upstream_docs.py / install.sh fixes."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
import _isolated_env  # noqa: E402
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import diagnostics as diag  # noqa: E402
import doctor  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import sync_upstream_docs as tracker  # noqa: E402


def _write_hooks(plugin_dir: Path, matcher: str = ".*") -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "hooks.json").write_text(
        json.dumps({plugin_dir.name: {"PreToolUse": [{"matcher": matcher, "hooks": [{"command": "node x.js"}]}]}}),
        encoding="utf-8",
    )


def _big_task_log(home: Path, conv: str = "conv-1", name: str = "task-1.log", age_sec: float = 0.0) -> Path:
    tasks = home / "brain" / conv / ".system_generated" / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    log = tasks / name
    with log.open("wb") as fh:
        fh.truncate(sb.TASK_LOG_WRITE_AMP_BYTES + 1024)
    if age_sec:
        ts = time.time() - age_sec
        os.utime(log, (ts, ts))
    return log


class DoctorRobustnessTests(unittest.TestCase):
    def test_turbo_check_survives_non_utf8_hooks_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gemini"
            bad = base / "config" / "plugins" / "bad"
            bad.mkdir(parents=True)
            (bad / "hooks.json").write_bytes(b"\xff\xfe{not json")
            _write_hooks(base / "config" / "plugins" / "wild")
            status, detail = doctor._check_turbo_hook_conflicts(home=base)
            self.assertEqual(status, "warn")
            self.assertIn("wild", detail)
            self.assertNotIn("bad (", detail)

    def test_turbo_check_skips_plugins_disabled_in_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / ".gemini"
            _write_hooks(base / "config" / "plugins" / "noisy")
            (base / "config" / "config.json").write_text(
                json.dumps({"plugins": {"noisy": {"enabled": False}}}), encoding="utf-8"
            )
            status, detail = doctor._check_turbo_hook_conflicts(home=base)
            self.assertEqual(status, "ok")
            self.assertIn("skipped disabled plugin(s): noisy", detail)
            # Enabled (or unlisted) plugins are still flagged, with actionable remediation.
            (base / "config" / "config.json").write_text(
                json.dumps({"plugins": {"noisy": {"enabled": True}}}), encoding="utf-8"
            )
            status, detail = doctor._check_turbo_hook_conflicts(home=base)
            self.assertEqual(status, "warn")
            self.assertIn("Customizations -> Installed", detail)

    def test_gemini_settings_non_utf8_is_warn_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".gemini").mkdir()
            (Path(tmp) / ".gemini" / "settings.json").write_bytes(b"\xff\xff")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GEMINI_API_KEY", None)
                os.environ.pop("GOOGLE_API_KEY", None)
                status, detail = doctor._check_gemini_api_and_credits(home=Path(tmp))
            self.assertEqual(status, "warn")
            self.assertIn("could not parse", detail)

    def test_hooks_health_non_utf8_is_fail_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "hooks.json").write_bytes(b"\xff\xfe")
            status, detail = doctor._check_hooks_health(Path(tmp))
            self.assertEqual(status, "fail")
            self.assertIn("Invalid hooks.json", detail)

    def test_crashing_check_becomes_warn_and_run_doctor_completes(self) -> None:
        with mock.patch.object(doctor, "_check_runtime_env", side_effect=RuntimeError("boom")):
            report = doctor.run_doctor()
        row = next(c for c in report["checks"] if c["name"] == "runtime_env")
        self.assertEqual(row["status"], "warn")
        self.assertIn("boom", row["detail"])
        self.assertIn("warn_count", report)
        self.assertIn("fail_count", report)

    def test_exit_codes_and_strict_mode(self) -> None:
        def fake(checks: list[dict[str, str]]) -> dict:
            return {
                "ok": not any(c["status"] == "fail" for c in checks),
                "fail_count": sum(c["status"] == "fail" for c in checks),
                "warn_count": sum(c["status"] == "warn" for c in checks),
                "platform": "test",
                "wsl": False,
                "checks": checks,
            }

        warn_only = fake([{"name": "a", "status": "warn", "detail": "x"}])
        failing = fake([{"name": "a", "status": "fail", "detail": "x"}])
        clean = fake([{"name": "a", "status": "ok", "detail": "x"}])
        cases = [
            (warn_only, [], doctor.EXIT_OK),
            (warn_only, ["--strict"], doctor.EXIT_WARN_STRICT),
            (failing, ["--strict"], doctor.EXIT_FAIL),
            (failing, [], doctor.EXIT_FAIL),
            (clean, ["--strict"], doctor.EXIT_OK),
        ]
        for report, argv, expected in cases:
            buf = io.StringIO()
            with mock.patch.object(doctor, "run_doctor", return_value=report), redirect_stdout(buf):
                rc = doctor.main(argv)
            self.assertEqual(rc, expected, (report["checks"], argv))
        buf = io.StringIO()
        with mock.patch.object(doctor, "run_doctor", return_value=warn_only), redirect_stdout(buf):
            doctor.main(["--json", "--strict"])
        self.assertEqual(json.loads(buf.getvalue())["exit_code"], doctor.EXIT_WARN_STRICT)

    def test_homes_detail_mentions_hidden_homes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            homes = []
            for i in range(5):
                h = Path(tmp) / f"home{i}"
                h.mkdir()
                homes.append(h)
            with (
                mock.patch.object(doctor.tm, "candidate_antigravity_homes", return_value=homes),
                mock.patch.object(doctor.tm, "list_recent_conversations", return_value=[]),
            ):
                report = doctor.run_doctor()
        row = next(c for c in report["checks"] if c["name"] == "antigravity_homes")
        self.assertIn("5 home(s)", row["detail"])
        self.assertIn("(+2 more)", row["detail"])


class WriteAmpTests(unittest.TestCase):
    def test_idle_large_log_is_not_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "antigravity"
            _big_task_log(home, age_sec=10 * 86400)
            found = sb.scan_write_amp_warnings([home], caches_dir=Path(tmp) / "nocache")
            self.assertEqual(len(found), 1)
            self.assertFalse(found[0]["active"])
            self.assertIn("idle", found[0]["detail"])
            status, detail = doctor._check_ssd_write_amp([home])
            self.assertEqual(status, "ok")
            self.assertIn("idle task log", detail)
            self.assertIn("manually", detail)

    def test_active_large_log_warns_with_manual_remediation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "antigravity"
            log = _big_task_log(home)
            with mock.patch.object(Path, "home", return_value=Path(tmp)):
                status, detail = doctor._check_ssd_write_amp([home])
            self.assertEqual(status, "warn")
            self.assertIn("O_TRUNC", detail)
            self.assertIn("never deletes", detail)
            self.assertTrue(log.exists(), "doctor must never prune files")

    def test_overlapping_homes_are_not_double_counted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "antigravity"
            _big_task_log(real)
            alias = Path(tmp) / "alias-home"
            alias.symlink_to(real, target_is_directory=True)
            found = sb.scan_write_amp_warnings([real, alias], caches_dir=Path(tmp) / "nocache")
            self.assertEqual(len(found), 1)

    def test_storage_scan_handles_symlink_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "antigravity"
            conv = home / "brain" / "c1"
            conv.mkdir(parents=True)
            (conv / "f.txt").write_bytes(b"x" * 2048)
            (conv / "loop").symlink_to(conv, target_is_directory=True)
            res = sb.inspect_storage_bloat(lambda: [home])
            brain = next(a for a in res["areas"] if a["name"] == "brain")
            self.assertEqual(brain["files"], 1)
            self.assertTrue((conv / "f.txt").exists())


class DiagnosticsBundleTests(unittest.TestCase):
    def test_issue_title_is_scrubbed(self) -> None:
        with mock.patch.object(diag, "get_recent_errors", return_value=[]), mock.patch.dict(
            sys.modules, {"doctor": mock.Mock(run_doctor=lambda: {"checks": []})}
        ):
            bundle = diag.build_diagnostic_bundle({}, user_note="crash in /home/alice/project/x.py")
        title = parse_qs(urlsplit(bundle["issue_url"]).query)["title"][0]
        self.assertNotIn("alice", title)
        self.assertIn("<HOME>", title)

    def test_issue_url_respects_encoded_length_budget(self) -> None:
        markdown = ('{"k": "a b c %&\\n"}\n' * 2000)
        url = diag._issue_url("https://github.com/o/r", "[Bug] t", markdown)
        query = urlsplit(url).query
        self.assertLessEqual(len(query), diag._MAX_ISSUE_QUERY_CHARS)
        body = parse_qs(query)["body"][0]
        self.assertTrue(body.endswith("paste full diagnostics if needed)"))
        short = diag._issue_url("https://github.com/o/r", "t", "hello")
        self.assertEqual(parse_qs(urlsplit(short).query)["body"][0], "hello")


class SyncUpstreamOfflineTests(unittest.TestCase):
    def test_atom_prefers_alternate_link(self) -> None:
        atom = (
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Post</title>'
            '<link rel="self" href="https://x/feed/1"/><link rel="alternate" href="https://x/post/1"/>'
            "<updated>2026-12-01T00:00:00Z</updated><summary>Fish &amp;amp; chips</summary></entry></feed>"
        )
        posts = tracker.parse_rss_or_atom(atom)
        self.assertEqual(posts[0]["url"], "https://x/post/1")
        self.assertEqual(posts[0]["summary"], "Fish & chips")

    def test_strip_html_unescapes_entities_and_escaped_tags(self) -> None:
        self.assertEqual(tracker._strip_html("<p>A &amp; B</p> &lt;b&gt;C&lt;/b&gt;"), "A & B C")

    def test_term_safe_strips_ansi(self) -> None:
        self.assertEqual(tracker.term_safe("\x1b[31mred\x1b[0m\x07"), "[31mred[0m")

    def test_empty_llms_parse_is_error_and_prior_docs_preserved(self) -> None:
        def fake_fetch(url: str, timeout: int = 15) -> str:
            if url.endswith("llms.txt"):
                return "<html>Service temporarily unavailable</html>"
            raise OSError("offline")

        with (
            mock.patch.object(tracker, "fetch_url", side_effect=fake_fetch),
            mock.patch.object(tracker, "fetch_github_repo_state", side_effect=OSError("offline")),
        ):
            live = tracker.collect_live_state()
        self.assertTrue(any(e["kind"] == "llms" for e in live["errors"]))
        src = tracker.LLMS_SOURCES[0]["id"]
        prev = {"docs": {src: {"https://a": {"title": "A", "url": "https://a", "section": "S"}}}}
        merged = tracker.merge_preserving_on_error(prev, live)
        self.assertEqual(merged["docs"][src], prev["docs"][src])


@unittest.skipUnless(shutil.which("bash"), "bash required")
class InstallShTests(unittest.TestCase):
    def _run(self, home: Path, *args: str) -> subprocess.CompletedProcess:
        env = _isolated_env.isolated_env(home)
        env.pop("ANTIGRAVITY_HOME", None)
        env.pop("AGY_SCOPE_TELEMETRY_DIR", None)
        return subprocess.run(
            ["bash", str(REPO_ROOT / "install.sh"), *args],
            env=env, capture_output=True, text=True, timeout=60,
        )

    def test_purge_requires_uninstall_and_accepts_any_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            r = self._run(home, "--purge-data")
            self.assertEqual(r.returncode, 1)
            self.assertIn("only valid together", r.stderr)
            r = self._run(home, "--bogus")
            self.assertEqual(r.returncode, 1)
            r = self._run(home, "--purge-data", "--uninstall")
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_uninstall_purge_deletes_only_agy_scope_files_and_keeps_linked_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = home / ".gemini" / "antigravity"
            data.mkdir(parents=True)
            (data / "agy_scope_stats.db").write_text("x")
            (data / "other.json").write_text("keep")
            (data / "agy_scope_dir").mkdir()
            diag_dir = home / ".agy-scope"
            diag_dir.mkdir()
            (diag_dir / "recent_errors.json").write_text("[]")
            (diag_dir / "keep.txt").write_text("keep")
            dev = home / "devrepo"
            dev.mkdir()
            (dev / "file").write_text("keep")
            plugins = home / ".gemini" / "config" / "plugins"
            plugins.mkdir(parents=True)
            (plugins / "agy-scope").symlink_to(dev, target_is_directory=True)

            r = self._run(home, "--uninstall")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("were kept", r.stdout)
            self.assertFalse((plugins / "agy-scope").is_symlink())
            self.assertTrue((dev / "file").exists(), "linked checkout must survive uninstall")
            self.assertTrue((data / "agy_scope_stats.db").exists())

            r = self._run(home, "--uninstall", "--purge-data")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((data / "agy_scope_stats.db").exists())
            self.assertFalse((diag_dir / "recent_errors.json").exists())
            self.assertTrue((data / "other.json").exists())
            self.assertTrue((data / "agy_scope_dir").is_dir())
            self.assertTrue((diag_dir / "keep.txt").exists())

    def test_symlinked_install_is_not_git_pulled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            plugins = home / ".gemini" / "config" / "plugins"
            plugins.mkdir(parents=True)
            (plugins / "agy-scope").symlink_to(REPO_ROOT, target_is_directory=True)
            r = self._run(home)
            self.assertIn("not updating it", r.stdout)
            self.assertNotIn("Updating existing", r.stdout)
            self.assertIn("Next step", r.stdout)


class InstallPs1StaticTests(unittest.TestCase):
    def test_ps1_never_recursively_deletes_a_junction(self) -> None:
        text = (REPO_ROOT / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("ReparsePoint", text)
        self.assertIn("[System.IO.Directory]::Delete($TargetDir, $false)", text)
        self.assertIn("-PurgeData is only valid together with -Uninstall", text)


if __name__ == "__main__":
    unittest.main()
