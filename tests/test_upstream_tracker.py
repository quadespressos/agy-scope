#!/usr/bin/env python3
"""Offline unit tests for scripts/sync_upstream_docs.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sync_upstream_docs as tracker


SAMPLE_LLMS = """# Test Docs

## Customization
### Hooks & Plugins
- [Hooks reference](https://antigravity.google/docs/hooks): Configure PreInvocation and SessionStart hooks.
- [Build plugins](https://antigravity.google/docs/build-plugins): Package MCP servers and skills.

## Models
- [Gemini 4 Neon](https://aistudio.google.com/docs/models/gemini-4-neon.md): Frontier model specs.
- [Gemini 4 Neon (generateContent)](https://aistudio.google.com/docs/models/gemini-4-neon.md?generate-content=true): Legacy doc.
- [Privacy](https://antigravity.google/privacy): Privacy policy.
"""

SAMPLE_CHANGELOG = """# Changelog

## Antigravity App

### [v2.39.0](/releases?tab=hub&version=2.39.0 "View release 2.39.0")

Latest

December 10, 2026

### New MCP App panel and context controls

Summary line for release 2.39.0.

**Improvements:**

*   Added live context quota indicator in the message box.
*   Fixed plugin hooks bypassing confirmation prompts.

**Fixes:**

*   Fixed minor scrollbar flicker.

---

## Antigravity CLI

### [v1.5.20](/releases?tab=cli&version=1.5.20)

December 8, 2026

### Auto-compaction threshold flag

**Improvements:**

*   Added `--compact-threshold` for automatic `/compact`.
"""

SAMPLE_RSS = """\ufeff<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Bringing MCP Apps to Antigravity</title>
      <link>https://antigravity.google/blog/mcp-apps</link>
      <pubDate>Thu, 03 Dec 2026 12:00:00 GMT</pubDate>
      <description>&lt;p&gt;Build interactive side-panel plugins.&lt;/p&gt;</description>
    </item>
    <item>
      <title>Unrelated Weather Post</title>
      <link>https://example.com/weather</link>
      <pubDate>Wed, 02 Dec 2026 12:00:00 GMT</pubDate>
      <description>Sunny skies ahead.</description>
    </item>
  </channel>
</rss>
"""

SAMPLE_ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Feed</title>
  <entry>
    <title>Gemini 4 Carbon and /swarm</title>
    <link href="https://antigravity.google/blog/swarm"/>
    <published>2026-12-01T10:00:00Z</published>
    <summary>Multi-agent swarm orchestration.</summary>
  </entry>
</feed>
"""


class TestUpstreamTracker(unittest.TestCase):
    def test_parse_llms_txt_dedupes_legacy_and_classifies(self) -> None:
        docs = tracker.parse_llms_txt(SAMPLE_LLMS)
        self.assertEqual(len(docs), 4)
        self.assertNotIn(
            "https://aistudio.google.com/docs/models/gemini-4-neon.md?generate-content=true",
            docs,
        )
        hooks_doc = docs["https://antigravity.google/docs/hooks"]
        self.assertEqual(hooks_doc["section"], "Customization / Hooks & Plugins")
        self.assertEqual(hooks_doc["priority"], "CRITICAL")
        self.assertIn("hooks.json", hooks_doc["targets"])

        privacy_doc = docs["https://antigravity.google/privacy"]
        self.assertEqual(privacy_doc["priority"], "REFERENCE")

    def test_parse_changelog_md(self) -> None:
        cl = tracker.parse_changelog_md(SAMPLE_CHANGELOG)
        self.assertIn("Antigravity App", cl)
        self.assertIn("Antigravity CLI", cl)
        app_rel = cl["Antigravity App"][0]
        self.assertEqual(app_rel["version"], "v2.39.0")
        self.assertEqual(app_rel["date"], "December 10, 2026")
        self.assertEqual(app_rel["url"], "https://antigravity.google/releases?tab=hub&version=2.39.0")
        self.assertEqual(app_rel["improvements_count"], 2)
        self.assertEqual(app_rel["fixes_count"], 1)
        self.assertEqual(app_rel["priority"], "CRITICAL")

    def test_parse_rss_and_atom_with_bom_and_filter(self) -> None:
        rss_posts = tracker.parse_rss_or_atom(SAMPLE_RSS, filter_keywords=["antigravity", "mcp"])
        self.assertEqual(len(rss_posts), 1)
        self.assertEqual(rss_posts[0]["published"], "2026-12-03")
        self.assertEqual(rss_posts[0]["priority"], "CRITICAL")
        self.assertNotIn("<p>", rss_posts[0]["summary"])

        atom_posts = tracker.parse_rss_or_atom(SAMPLE_ATOM, filter_keywords=None)
        self.assertEqual(len(atom_posts), 1)
        self.assertEqual(atom_posts[0]["published"], "2026-12-01")
        self.assertEqual(atom_posts[0]["url"], "https://antigravity.google/blog/swarm")

    def test_compute_diff_and_blog_dedup(self) -> None:
        prev = {
            "last_synced_utc": "2026-12-06T00:00:00Z",
            "docs": {"antigravity_llms": tracker.parse_llms_txt(SAMPLE_LLMS)},
            "changelog": {"Antigravity App": []},
            "rss_posts": {"feed_a": [], "feed_b": []},
            "github_repos": {
                "google-antigravity/antigravity-cli": {
                    "category": "Antigravity CLI",
                    "why": "CLI updates",
                    "latest_tag": "1.5.24",
                    "latest_commit_sha": "aaaa1111",
                }
            },
        }
        curr_docs = dict(prev["docs"]["antigravity_llms"])
        curr_docs["https://antigravity.google/docs/new-mcp"] = {
            "title": "New MCP Guide",
            "url": "https://antigravity.google/docs/new-mcp",
            "section": "Customization",
            "description": "MCP Apps guide",
            "priority": "CRITICAL",
            "categories": ["Plugins, MCP & Side Panel"],
            "targets": ["scripts/mcp_server.py"],
        }
        dup_post = {
            "title": "MCP Apps Launch",
            "url": "https://blog.google/mcp-apps",
            "published": "2026-12-07",
            "summary": "MCP Apps",
            "priority": "CRITICAL",
            "categories": ["Plugins, MCP & Side Panel"],
            "targets": ["scripts/mcp_server.py"],
        }
        curr = {
            "last_synced_utc": "2026-12-07T00:00:00Z",
            "docs": {"antigravity_llms": curr_docs},
            "changelog": tracker.parse_changelog_md(SAMPLE_CHANGELOG),
            "rss_posts": {"feed_a": [dup_post], "feed_b": [dup_post]},
            "github_repos": {
                "google-antigravity/antigravity-cli": {
                    "category": "Antigravity CLI",
                    "why": "CLI updates",
                    "url": "https://github.com/google-antigravity/antigravity-cli",
                    "latest_tag": "1.5.25",
                    "release_date": "2026-12-07",
                    "release_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.25",
                    "latest_commit_sha": "bbbb2222",
                    "latest_commit_date": "2026-12-07",
                    "latest_commit_msg": "Release 1.5.25",
                }
            },
        }

        diff = tracker.compute_diff(prev, curr)
        self.assertFalse(diff["is_initial"])
        self.assertTrue(diff["has_changes"])
        self.assertEqual(len(diff["docs_added"]), 1)
        self.assertEqual(len(diff["changelog_new"]), 2)
        self.assertEqual(len(diff["github_updates"]), 1)
        # Cross-posted blog URL should only produce one action item
        blog_actions = [a for a in diff["action_items"] if a["kind"] == "blog"]
        self.assertEqual(len(blog_actions), 1)

    def test_merge_preserving_on_error(self) -> None:
        prev = {
            "docs": {"antigravity_llms": {"https://a": {"title": "A"}}},
            "changelog": {"Antigravity App": [{"version": "v2.38.0"}]},
            "rss_posts": {"deepmind_blog": [{"title": "Post"}]},
            "github_repos": {},
        }
        curr = {
            "docs": {},
            "changelog": {},
            "rss_posts": {},
            "github_repos": {},
            "errors": [
                {"kind": "llms", "source": "antigravity_llms", "error": "timeout"},
                {"kind": "rss", "source": "deepmind_blog", "error": "502"},
            ],
        }
        merged = tracker.merge_preserving_on_error(prev, curr)
        self.assertIn("antigravity_llms", merged["docs"])
        self.assertIn("deepmind_blog", merged["rss_posts"])

    def test_update_updates_md_prepends_new_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "UPDATES.md"
            diff1 = {
                "is_initial": True,
                "synced_utc": "2026-12-06T00:00:00Z",
                "has_changes": True,
                "docs_added": [],
                "docs_removed": [],
                "changelog_new": [],
                "rss_new": [],
                "github_updates": [],
                "action_items": [],
            }
            diff2 = {**diff1, "is_initial": False, "synced_utc": "2026-12-07T00:00:00Z"}
            tracker.update_updates_md(p, diff1)
            tracker.update_updates_md(p, diff2)
            text = p.read_text(encoding="utf-8")
            self.assertLess(text.index("2026-12-07"), text.index("2026-12-06"))

    def test_parse_gemini_changelog_md_and_error_isolation(self) -> None:
        sample = """# Release notes

## December 10, 2026  {% id="12-10-2026" %}

*   **Gemini Transcribe 1 (`gemini-transcribe-1`)**: Released on the
    [Interactions API](/docs/transcribe).

*   **Gemini Omni 1.1 Flash deprecation**: `gemini-omni-1.1-flash` is
    deprecated effective December 10, 2026.

## December 8, 2026  {% id="12-08-2026" %}

*   **Managed Agents Dashboard**: Observe agents in AI Studio.
"""
        parsed = tracker.parse_gemini_changelog_md(sample, max_entries=5)
        self.assertIn("Gemini API", parsed)
        entries = parsed["Gemini API"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["version"], "2026-12-10")
        self.assertEqual(entries[0]["date"], "December 10, 2026")
        self.assertEqual(entries[0]["url"], "https://ai.google.dev/gemini-api/docs/changelog#12-10-2026")
        self.assertEqual(entries[0]["improvements_count"], 2)
        self.assertEqual(entries[0]["priority"], "CRITICAL")
        self.assertIn("Gemini Transcribe 1 (`gemini-transcribe-1`)", entries[0]["headline"])

        # Verify partial changelog failure preserves only the failed source's slice
        prev = {
            "docs": {},
            "changelog": {
                "Antigravity App": [{"version": "v2.38.0"}],
                "Gemini API": [{"version": "2026-12-08"}],
            },
            "rss_posts": {},
            "github_repos": {},
        }
        curr = {
            "docs": {},
            "changelog": {"Antigravity App": [{"version": "v2.39.0"}]},
            "rss_posts": {},
            "github_repos": {},
            "errors": [{"kind": "gemini_changelog", "source": "gemini_api_changelog", "error": "503"}],
        }
        merged = tracker.merge_preserving_on_error(prev, curr)
        self.assertEqual(merged["changelog"]["Antigravity App"][0]["version"], "v2.39.0")
        self.assertEqual(merged["changelog"]["Gemini API"][0]["version"], "2026-12-08")


if __name__ == "__main__":
    unittest.main()
