"""Tests for update awareness: version source of truth, cached status, offline hints, opt-in refresh, wiring."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import update_check as uc  # noqa: E402


def _fake_root(tmp: str, version: str = "0.3.0", git: bool = True, fetch_age_days: float | None = None) -> Path:
    root = Path(tmp) / "plugin"
    root.mkdir()
    (root / "plugin.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    if git:
        (root / ".git").mkdir()
        for name in ("HEAD", "FETCH_HEAD"):
            p = root / ".git" / name
            p.write_text("x", encoding="utf-8")
            if fetch_age_days is not None:
                old = time.time() - fetch_age_days * 86400
                os.utime(p, (old, old))
    return root


class CacheIsolation(unittest.TestCase):
    """Each test gets its own Antigravity home so the cache file never leaks between tests."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        patcher = mock.patch.object(uc, "_state_dir", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(uc.OPT_IN_ENV, None)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write_cache(self, **data) -> Path:
        path = self.home / uc.CACHE_NAME
        path.write_text(json.dumps({"checked_at": time.time(), **data}), encoding="utf-8")
        return path


class VersionSourceOfTruth(unittest.TestCase):
    def test_all_declared_versions_match_plugin_json(self) -> None:
        version = uc.installed_version(ROOT)
        self.assertIsNotNone(uc.parse_version(version))
        ext = json.loads((ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
        self.assertEqual(ext["version"], version)
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{version}"', pyproject)
        viewer = (ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn(f"appInfo: {{ name: 'AGY Scope', version: '{version}' }}", viewer)

    def test_changelog_has_entry_for_current_version(self) -> None:
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertRegex(changelog, rf"## \[{re.escape(uc.installed_version(ROOT))}\]")

    def test_parse_and_newest(self) -> None:
        self.assertEqual(uc.parse_version("v1.10.2"), (1, 10, 2))
        self.assertIsNone(uc.parse_version("v1.2"))
        self.assertIsNone(uc.parse_version("nightly"))
        self.assertEqual(uc._newest(["v0.9.0", "v0.10.0", "junk", "v0.3.1"]), "v0.10.0")
        self.assertIsNone(uc._newest(["junk"]))

    def test_unreadable_plugin_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(uc.installed_version(Path(tmp)), "0.0.0")

    def test_github_slug(self) -> None:
        self.assertEqual(uc._github_slug("https://github.com/quadespressos/agy-scope.git"), "quadespressos/agy-scope")
        self.assertEqual(uc._github_slug("git@github.com:a/b.git"), "a/b")
        self.assertIsNone(uc._github_slug("https://example.com/a/b"))


class CachedStatusAndNotice(CacheIsolation):
    def test_newer_release_in_cache_produces_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, "0.3.0")
            self.write_cache(latest="0.4.0", current="0.3.0")
            status = uc.cached_status(root)
            self.assertTrue(status["update_available"])
            notice = uc.update_notice(root)
            self.assertIn("v0.4.0 is available", notice)
            self.assertIn("v0.3.0", notice)

    def test_notice_disappears_after_user_updates(self) -> None:
        """The cache said 0.4.0 was newer; once 0.4.0 is installed it must stop nagging without a re-check."""
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, "0.4.0")
            self.write_cache(latest="0.4.0", current="0.3.0")
            self.assertFalse(uc.cached_status(root)["update_available"])
            self.assertIsNone(uc.update_notice(root))

    def test_corrupt_or_symlinked_cache_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp)
            (self.home / uc.CACHE_NAME).write_text("{not json", encoding="utf-8")
            self.assertIsNone(uc.cached_status(root))
            (self.home / uc.CACHE_NAME).unlink()
            (self.home / uc.CACHE_NAME).write_text("[]", encoding="utf-8")
            self.assertIsNone(uc.cached_status(root))

    def test_stale_git_install_hint_offline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, fetch_age_days=45)
            hint = uc.update_notice(root)
            self.assertIsNotNone(hint)
            self.assertIn("45 days", hint)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(uc.update_notice(_fake_root(tmp, fetch_age_days=3)))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(uc.update_notice(_fake_root(tmp, git=False)))

    def test_opt_in_suppresses_age_based_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, fetch_age_days=90)
            with mock.patch.dict(os.environ, {uc.OPT_IN_ENV: "1"}):
                self.assertIsNone(uc.update_notice(root))


class CheckNow(CacheIsolation):
    def test_git_install_compares_newest_tag_and_writes_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, "0.3.0")
            with mock.patch.object(uc, "_latest_tag_from_git", return_value=("v0.5.1", None)):
                res = uc.check_now(root)
            self.assertTrue(res["update_available"])
            self.assertEqual(res["latest"], "0.5.1")
            self.assertEqual(res["source"], "git")
            cached = json.loads((self.home / uc.CACHE_NAME).read_text(encoding="utf-8"))
            self.assertEqual(cached["latest"], "0.5.1")
            self.assertIn("Update available: v0.5.1", uc.format_result(res))

    def test_zip_install_uses_github_and_handles_no_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, "0.3.0", git=False)
            with mock.patch.object(uc, "_latest_tag_from_github", return_value=(None, None)) as gh:
                res = uc.check_now(root)
            gh.assert_called_once_with("quadespressos/agy-scope")
            self.assertFalse(res["update_available"])
            self.assertIn("No published releases", uc.format_result(res))

    def test_network_error_is_reported_not_raised(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp)
            with mock.patch.object(uc, "_latest_tag_from_git", return_value=(None, "git ls-remote failed: offline")):
                res = uc.check_now(root)
            self.assertFalse(res["update_available"])
            self.assertIn("Could not check for updates", uc.format_result(res))

    def test_older_or_equal_remote_is_not_an_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _fake_root(tmp, "0.3.0")
            for tag in ("v0.3.0", "v0.2.9"):
                with mock.patch.object(uc, "_latest_tag_from_git", return_value=(tag, None)):
                    self.assertFalse(uc.check_now(root, write_cache=False)["update_available"])


class OptInBackgroundRefresh(CacheIsolation):
    def test_off_by_default(self) -> None:
        with mock.patch("subprocess.Popen") as popen:
            self.assertFalse(uc.maybe_spawn_background_refresh())
        popen.assert_not_called()

    def test_isolation_flag_blocks_spawn(self) -> None:
        with mock.patch.dict(os.environ, {uc.OPT_IN_ENV: "1", "AGY_SCOPE_NO_BACKGROUND_REFRESH": "1"}), mock.patch(
            "subprocess.Popen"
        ) as popen:
            self.assertFalse(uc.maybe_spawn_background_refresh())
        popen.assert_not_called()

    def test_spawns_weekly_at_most_once(self) -> None:
        env = {uc.OPT_IN_ENV: "1", "AGY_SCOPE_NO_BACKGROUND_REFRESH": ""}
        with mock.patch.dict(os.environ, env), mock.patch("subprocess.Popen") as popen:
            self.assertTrue(uc.maybe_spawn_background_refresh())
            # The placeholder written before spawning stops a second concurrent SessionStart from spawning again.
            self.assertFalse(uc.maybe_spawn_background_refresh())
        self.assertEqual(popen.call_count, 1)
        self.assertIn("--refresh", popen.call_args[0][0])

    def test_respawns_when_cache_is_older_than_a_week(self) -> None:
        path = self.write_cache(latest="0.3.0")
        old = time.time() - uc.CHECK_INTERVAL_S - 60
        os.utime(path, (old, old))
        with mock.patch.dict(os.environ, {uc.OPT_IN_ENV: "1", "AGY_SCOPE_NO_BACKGROUND_REFRESH": ""}), mock.patch(
            "subprocess.Popen"
        ) as popen:
            self.assertTrue(uc.maybe_spawn_background_refresh())
        popen.assert_called_once()


class Wiring(unittest.TestCase):
    def test_session_start_mentions_update_once_and_skips_subagents(self) -> None:
        import hook_runner as hr

        notice = "AGY Scope v9.9.9 is available (installed: v0.3.0)."
        with mock.patch.object(uc, "update_notice", return_value=notice), mock.patch.object(
            uc, "maybe_spawn_background_refresh", return_value=False
        ), mock.patch.dict(os.environ, {"AGY_SCOPE_AUTO_OPEN": "0"}):
            out = hr.handle_session_start({"conversationId": ""})
            text = json.dumps(out)
            self.assertIn("v9.9.9 is available", text)
            self.assertEqual(text.count("v9.9.9"), 1)
            with mock.patch.object(hr.tm, "is_subagent_session", return_value=True):
                sub = hr.handle_session_start({"conversationId": ""})
            self.assertNotIn("v9.9.9", json.dumps(sub))

    def test_session_start_survives_update_check_failure(self) -> None:
        import hook_runner as hr

        with mock.patch.object(uc, "update_notice", side_effect=RuntimeError("boom")), mock.patch.object(
            uc, "maybe_spawn_background_refresh", return_value=False
        ):
            hr.handle_session_start({"conversationId": ""})

    def test_doctor_reports_version_offline_and_checks_online_on_request(self) -> None:
        import doctor

        with mock.patch.object(uc, "check_now") as check:
            status, detail = doctor._check_plugin_version()
            check.assert_not_called()
        self.assertEqual(status, "ok")
        self.assertIn(uc.installed_version(), detail)
        fake = {"current": "0.3.0", "latest": "0.4.0", "update_available": True, "error": None}
        with mock.patch.object(uc, "check_now", return_value=fake):
            status, detail = doctor._check_plugin_version(check_updates=True)
        self.assertEqual(status, "warn")
        self.assertIn("v0.4.0", detail)

    def test_dashboard_payload_carries_plugin_info(self) -> None:
        import mcp_server as ms

        info = ms._plugin_update_info()
        self.assertEqual(info["version"], uc.installed_version())
        self.assertIn("update_available", info)

    def test_viewer_banner_uses_text_content(self) -> None:
        viewer = (ROOT / "ui" / "viewer.html").read_text(encoding="utf-8")
        self.assertIn('id="updateBanner"', viewer)
        fn = viewer[viewer.index("function renderUpdateBanner"):]
        fn = fn[: fn.index("\n    }\n")]
        self.assertIn("textContent", fn)
        self.assertNotIn("innerHTML", fn)

    def test_purge_lists_cover_update_cache(self) -> None:
        self.assertTrue(uc.CACHE_NAME.startswith("agy_scope_"))


if __name__ == "__main__":
    unittest.main()
