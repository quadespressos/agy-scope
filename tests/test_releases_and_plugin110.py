#!/usr/bin/env python3
"""Unit tests for releases.json upstream sync and Agent Plugins 1.1.0 / Gemini credits doctor checks."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parent
SCRIPTS_DIR = ROOT / "scripts"
sys.path.insert(0, str(TESTS_DIR))
import _isolated_env  # noqa: E402,F401

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import doctor  # noqa: E402
import sync_upstream_docs as tracker  # noqa: E402


class _FakeResp:
    def __init__(self, body: bytes, encoding: str = "") -> None:
        self._body = body
        self.headers = _FakeHeaders(encoding)

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class _FakeHeaders(dict):
    def __init__(self, content_encoding: str = "") -> None:
        super().__init__()
        if content_encoding:
            self["Content-Encoding"] = content_encoding

    def get_content_charset(self) -> str:
        return "utf-8"


class TestReleasesJsonSync(unittest.TestCase):
    def test_parse_releases_json_list_and_wrapped_schemas(self) -> None:
        payload = json.dumps({
            "releases": [
                {
                    "version": "v2.41.0",
                    "date": "2026-12-11",
                    "headline": "MCP App side-panel & PreInvocation hook updates",
                    "url": "/releases?version=2.41.0",
                    "improvements": ["Added MCP App panel support", "Updated hook timeout defaults"],
                    "fixes": ["Fixed transcript cache leak"],
                },
                {
                    "version": "v2.40.0",
                    "publishedAt": "2026-12-09",
                    "summary": "Minor UI polish",
                },
            ]
        })
        parsed = tracker.parse_releases_json(payload)
        self.assertEqual(len(parsed), 2)
        first = parsed[0]
        self.assertEqual(first["version"], "v2.41.0")
        self.assertEqual(first["product"], "Antigravity App")
        self.assertEqual(first["url"], "https://antigravity.google/releases?version=2.41.0")
        self.assertEqual(first["improvements_count"], 2)
        self.assertEqual(first["fixes_count"], 1)
        self.assertEqual(first["priority"], "CRITICAL")
        self.assertEqual(len(first["sha256"]), 12)

        # Product-keyed object schema + max_entries cap
        keyed = json.dumps({
            "Antigravity App": [{"version": "2.42.0", "summary": "App update"}],
            "Antigravity CLI": [{"version": "1.6.0", "summary": "CLI update"}],
        })
        capped = tracker.parse_releases_json(keyed, max_entries=1)
        self.assertEqual(len(capped), 1)
        self.assertEqual(capped[0]["version"], "2.42.0")

    def test_fetch_url_enforces_max_fetch_bytes(self) -> None:
        oversized = b"x" * (tracker.MAX_FETCH_BYTES + 1)
        with mock.patch.object(tracker.urllib.request, "urlopen", return_value=_FakeResp(oversized)):
            with self.assertRaises(ValueError):
                tracker.fetch_url(tracker.RELEASES_JSON_SOURCE["url"])

    def test_collect_and_merge_preserving_on_releases_json_error(self) -> None:
        prev = {
            "docs": {},
            "changelog": {"Antigravity App": [{"version": "v2.39.0"}]},
            "app_releases": [{"version": "v2.39.0", "product": "Antigravity App"}],
            "rss_posts": {},
            "github_repos": {},
        }

        def fake_fetch(url: str, timeout: int = 15) -> str:
            if url == tracker.RELEASES_JSON_SOURCE["url"]:
                raise ValueError("response exceeds 8388608 bytes")
            if url == tracker.CHANGELOG_SOURCE["url"]:
                return "## Antigravity App\n\n### [v2.40.0](/releases?v=2.40.0)\n\nDecember 10, 2026\n"
            if url == tracker.GEMINI_CHANGELOG_SOURCE["url"]:
                return ""
            if url.endswith("llms.txt"):
                return "# Docs\n"
            return "<rss><channel></channel></rss>"

        with (
            mock.patch.object(tracker, "fetch_url", side_effect=fake_fetch),
            mock.patch.object(
                tracker,
                "fetch_github_repo_state",
                side_effect=lambda m: {"category": m["category"], "why": m["why"], "url": ""},
            ),
        ):
            live = tracker.collect_live_state()

        errs = [e for e in live["errors"] if e["kind"] == "releases_json"]
        self.assertEqual(len(errs), 1)
        self.assertEqual(live["app_releases"], [])

        merged = tracker.merge_preserving_on_error(prev, live)
        self.assertEqual(merged["app_releases"][0]["version"], "v2.39.0")
        self.assertEqual(merged["changelog"]["Antigravity App"][0]["version"], "v2.40.0")

    def test_diff_and_markdown_render_for_app_releases(self) -> None:
        prev = {
            "docs": {"antigravity_llms": {"https://a": {"title": "A", "url": "https://a", "section": "S", "priority": "LOW", "targets": []}}},
            "changelog": {},
            "app_releases": [{"version": "v2.40.0", "product": "Antigravity App"}],
            "rss_posts": {},
            "github_repos": {},
        }
        curr_rel = tracker.parse_releases_json(json.dumps([
            {
                "version": "v2.41.0",
                "date": "2026-12-11",
                "headline": "Hooks and MCP App release",
                "url": "/releases?v=2.41.0",
            }
        ]))
        curr = {
            "last_synced_utc": "2026-12-11T12:00:00Z",
            "docs": prev["docs"],
            "changelog": {},
            "app_releases": curr_rel,
            "rss_posts": {},
            "github_repos": {},
        }
        diff = tracker.compute_diff(prev, curr)
        self.assertTrue(diff["has_changes"])
        self.assertEqual(len(diff["app_releases_new"]), 1)
        self.assertTrue(any(a["kind"] == "releases_json" for a in diff["action_items"]))

        catalog_md = tracker.render_catalog_md(curr)
        self.assertIn("releases.json", catalog_md)
        updates_md = tracker.render_update_entry_md(diff)
        self.assertIn("v2.41.0", updates_md)


class TestDoctorPlugin110AndGeminiCredits(unittest.TestCase):
    def test_plugin_110_bundle_passes_on_repo(self) -> None:
        status, detail = doctor._check_plugin_110_bundle(ROOT)
        self.assertEqual(status, "ok", msg=detail)
        self.assertIn("agy-scope", detail)

    def test_plugin_110_bundle_detects_missing_mcp_entrypoint_and_bad_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugin.json").write_text(json.dumps({"name": "demo-plug"}), encoding="utf-8")
            (root / "hooks.json").write_text(
                json.dumps({"other-ns": {"SessionStart": [{"type": "command", "command": "echo ok"}]}}),
                encoding="utf-8",
            )
            (root / "mcp_config.json").write_text(
                json.dumps({
                    "mcpServers": {
                        "demo": {
                            "command": "python3",
                            "args": ["${PLUGIN_ROOT}/scripts/missing_server.py"],
                        }
                    }
                }),
                encoding="utf-8",
            )
            status, detail = doctor._check_plugin_110_bundle(root)
            self.assertEqual(status, "fail")
            self.assertIn("missing non-empty 'version'", detail)
            self.assertIn("entrypoint missing: scripts/missing_server.py", detail)

    def test_gemini_api_and_credits_never_leaks_secret_or_breaks_ok(self) -> None:
        secret = "AIza" + "SyTestSecretValue1234567890"
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            gdir = home / ".gemini"
            gdir.mkdir(parents=True)
            (gdir / "settings.json").write_text(
                json.dumps({"security": {"auth": {"selectedType": "gemini-api-key"}}}),
                encoding="utf-8",
            )
            (gdir / "oauth_creds.json").write_text("{}", encoding="utf-8")

            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": secret}, clear=False):
                os.environ.pop("GOOGLE_API_KEY", None)
                status, detail = doctor._check_gemini_api_and_credits(home=home)
                self.assertEqual(status, "ok")
                self.assertIn("GEMINI_API_KEY set", detail)
                self.assertIn("CLI auth=gemini-api-key", detail)
                self.assertIn("CLI OAuth creds present", detail)
                self.assertNotIn(secret, detail)

            # Both keys set -> warn, but never fail and never break report["ok"]
            with mock.patch.dict(
                os.environ,
                {"GEMINI_API_KEY": secret, "GOOGLE_API_KEY": "AIza" + "SyOtherKey987654321"},
                clear=False,
            ):
                status, detail = doctor._check_gemini_api_and_credits(home=home)
                self.assertEqual(status, "warn")
                self.assertNotIn(secret, detail)
                report = doctor.run_doctor()
                self.assertTrue(report["ok"])
                names = {c["name"] for c in report["checks"]}
                self.assertIn("plugin_110_manifest", names)
                self.assertIn("gemini_api_credits", names)


if __name__ == "__main__":
    unittest.main()
