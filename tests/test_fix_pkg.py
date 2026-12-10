"""Packaging, installer, .gitignore and upstream-tracker hardening tests (all offline)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(ROOT / "scripts"))

import sync_upstream_docs as tracker  # noqa: E402

GIT = shutil.which("git")
BASH = shutil.which("bash")


@unittest.skipUnless(BASH, "bash not available")
class InstallShTests(unittest.TestCase):
    def test_install_sh_syntax(self) -> None:
        proc = subprocess.run([BASH, "-n", str(ROOT / "install.sh")], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("set -euo pipefail", (ROOT / "install.sh").read_text(encoding="utf-8"))

    @unittest.skipUnless(GIT, "git not available")
    def test_install_update_uninstall_from_local_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home"
            home.mkdir()
            # A tiny local repo with a stub doctor: no network, and never runs real plugin code.
            src = tmp_path / "src"
            (src / "scripts").mkdir(parents=True)
            (src / "scripts" / "doctor.py").write_text("print('stub doctor ok')\n", encoding="utf-8")
            (src / "plugin.json").write_text("{}\n", encoding="utf-8")
            git_env = _isolated_env.isolated_env(home, GIT_CONFIG_NOSYSTEM="1")
            for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init"]):
                subprocess.run([GIT, "-C", str(src), *cmd], check=True, env=git_env, capture_output=True, timeout=30)

            env = _isolated_env.isolated_env(home, AGY_SCOPE_REPO=f"file://{src}", GIT_CONFIG_NOSYSTEM="1")
            target = home / ".gemini" / "config" / "plugins" / "agy-scope"

            def run(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [BASH, str(ROOT / "install.sh"), *args], env=env, capture_output=True, text=True, timeout=60
                )

            p = run()
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertTrue((target / "plugin.json").is_file())
            self.assertIn("stub doctor ok", p.stdout)

            p = run()  # update path: fast-forward pull
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertIn("Updating existing AGY Scope install", p.stdout)

            data_home = home / ".gemini" / "antigravity-insiders"
            data_home.mkdir(parents=True)
            db = data_home / "agy_scope_stats.db"
            db.write_text("x", encoding="utf-8")
            env["ANTIGRAVITY_HOME"] = str(data_home)

            p = run("--uninstall")
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertFalse(target.exists())
            self.assertTrue(db.exists(), "uninstall must keep data files without --purge-data")
            self.assertIn("agy_scope_stats.db", p.stdout)
            self.assertIn("--purge-data", p.stdout)

            p = run("--uninstall", "--purge-data")
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertFalse(db.exists())

            self.assertNotEqual(run("--bogus").returncode, 0)

    def test_install_sh_requires_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            # PATH with python3 but without git.
            (bindir / "python3").symlink_to(sys.executable)
            for tool in ("dirname", "mkdir", "awk"):
                found = shutil.which(tool)
                if found:
                    (bindir / tool).symlink_to(found)
            env = _isolated_env.isolated_env(tmp, PATH=str(bindir))
            p = subprocess.run([BASH, str(ROOT / "install.sh")], env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("git not found", p.stderr)


@unittest.skipUnless(GIT, "git not available")
class GitignoreTests(unittest.TestCase):
    def _ignored(self, rel: str) -> bool:
        p = subprocess.run(
            [GIT, "-C", str(ROOT), "check-ignore", "-q", "--no-index", rel], capture_output=True, timeout=10
        )
        if p.returncode not in (0, 1):
            self.skipTest(f"git check-ignore unavailable: {p.stderr!r}")
        return p.returncode == 0

    def test_docs_markdown_is_not_ignored(self) -> None:
        for rel in ("docs/upstream-tracker/CATALOG.md", "docs/upstream-tracker/UPDATES.md", "docs/new-guide.md", "NEW.md"):
            self.assertFalse(self._ignored(rel), rel)

    def test_private_notes_and_bytecode_are_ignored(self) -> None:
        for rel in (
            "ANTIGRAVITY_MARKET_NOTES.md",
            "ANTIGRAVITY_PLUGINS_50_PLUS_STARS.md",
            "NON_COMMODITY_BUSINESSES.md",
            "scripts/__pycache__/x.cpython-312.pyc",
            "tests/foo.pyc",
        ):
            self.assertTrue(self._ignored(rel), rel)


class PyprojectTests(unittest.TestCase):
    def test_pyproject_has_no_broken_entry_points(self) -> None:
        try:
            import tomllib
        except ImportError:  # Python 3.10
            self.skipTest("tomllib unavailable")
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertNotIn("scripts", data["project"])
        self.assertEqual(data["tool"]["setuptools"]["packages"], [])

    def test_pyproject_builds_wheel(self) -> None:
        try:
            import setuptools  # noqa: F401
        except ImportError:
            self.skipTest("setuptools not installed")
        if subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True).returncode != 0:
            self.skipTest("pip not available")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.mkdir()
            for name in ("pyproject.toml", "README.md", "LICENSE"):
                if (ROOT / name).exists():
                    shutil.copy2(ROOT / name, src / name)
            # Keep the real flat layout so setuptools' multi-top-level-dir check is exercised.
            for d in ("scripts", "tests", "ui", "skills"):
                (src / d).mkdir()
                (src / d / "placeholder.py").write_text("", encoding="utf-8")
            out = Path(tmp) / "out"
            p = subprocess.run(
                [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "-q", "-w", str(out), str(src)],
                capture_output=True,
                text=True,
                timeout=180,
                env=_isolated_env.isolated_env(tmp, PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INDEX="1"),
            )
            self.assertEqual(p.returncode, 0, msg=p.stdout + p.stderr)
            self.assertTrue(list(out.glob("agy_scope-*.whl")))


def _prev_state() -> dict:
    repo = tracker.GITHUB_REPOS[0]["repo"]
    return {
        "schema_version": 1,
        "last_synced_utc": "2026-01-01T00:00:00Z",
        "docs": {"antigravity_llms": {"https://antigravity.google/docs/a": {"title": "A", "url": "https://antigravity.google/docs/a", "section": "S", "priority": "LOW", "targets": [], "categories": []}}},
        "changelog": {},
        "rss_posts": {},
        "github_repos": {
            repo: {
                "repo": repo,
                "category": "x",
                "why": "y",
                "url": f"https://github.com/{repo}",
                "latest_tag": "v1.2.3",
                "latest_release_name": "v1.2.3",
                "release_date": "2026-01-01",
                "release_url": f"https://github.com/{repo}/releases/tag/v1.2.3",
                "latest_commit_sha": "abcdef1234",
                "latest_commit_date": "2026-01-01",
                "latest_commit_msg": "msg",
            }
        },
        "errors": [],
    }


class SyncUpstreamErrorHandlingTests(unittest.TestCase):
    def test_github_fetch_failure_keeps_prior_values(self) -> None:
        prev = _prev_state()
        repo = tracker.GITHUB_REPOS[0]["repo"]
        with mock.patch.object(tracker, "fetch_url", side_effect=urllib.error.URLError("offline")):
            live = tracker.collect_live_state()
        self.assertTrue(any(e["kind"] == "github" and e["source"] == repo for e in live["errors"]))
        self.assertNotIn("fetch_errors", live["github_repos"][repo])
        merged = tracker.merge_preserving_on_error(prev, live)
        self.assertEqual(merged["github_repos"][repo]["latest_tag"], "v1.2.3")
        self.assertEqual(merged["github_repos"][repo]["latest_commit_sha"], "abcdef1234")
        self.assertEqual(merged["docs"], prev["docs"])
        diff = tracker.compute_diff(prev, merged)
        self.assertFalse(diff["github_updates"])
        self.assertFalse(diff["has_changes"])

    def test_partial_github_failure_preserves_only_failed_part(self) -> None:
        repo_meta = tracker.GITHUB_REPOS[0]

        def fake_fetch(url: str, timeout: int = 15) -> str:
            if "/releases" in url:
                return json.dumps([{"tag_name": "v2.0.0", "name": "v2", "published_at": "2026-02-01T00:00:00Z", "html_url": "https://github.com/r/releases/v2"}])
            raise urllib.error.HTTPError(url, 403, "rate limited", {}, None)

        with mock.patch.object(tracker, "fetch_url", side_effect=fake_fetch):
            res = tracker.fetch_github_repo_state(repo_meta)
        self.assertEqual(set(res["fetch_errors"]), {"commits"})
        curr = {"docs": {}, "changelog": {}, "rss_posts": {}, "github_repos": {repo_meta["repo"]: dict(res)}, "errors": [
            {"kind": "github", "source": repo_meta["repo"], "part": "commits", "error": "403"}
        ]}
        curr["github_repos"][repo_meta["repo"]].pop("fetch_errors")
        merged = tracker.merge_preserving_on_error(_prev_state(), curr)
        info = merged["github_repos"][repo_meta["repo"]]
        self.assertEqual(info["latest_tag"], "v2.0.0")
        self.assertEqual(info["latest_commit_sha"], "abcdef1234")

    def test_check_exits_3_when_all_fetches_fail_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state_path.write_text(json.dumps(_prev_state()), encoding="utf-8")
            before = state_path.read_text(encoding="utf-8")
            with mock.patch.object(tracker, "fetch_url", side_effect=urllib.error.URLError("offline")), redirect_stdout(io.StringIO()):
                rc = tracker.main(["--check", "--state-dir", tmp])
            self.assertEqual(rc, tracker.EXIT_FETCH_ERRORS)
            self.assertEqual(rc, 3)
            self.assertEqual(state_path.read_text(encoding="utf-8"), before)
            self.assertFalse((Path(tmp) / "CATALOG.md").exists())

    def test_write_mode_failure_does_not_blank_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state_path.write_text(json.dumps(_prev_state()), encoding="utf-8")
            with mock.patch.object(tracker, "fetch_url", side_effect=urllib.error.URLError("offline")), redirect_stdout(io.StringIO()):
                tracker.main(["--state-dir", tmp])
            repo = tracker.GITHUB_REPOS[0]["repo"]
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["github_repos"][repo]["latest_tag"], "v1.2.3")
            self.assertEqual(saved["github_repos"][repo]["latest_commit_sha"], "abcdef1234")

    def test_oversized_response_is_rejected(self) -> None:
        class FakeResp(io.BytesIO):
            headers = mock.Mock(get=lambda *a, **k: "", get_content_charset=lambda: "utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        big = b"a" * (tracker.MAX_FETCH_BYTES + 10)
        with mock.patch.object(tracker.urllib.request, "urlopen", return_value=FakeResp(big)):
            with self.assertRaises(ValueError):
                tracker.fetch_url("https://example.invalid/x")

    def test_user_agent_points_at_repo(self) -> None:
        self.assertIn("github.com/quadespressos/agy-scope", tracker.USER_AGENT)


# A live Markdown link has an unescaped "](" ; "\\](" is inert literal text.
_UNESCAPED_JS_LINK = r"(?<!\\)\]\((?i:javascript):"


class MarkdownSanitizerTests(unittest.TestCase):
    def test_rejects_non_http_urls(self) -> None:
        for bad in ("javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:x", "/relative", "https://", "http://a b"):
            self.assertEqual(tracker.safe_url(bad), "", bad)
            self.assertNotIn("](", tracker.md_link("t", bad))
        self.assertEqual(tracker.safe_url("https://example.com/a(b)"), "https://example.com/a%28b%29")

    def test_escapes_link_text_and_table_breaks(self) -> None:
        out = tracker.md_link("x](javascript:alert(1)) | <img src=x>\nnext", "https://example.com")
        self.assertTrue(out.startswith("[x\\]"))
        self.assertNotRegex(out, r"(?<!\\)<img")  # escaped "\<" renders as literal text
        self.assertNotIn("\n", out)
        self.assertIn("\\|", out)

    def test_rendered_markdown_has_no_unsafe_links(self) -> None:
        state = _prev_state()
        repo = tracker.GITHUB_REPOS[0]["repo"]
        state["github_repos"][repo]["release_url"] = "javascript:alert(1)"
        state["github_repos"][repo]["latest_commit_msg"] = "evil [x](javascript:alert(2)) `code`"
        state["docs"]["antigravity_llms"]["javascript:alert(3)"] = {"title": "t]", "url": "javascript:alert(3)", "section": "S", "priority": "LOW", "targets": [], "categories": []}
        state["rss_posts"] = {tracker.RSS_SOURCES[0]["id"]: [{"title": "p", "url": "javascript:alert(4)", "published": "2026-01-01", "summary": "", "priority": "LOW", "categories": [], "targets": []}]}
        catalog = tracker.render_catalog_md(state)
        self.assertNotRegex(catalog, _UNESCAPED_JS_LINK)
        diff = {
            "is_initial": False, "synced_utc": "2026-01-02T00:00:00Z", "docs_added": [], "docs_removed": [], "changelog_new": [], "rss_new": [],
            "github_updates": [{"repo": repo, "category": "x", "why": "y", "prev_tag": "", "new_tag": "v9`]", "release_date": "", "release_url": "javascript:alert(5)", "prev_commit": "", "new_commit": "zz`<b>", "commit_date": "", "commit_msg": "[x](javascript:alert(6))"}],
            "action_items": [{"priority": "HIGH", "kind": "github", "title": "t", "url": "javascript:alert(7)", "targets": [], "categories": []}],
        }
        entry = tracker.render_update_entry_md(diff)
        self.assertNotRegex(entry, _UNESCAPED_JS_LINK)
        self.assertNotIn("<b>", entry)


class CriticalOnlyTests(unittest.TestCase):
    def test_critical_only_help_and_filter_agree(self) -> None:
        src = (ROOT / "scripts" / "sync_upstream_docs.py").read_text(encoding="utf-8")
        self.assertIn('help="Only show CRITICAL/HIGH action items', src)
        self.assertIn('i["priority"] in ("CRITICAL", "HIGH")', src)


if __name__ == "__main__":
    unittest.main()
