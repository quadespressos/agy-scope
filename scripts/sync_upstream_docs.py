#!/usr/bin/env python3
"""Sync and diff official Google Antigravity & Gemini API upstream docs,
changelogs, GitHub releases, and engineering blog RSS feeds.

Generates:
  - docs/upstream-tracker/state.json   (machine-readable snapshot for diffing)
  - docs/upstream-tracker/CATALOG.md   (complete categorized inventory of all docs & sources)
  - docs/upstream-tracker/UPDATES.md   (diff log + prioritized agy-scope optimization actions)

Zero external dependencies (Python 3 stdlib only).

Maintainer-only tool: this is the ONLY script in agy-scope that uses the network.
It is never run by the hooks, the MCP server or the sidecar.

Exit codes:
  0  success (or, with --check, no upstream changes and every source fetched)
  2  --check: upstream changes detected (some sources may also have failed)
  3  --check: no changes detected but one or more sources failed to fetch, so
     the result is unreliable (e.g. offline or GitHub rate-limited)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import gzip
import hashlib
import html
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = REPO_ROOT / "docs" / "upstream-tracker"
USER_AGENT = "agy-scope-upstream-tracker/1.0 (+https://github.com/quadespressos/agy-scope)"
# Hard caps so a hostile/broken upstream cannot exhaust memory (raw body and gunzipped body).
MAX_FETCH_BYTES = 8 * 1024 * 1024
EXIT_CHANGES = 2
EXIT_FETCH_ERRORS = 3

# ---------------------------------------------------------------------------
# Tracked upstream sources
# ---------------------------------------------------------------------------

LLMS_SOURCES: list[dict[str, str]] = [
    {
        "id": "antigravity_llms",
        "name": "Google Antigravity Docs (llms.txt)",
        "url": "https://antigravity.google/llms.txt",
        "docs_root": "https://antigravity.google/docs",
    },
    {
        "id": "gemini_api_llms",
        "name": "Gemini API & AI Studio Docs (llms.txt)",
        "url": "https://ai.google.dev/gemini-api/docs/llms.txt",
        "docs_root": "https://aistudio.google.com/docs",
    },
]

CHANGELOG_SOURCE: dict[str, str] = {
    "id": "antigravity_changelog",
    "name": "Google Antigravity Changelog",
    "url": "https://antigravity.google/docs/changelog.md",
}

GEMINI_CHANGELOG_SOURCE: dict[str, str] = {
    "id": "gemini_api_changelog",
    "name": "Gemini API Changelog",
    "url": "https://aistudio.google.com/docs/changelog.md",
    "web_url": "https://ai.google.dev/gemini-api/docs/changelog",
}

RELEASES_JSON_SOURCE: dict[str, str] = {
    "id": "antigravity_releases_json",
    "name": "Google Antigravity Releases API",
    "url": "https://antigravity.google/api/releases.json",
}

RSS_SOURCES: list[dict[str, Any]] = [
    {
        "id": "antigravity_blog",
        "name": "Google Antigravity Blog",
        "url": "https://antigravity.google/blog/rss.xml",
        "filter_keywords": None,  # Keep all posts
        "max_items": 30,
    },
    {
        "id": "blog_google_ai",
        "name": "Google Blog — AI",
        "url": "https://blog.google/innovation-and-ai/technology/ai/rss/",
        "filter_keywords": [
            "antigravity",
            "gemini",
            "agent",
            "coding",
            "mcp",
            "cli",
            "developer",
            "sdk",
            "context",
        ],
        "max_items": 20,
    },
    {
        "id": "blog_google_dev",
        "name": "Google Blog — Developers & Tools",
        "url": "https://blog.google/innovation-and-ai/technology/developers-tools/rss/",
        "filter_keywords": [
            "antigravity",
            "gemini",
            "agent",
            "coding",
            "mcp",
            "cli",
            "sdk",
            "ai studio",
            "plugin",
        ],
        "max_items": 20,
    },
    {
        "id": "developers_googleblog",
        "name": "Google Developers Blog",
        "url": "https://developers.googleblog.com/rss/",
        "filter_keywords": [
            "antigravity",
            "gemini",
            "agent",
            "mcp",
            "cli",
            "sdk",
            "ai studio",
            "genai",
            "context caching",
        ],
        "max_items": 20,
    },
    {
        "id": "deepmind_blog",
        "name": "Google DeepMind Blog",
        "url": "https://deepmind.google/blog/rss.xml",
        "filter_keywords": [
            "antigravity",
            "gemini",
            "agent",
            "coding",
            "code",
            "reasoning",
        ],
        "max_items": 15,
    },
    {
        "id": "discuss_google_ai",
        "name": "Google AI Developers Forum",
        "url": "https://discuss.ai.google.dev/latest.rss",
        "filter_keywords": [
            "antigravity",
            "gemini 4",
            "acp",
            "mcp",
            "cli",
            "hooks",
            "quota",
            "caching",
            "cache",
            "interactions api",
            "deprecat",
            "plugin",
            "skill",
            "swarm",
        ],
        "max_items": 15,
    },
]

GITHUB_REPOS: list[dict[str, str]] = [
    {
        "repo": "google-antigravity/antigravity-cli",
        "category": "Antigravity CLI",
        "why": "CLI harness, slash commands, statusline, headless & ACP protocol changes",
    },
    {
        "repo": "google-antigravity/antigravity-sdk-python",
        "category": "Antigravity SDK",
        "why": "Programmatic agent leasing, tool registration, and orchestration APIs",
    },
    {
        "repo": "google-gemini/gemini-skills",
        "category": "Gemini Skills & Plugin",
        "why": "Official Google plugin/skill patterns, hooks, and subagent conventions",
    },
    {
        "repo": "google-gemini/gemini-api-cli",
        "category": "Gemini API CLI",
        "why": "Stateless Gemini CLI updates and Interactions API defaults",
    },
    {
        "repo": "googleapis/python-genai",
        "category": "Google GenAI Python SDK",
        "why": "Model IDs, Interactions API, context caching, and token usage schema",
    },
    {
        "repo": "googleapis/js-genai",
        "category": "Google GenAI JS/TS SDK",
        "why": "Model IDs, Live API, and Interactions API client updates",
    },
]

ENGINEER_WATCHLIST: list[dict[str, str]] = [
    {
        "who": "Varun Mohan",
        "role": "Director of Software Engineering, Google DeepMind (Antigravity Lead)",
        "channels": "X (@_mohans), blog.google, antigravity.google/blog",
        "focus": "Antigravity architecture, /swarm, Orchestrator, ToS/harness policy, releases",
    },
    {
        "who": "Logan Kilpatrick",
        "role": "Group Product Manager, Google AI Studio & Gemini API",
        "channels": "X (@OfficialLoganK), aistudio.google.com, developers.googleblog.com",
        "focus": "Gemini 4 launches, pricing/rate limits, context caching, Interactions API",
    },
    {
        "who": "Google Antigravity Official",
        "role": "Product & Engineering Team",
        "channels": "https://antigravity.google/blog, https://antigravity.google/releases, https://antigravity.google/newsletter",
        "focus": "Release notes, plugin/MCP App updates, hooks, CLI & App changelog",
    },
    {
        "who": "Google AI for Developers",
        "role": "Developer Relations & SDK Engineering",
        "channels": "https://aistudio.google.com/docs, https://developers.googleblog.com, YouTube (@GoogleDevelopers)",
        "focus": "Model specs, deprecations, coding agent setup, MCP docs server",
    },
]

# ---------------------------------------------------------------------------
# Impact classification rules mapping upstream changes -> agy-scope files
# ---------------------------------------------------------------------------

IMPACT_RULES: list[dict[str, Any]] = [
    {
        "id": "hooks",
        "priority": "CRITICAL",
        "label": "Hooks & Lifecycle",
        "patterns": [
            r"\bhooks?\b",
            r"preinvocation",
            r"sessionstart",
            r"pretooluse",
            r"posttooluse",
            r"hooks\.json",
        ],
        "targets": ["hooks.json", "scripts/hook_runner.py"],
    },
    {
        "id": "plugins_mcp",
        "priority": "CRITICAL",
        "label": "Plugins, MCP & Side Panel",
        "patterns": [
            r"\bplugins?\b",
            r"\bmcp\b",
            r"side[- ]?panel",
            r"overview panel",
            r"auxiliary pane",
            r"ui plugin",
            r"agent plugins",
        ],
        "targets": [
            "plugin.json",
            "mcp_config.json",
            "scripts/mcp_server.py",
            "scripts/pane_state.py",
            "ui/viewer.html",
        ],
    },
    {
        "id": "models_pricing_context",
        "priority": "CRITICAL",
        "label": "Models, Pricing, Context & Quota",
        "patterns": [
            r"\bpricing\b",
            r"\bcredits?\b",
            r"\bquota\b",
            r"\bcontext\b",
            r"\bcompact\b",
            r"cache|caching",
            r"gemini[- ]?4",
            r"\bneon\b|\bhydrogen\b|\bcarbon\b|\bargon\b",
            r"models?\.md|/docs/models",
            r"rate[- ]?limit",
            r"token",
            r"deprecat|shutting down",
            r"interactions api",
            r"\bbanked\b|\bvault\b",
            r"\bdeferred\b|\bflex[- ]inference\b",
            r"live[- ]translate|transcribe|nano[- ]banana",
        ],
        "targets": [
            "scripts/pricing_and_cost.py",
            "scripts/quota_collector.py",
            "scripts/transcript_metrics.py",
        ],
    },
    {
        "id": "swarm_subagents",
        "priority": "HIGH",
        "label": "Swarm, Subagents & Workflows",
        "patterns": [
            r"\bswarm\b",
            r"sub[- ]?agents?",
            r"teamwork",
            r"dynamic[- ]workflows?",
            r"run-workflow",
            r"orchestrator",
            r"remote[- ]agents?",
            r"automation",
            r"schedule",
        ],
        "targets": [
            "scripts/subagent_ledger.py",
            "scripts/fanout_detectors.py",
            "scripts/worker_health.py",
            "scripts/transcript_metrics.py",
        ],
    },
    {
        "id": "cli_surfaces_customizations",
        "priority": "HIGH",
        "label": "CLI, Storage, Skills & Rules",
        "patterns": [
            r"\bcli\b",
            r"statusline",
            r"headless",
            r"\bacp\b",
            r"transcript",
            r"\bstorage\b",
            r"sandbox",
            r"permissions?",
            r"\brules?\b",
            r"\bskills?\b",
            r"agents\.md",
            r"customizations?",
            r"\bwsl\b",
        ],
        "targets": [
            "scripts/home_paths.py",
            "scripts/storage_and_bloat.py",
            "scripts/doctor.py",
            "rules/AGENTS.md",
            "skills/agy-scope/SKILL.md",
        ],
    },
]

PRIORITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "REFERENCE": 3}


def classify_impact(title: str, text: str = "", url: str = "") -> dict[str, Any]:
    """Classify an upstream doc/post/changelog entry by its impact on agy-scope."""
    haystack = f"{title} {text} {url}".lower()
    best_priority = "REFERENCE"
    matched_labels: list[str] = []
    targets: list[str] = []

    for rule in IMPACT_RULES:
        if any(re.search(pat, haystack) for pat in rule["patterns"]):
            matched_labels.append(rule["label"])
            if PRIORITY_ORDER[rule["priority"]] < PRIORITY_ORDER[best_priority]:
                best_priority = rule["priority"]
            for t in rule["targets"]:
                if t not in targets:
                    targets.append(t)

    return {
        "priority": best_priority,
        "categories": matched_labels,
        "targets": targets,
    }


# ---------------------------------------------------------------------------
# HTTP fetching helpers
# ---------------------------------------------------------------------------


def fetch_url(url: str, timeout: int = 15) -> str:
    """Fetch URL content as UTF-8 text using stdlib urllib."""
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if gh_token and urllib.parse.urlsplit(url).hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {gh_token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(MAX_FETCH_BYTES + 1)
        if len(raw) > MAX_FETCH_BYTES:
            raise ValueError(f"response exceeds {MAX_FETCH_BYTES} bytes")
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                raw = gz.read(MAX_FETCH_BYTES + 1)
            if len(raw) > MAX_FETCH_BYTES:
                raise ValueError(f"decompressed response exceeds {MAX_FETCH_BYTES} bytes")
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except LookupError:  # bogus/unknown charset label from the server
            return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Markdown sanitizing (all fetched text is untrusted)
# ---------------------------------------------------------------------------

_MD_ESCAPE_RE = re.compile(r"([\\`*_\[\]<>|])")


def md_text(value: Any, limit: int | None = None) -> str:
    """Render untrusted text as inert single-line Markdown (no links, HTML, code or table breaks)."""
    text = " ".join(str(value or "").split())
    if limit is not None and len(text) > limit:
        text = text[:limit].rstrip()
    return _MD_ESCAPE_RE.sub(r"\\\1", text)


def safe_url(value: Any) -> str:
    """Return the URL if it is absolute http(s); otherwise "" (blocks javascript:, data:, etc.)."""
    url = str(value or "").strip()
    if not url or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    return url.replace("(", "%28").replace(")", "%29").replace("<", "%3C").replace(">", "%3E")


def md_link(text: Any, url: Any, limit: int | None = None) -> str:
    """Markdown link with escaped text; falls back to plain escaped text for unsafe URLs."""
    label = md_text(text, limit) or "link"
    href = safe_url(url)
    return f"[{label}]({href})" if href else label


def _sha(value: Any) -> str:
    return re.sub(r"[^0-9a-fA-F]", "", str(value or ""))[:40]


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

LINK_LINE_RE = re.compile(r"^\s*-\s+\[([^\]]+)\]\(([^)]+)\)(?::\s*(.*))?$")


def parse_llms_txt(content: str, deduplicate_legacy: bool = True) -> dict[str, dict[str, Any]]:
    """Parse an llms.txt Markdown index into {url: {title, section, description, ...}}."""
    docs: dict[str, dict[str, Any]] = {}
    h2 = "General"
    h3 = ""

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            h2 = line[3:].strip()
            h3 = ""
            continue
        if line.startswith("### "):
            h3 = line[4:].strip()
            continue

        m = LINK_LINE_RE.match(line)
        if not m:
            continue
        title, url, desc = m.group(1).strip(), m.group(2).strip(), (m.group(3) or "").strip()

        # Skip legacy generateContent duplicates if requested (keep canonical Interactions URL)
        if deduplicate_legacy and "generate-content=true" in url:
            continue

        section = f"{h2} / {h3}" if h3 else h2
        impact = classify_impact(title, f"{section} {desc}", url)
        docs[url] = {
            "title": title,
            "url": url,
            "section": section,
            "description": desc,
            "priority": impact["priority"],
            "categories": impact["categories"],
            "targets": impact["targets"],
        }
    return docs


def parse_changelog_md(content: str, max_per_product: int = 8) -> dict[str, list[dict[str, Any]]]:
    """Parse antigravity.google/docs/changelog.md into product -> list of releases."""
    products: dict[str, list[dict[str, Any]]] = {}
    current_product: str | None = None
    current_release: dict[str, Any] | None = None
    current_bucket: str | None = None  # "improvements" | "fixes" | None

    def flush_release() -> None:
        nonlocal current_release
        if current_product and current_release:
            bucket = products.setdefault(current_product, [])
            if len(bucket) < max_per_product:
                text_blob = " ".join(
                    [current_release["headline"], current_release["summary"]]
                    + current_release["highlights"]
                )
                impact = classify_impact(
                    f"{current_product} {current_release['version']} {current_release['headline']}",
                    text_blob,
                    CHANGELOG_SOURCE["url"],
                )
                current_release["priority"] = impact["priority"]
                current_release["categories"] = impact["categories"]
                current_release["targets"] = impact["targets"]
                current_release["sha256"] = hashlib.sha256(
                    text_blob.encode("utf-8")
                ).hexdigest()[:12]
                bucket.append(current_release)
        current_release = None

    version_heading_re = re.compile(r"^###\s+\[([^\]]+)\]\(([^)]+)\)|^###\s+(v?\d+\.\d+[\w.-]*)")
    date_re = re.compile(
        r"^(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},\s+\d{4}$"
    )

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            flush_release()
            current_product = line[3:].strip()
            current_bucket = None
            continue

        if not current_product:
            continue

        if line == "---":
            flush_release()
            current_bucket = None
            continue

        if line.startswith("### "):
            vm = version_heading_re.match(line)
            if vm:
                flush_release()
                ver = (vm.group(1) or vm.group(3) or "").strip()
                rel_link = (vm.group(2) or "").split(" ")[0].strip() if vm.group(2) else ""
                if rel_link.startswith("/"):
                    rel_link = f"https://antigravity.google{rel_link}"
                current_release = {
                    "version": ver,
                    "url": rel_link or CHANGELOG_SOURCE["url"],
                    "date": "",
                    "headline": "",
                    "summary": "",
                    "improvements_count": 0,
                    "fixes_count": 0,
                    "highlights": [],
                }
                current_bucket = None
            elif current_release and not current_release["headline"]:
                current_release["headline"] = line[4:].strip()
            continue

        if not current_release or not line or line == "Latest":
            continue

        if not current_release["date"] and date_re.match(line):
            current_release["date"] = line
            continue

        if line.lower().startswith("**improvements"):
            current_bucket = "improvements"
            continue
        if line.lower().startswith("**fixes") or line.lower().startswith("**bug fixes"):
            current_bucket = "fixes"
            continue
        if line.startswith("**") and line.endswith("**"):
            current_bucket = None
            continue

        if line.startswith("* ") or line.startswith("- ") or line.startswith("*   "):
            item_text = re.sub(r"^[\*\-]\s+", "", line).strip()
            if current_bucket == "improvements":
                current_release["improvements_count"] += 1
            elif current_bucket == "fixes":
                current_release["fixes_count"] += 1
            # Keep high-signal bullets that impact agy-scope or first 4 bullets
            item_impact = classify_impact(item_text)
            if item_impact["priority"] in ("CRITICAL", "HIGH") or len(current_release["highlights"]) < 3:
                if len(current_release["highlights"]) < 10:
                    current_release["highlights"].append(item_text)
            continue

        if not current_release["summary"] and current_bucket is None:
            current_release["summary"] = line

    flush_release()
    return products


_GEMINI_CL_HEADING_RE = re.compile(
    r'^##\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})(?:\s+\{%\s*id="([^"]+)"\s*%\})?'
)
_GEMINI_CL_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")


def parse_gemini_changelog_md(content: str, max_entries: int = 12) -> dict[str, list[dict[str, Any]]]:
    """Parse aistudio.google.com/docs/changelog.md into {'Gemini API': [...]} releases."""
    releases: list[dict[str, Any]] = []
    current_date: str | None = None
    current_anchor: str = ""
    current_bullets: list[str] = []
    active_bullet: list[str] = []

    def flush_bullet() -> None:
        nonlocal active_bullet
        if active_bullet:
            text = " ".join(part.strip() for part in active_bullet if part.strip())
            if text:
                current_bullets.append(text)
            active_bullet = []

    def flush_date() -> None:
        nonlocal current_date, current_anchor, current_bullets
        flush_bullet()
        if not current_date or not current_bullets or len(releases) >= max_entries:
            current_date = None
            current_anchor = ""
            current_bullets = []
            return
        try:
            iso_ver = dt.datetime.strptime(current_date, "%B %d, %Y").date().isoformat()
        except ValueError:
            iso_ver = current_date
        url = (
            f"{GEMINI_CHANGELOG_SOURCE['web_url']}#{current_anchor}"
            if current_anchor
            else GEMINI_CHANGELOG_SOURCE["web_url"]
        )
        topics: list[str] = []
        for b in current_bullets:
            m = _GEMINI_CL_BOLD_RE.search(b)
            if m:
                topics.append(m.group(1).strip().rstrip(":"))
        headline = "; ".join(topics)[:140] if topics else (current_bullets[0][:140] if current_bullets else current_date)
        summary = current_bullets[0][:240] if current_bullets else ""
        text_blob = " ".join(current_bullets)
        impact = classify_impact(f"Gemini API {current_date} {headline}", text_blob, url)
        releases.append(
            {
                "version": iso_ver,
                "url": url,
                "date": current_date,
                "headline": headline,
                "summary": summary,
                "improvements_count": len(current_bullets),
                "fixes_count": 0,
                "highlights": current_bullets[:10],
                "priority": impact["priority"],
                "categories": impact["categories"],
                "targets": impact["targets"],
                "sha256": hashlib.sha256(text_blob.encode("utf-8")).hexdigest()[:12],
            }
        )
        current_date = None
        current_anchor = ""
        current_bullets = []

    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        hm = _GEMINI_CL_HEADING_RE.match(stripped)
        if hm:
            flush_date()
            if len(releases) >= max_entries:
                break
            current_date = hm.group(1).strip()
            current_anchor = (hm.group(2) or "").strip()
            continue

        if not current_date:
            continue

        # Top-level bullet (not indented sub-bullet)
        if stripped.startswith("#"):
            flush_bullet()
            continue
        if raw_line.startswith("* ") or raw_line.startswith("- "):
            flush_bullet()
            active_bullet = [re.sub(r"^[\*\-]\s+", "", stripped)]
        elif active_bullet and stripped:
            # Continuation line or sub-bullet belonging to current top-level bullet
            active_bullet.append(stripped)

    flush_date()
    return {"Gemini API": releases} if releases else {}


def _coerce_highlight_lines(raw: Any) -> list[str]:
    """Extract clean single-line highlight strings from a list or scalar field."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            text = item.get("title") or item.get("summary") or item.get("description") or item.get("text") or ""
            if isinstance(text, str) and text.strip():
                out.append(text.strip())
    return out


def parse_releases_json(content: str, max_entries: int = 20) -> list[dict[str, Any]]:
    """Parse antigravity.google/api/releases.json into normalized release dicts."""
    payload = json.loads(content)
    raw_entries: list[tuple[str, dict[str, Any]]] = []

    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict):
                raw_entries.append(("Antigravity App", item))
    elif isinstance(payload, dict):
        list_key_found = False
        for key in ("releases", "items", "data", "versions"):
            if isinstance(payload.get(key), list):
                list_key_found = True
                for item in payload[key]:
                    if isinstance(item, dict):
                        raw_entries.append(("Antigravity App", item))
                break
        if not list_key_found:
            for prod_key, items in payload.items():
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            raw_entries.append((str(prod_key), item))
    else:
        raise ValueError("releases.json payload must be a JSON array or object")

    releases: list[dict[str, Any]] = []
    for default_product, item in raw_entries:
        if len(releases) >= max_entries:
            break
        version = str(
            item.get("version") or item.get("tag") or item.get("name") or item.get("id") or ""
        ).strip()
        if not version:
            continue
        product = str(
            item.get("product") or item.get("channel") or item.get("surface") or default_product
        ).strip() or "Antigravity App"
        date = str(
            item.get("date")
            or item.get("publishedAt")
            or item.get("published_at")
            or item.get("releaseDate")
            or item.get("release_date")
            or ""
        ).strip()
        headline = str(item.get("headline") or item.get("title") or "").strip()
        summary = str(item.get("summary") or item.get("description") or item.get("notes") or "").strip()
        raw_url = str(
            item.get("url") or item.get("releaseUrl") or item.get("release_url") or item.get("link") or ""
        ).strip()
        if raw_url.startswith("/"):
            raw_url = f"https://antigravity.google{raw_url}"
        url = raw_url or RELEASES_JSON_SOURCE["url"]

        improvements_raw = item.get("improvements")
        fixes_raw = item.get("fixes")
        improvements_count = (
            improvements_raw
            if isinstance(improvements_raw, int)
            else len(improvements_raw)
            if isinstance(improvements_raw, list)
            else int(item.get("improvements_count") or 0)
        )
        fixes_count = (
            fixes_raw
            if isinstance(fixes_raw, int)
            else len(fixes_raw)
            if isinstance(fixes_raw, list)
            else int(item.get("fixes_count") or 0)
        )

        highlights = _coerce_highlight_lines(item.get("highlights") or item.get("changes"))
        if not highlights:
            highlights = (
                _coerce_highlight_lines(improvements_raw) + _coerce_highlight_lines(fixes_raw)
            )
        highlights = highlights[:10]

        text_blob = " ".join([headline, summary] + highlights)
        impact = classify_impact(f"{product} {version} {headline}", text_blob, url)
        releases.append({
            "version": version,
            "product": product,
            "date": date,
            "url": url,
            "headline": headline,
            "summary": summary,
            "improvements_count": improvements_count,
            "fixes_count": fixes_count,
            "highlights": highlights,
            "priority": impact["priority"],
            "categories": impact["categories"],
            "targets": impact["targets"],
            "sha256": hashlib.sha256(text_blob.encode("utf-8")).hexdigest()[:12],
        })
    return releases


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)  # "&amp;" / "&#8217;" etc. -> text (md_text re-escapes on render)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)  # tags that were entity-escaped in the feed
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:260]


def _atom_entry_link(elem: Any) -> str:
    """Pick an Atom entry's article URL: rel="alternate" (or no rel) beats self/edit/replies links."""
    links = elem.findall("{http://www.w3.org/2005/Atom}link")
    best = ""
    for link_el in links:
        href = (link_el.attrib.get("href") or "").strip()
        if not href:
            continue
        rel = (link_el.attrib.get("rel") or "alternate").strip().lower()
        if rel == "alternate":
            return href
        if not best:
            best = href
    return best


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def term_safe(value: Any) -> str:
    """Strip control characters (ANSI escapes etc.) from untrusted text before printing to a terminal."""
    return _CONTROL_CHARS_RE.sub("", str(value))


def _normalize_date(raw: str) -> str:
    if not raw:
        return ""
    raw = raw.strip()
    # Try ISO 8601 first
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw)
    if m:
        return m.group(1)
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
        return parsed.date().isoformat()
    except Exception:
        return raw[:25]


def parse_rss_or_atom(
    xml_text: str,
    filter_keywords: list[str] | None = None,
    max_items: int = 20,
) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom feed into normalized list of posts."""
    posts: list[dict[str, Any]] = []
    cleaned_xml = xml_text.lstrip("\ufeff \t\r\n")
    root = ET.fromstring(cleaned_xml)

    # Handle both RSS (<channel><item>) and Atom (<entry>)
    items = root.findall(".//item")
    is_atom = False
    if not items:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        items = root.findall("atom:entry", ns) or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        is_atom = True

    for elem in items:
        if is_atom:
            title = (elem.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
            url = _atom_entry_link(elem)
            pub = (
                elem.findtext("{http://www.w3.org/2005/Atom}published")
                or elem.findtext("{http://www.w3.org/2005/Atom}updated")
                or ""
            )
            summary = _strip_html(
                elem.findtext("{http://www.w3.org/2005/Atom}summary")
                or elem.findtext("{http://www.w3.org/2005/Atom}content")
                or ""
            )
        else:
            title = (elem.findtext("title") or "").strip()
            url = (elem.findtext("link") or "").strip()
            pub = elem.findtext("pubDate") or elem.findtext("{http://purl.org/dc/elements/1.1/}date") or ""
            summary = _strip_html(elem.findtext("description") or "")

        if not title or not url:
            continue

        if filter_keywords:
            hay = f"{title} {summary} {url}".lower()
            if not any(kw in hay for kw in filter_keywords):
                continue

        impact = classify_impact(title, summary, url)
        posts.append(
            {
                "title": title,
                "url": url,
                "published": _normalize_date(pub),
                "summary": summary,
                "priority": impact["priority"],
                "categories": impact["categories"],
                "targets": impact["targets"],
            }
        )
        if len(posts) >= max_items:
            break

    return posts


def fetch_github_repo_state(repo_meta: dict[str, str]) -> dict[str, Any]:
    """Fetch latest release (if any) and latest default-branch commit for a GitHub repo."""
    repo = repo_meta["repo"]
    out: dict[str, Any] = {
        "repo": repo,
        "category": repo_meta["category"],
        "why": repo_meta["why"],
        "url": f"https://github.com/{repo}",
        "latest_tag": "",
        "latest_release_name": "",
        "release_date": "",
        "release_url": "",
        "latest_commit_sha": "",
        "latest_commit_date": "",
        "latest_commit_msg": "",
    }
    fetch_errors: dict[str, str] = {}

    # Releases
    try:
        rel_raw = fetch_url(f"https://api.github.com/repos/{repo}/releases?per_page=1")
        rels = json.loads(rel_raw)
        if isinstance(rels, list) and rels:
            r = rels[0]
            out["latest_tag"] = r.get("tag_name") or ""
            out["latest_release_name"] = r.get("name") or out["latest_tag"]
            out["release_date"] = _normalize_date(r.get("published_at") or "")
            out["release_url"] = r.get("html_url") or out["url"]
    except Exception as exc:  # recorded so merge_preserving_on_error keeps the prior values
        fetch_errors["releases"] = f"{type(exc).__name__}: {exc}"

    # Latest commit
    try:
        com_raw = fetch_url(f"https://api.github.com/repos/{repo}/commits?per_page=1")
        coms = json.loads(com_raw)
        if isinstance(coms, list) and coms:
            c = coms[0]
            out["latest_commit_sha"] = (c.get("sha") or "")[:10]
            commit_obj = c.get("commit") or {}
            author_obj = commit_obj.get("committer") or commit_obj.get("author") or {}
            out["latest_commit_date"] = _normalize_date(author_obj.get("date") or "")
            msg = (commit_obj.get("message") or "").splitlines()[0].strip()
            out["latest_commit_msg"] = msg[:140]
    except Exception as exc:
        fetch_errors["commits"] = f"{type(exc).__name__}: {exc}"

    if fetch_errors:
        out["fetch_errors"] = fetch_errors
    return out


# ---------------------------------------------------------------------------
# Snapshot collector & diff engine
# ---------------------------------------------------------------------------


def _require_nonempty(parsed: Any, what: str) -> Any:
    if not parsed:
        raise ValueError(f"no {what} parsed (unexpected response format)")
    return parsed


def collect_live_state() -> dict[str, Any]:
    """Fetch all upstream sources concurrently and build a normalized state dict."""
    state: dict[str, Any] = {
        "schema_version": 1,
        "last_synced_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "docs": {},
        "changelog": {},
        "app_releases": [],
        "rss_posts": {},
        "github_repos": {},
        "errors": [],
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures: dict[concurrent.futures.Future[Any], tuple[str, str, Any]] = {}

        for src in LLMS_SOURCES:
            futures[pool.submit(fetch_url, src["url"])] = ("llms", src["id"], src)

        futures[pool.submit(fetch_url, CHANGELOG_SOURCE["url"])] = (
            "changelog",
            CHANGELOG_SOURCE["id"],
            CHANGELOG_SOURCE,
        )
        futures[pool.submit(fetch_url, GEMINI_CHANGELOG_SOURCE["url"])] = (
            "gemini_changelog",
            GEMINI_CHANGELOG_SOURCE["id"],
            GEMINI_CHANGELOG_SOURCE,
        )
        futures[pool.submit(fetch_url, RELEASES_JSON_SOURCE["url"])] = (
            "releases_json",
            RELEASES_JSON_SOURCE["id"],
            RELEASES_JSON_SOURCE,
        )

        for feed in RSS_SOURCES:
            futures[pool.submit(fetch_url, feed["url"])] = ("rss", feed["id"], feed)

        for repo_meta in GITHUB_REPOS:
            futures[pool.submit(fetch_github_repo_state, repo_meta)] = (
                "github",
                repo_meta["repo"],
                repo_meta,
            )

        for fut in concurrent.futures.as_completed(futures):
            kind, key, meta = futures[fut]
            try:
                res = fut.result()
                # An empty parse of a source that always has content means the upstream format changed
                # or a soft-error page was served; treat it as a fetch error so the previous snapshot is
                # preserved instead of reporting every doc/release as removed.
                if kind == "llms":
                    state["docs"][key] = _require_nonempty(parse_llms_txt(res), "doc links")
                elif kind == "changelog":
                    state["changelog"].update(_require_nonempty(parse_changelog_md(res), "changelog releases"))
                elif kind == "gemini_changelog":
                    state["changelog"].update(_require_nonempty(parse_gemini_changelog_md(res), "changelog entries"))
                elif kind == "releases_json":
                    state["app_releases"] = _require_nonempty(parse_releases_json(res), "releases")
                elif kind == "rss":
                    state["rss_posts"][key] = parse_rss_or_atom(
                        res,
                        filter_keywords=meta["filter_keywords"],
                        max_items=meta["max_items"],
                    )
                elif kind == "github":
                    for part, msg in (res.pop("fetch_errors", None) or {}).items():
                        state["errors"].append({"kind": "github", "source": key, "part": part, "error": msg})
                    state["github_repos"][key] = res
            except Exception as exc:
                state["errors"].append({"kind": kind, "source": key, "error": str(exc)})

    return state


_GITHUB_PART_FIELDS = {
    "releases": ("latest_tag", "latest_release_name", "release_date", "release_url"),
    "commits": ("latest_commit_sha", "latest_commit_date", "latest_commit_msg"),
}


def merge_preserving_on_error(prev: dict[str, Any], curr: dict[str, Any]) -> dict[str, Any]:
    """If a source failed to fetch transiently, preserve its previous state."""
    if not prev:
        return curr
    merged = json.loads(json.dumps(curr))
    for err in curr.get("errors", []):
        kind, src = err["kind"], err["source"]
        part = err.get("part")
        if kind == "github" and part in _GITHUB_PART_FIELDS:
            old = prev.get("github_repos", {}).get(src)
            new = merged["github_repos"].get(src)
            if old and new is not None:
                for field in _GITHUB_PART_FIELDS[part]:
                    new[field] = old.get(field, "")
            continue
        if kind == "llms" and src not in merged["docs"] and src in prev.get("docs", {}):
            merged["docs"][src] = prev["docs"][src]
        elif kind == "changelog":
            for prod, rels in prev.get("changelog", {}).items():
                if prod != "Gemini API" and prod not in merged["changelog"]:
                    merged["changelog"][prod] = rels
        elif kind == "gemini_changelog":
            if "Gemini API" not in merged["changelog"] and "Gemini API" in prev.get("changelog", {}):
                merged["changelog"]["Gemini API"] = prev["changelog"]["Gemini API"]
        elif kind == "releases_json":
            if not merged.get("app_releases") and prev.get("app_releases"):
                merged["app_releases"] = prev["app_releases"]
        elif kind == "rss" and src not in merged["rss_posts"] and src in prev.get("rss_posts", {}):
            merged["rss_posts"][src] = prev["rss_posts"][src]
        elif kind == "github" and src not in merged["github_repos"] and src in prev.get("github_repos", {}):
            merged["github_repos"][src] = prev["github_repos"][src]
    return merged


def compute_diff(prev: dict[str, Any] | None, curr: dict[str, Any]) -> dict[str, Any]:
    """Compute structured diff between previous snapshot and current snapshot."""
    is_initial = not prev or not prev.get("docs")
    diff: dict[str, Any] = {
        "is_initial": is_initial,
        "synced_utc": curr["last_synced_utc"],
        "has_changes": False,
        "docs_added": [],
        "docs_removed": [],
        "changelog_new": [],
        "app_releases_new": [],
        "rss_new": [],
        "github_updates": [],
        "action_items": [],
    }

    prev_docs = (prev or {}).get("docs", {})
    for src_id, curr_map in curr.get("docs", {}).items():
        prev_map = prev_docs.get(src_id, {})
        for url, item in curr_map.items():
            if url not in prev_map:
                entry = {"source": src_id, **item}
                diff["docs_added"].append(entry)
        for url, item in prev_map.items():
            if url not in curr_map:
                entry = {"source": src_id, **item}
                diff["docs_removed"].append(entry)

    prev_cl = (prev or {}).get("changelog", {})
    for product, releases in curr.get("changelog", {}).items():
        prev_versions = {r["version"] for r in prev_cl.get(product, [])}
        for rel in releases:
            if rel["version"] not in prev_versions:
                diff["changelog_new"].append({"product": product, **rel})

    prev_app_rels = {
        (r.get("product", "Antigravity App"), r.get("version", ""))
        for r in (prev or {}).get("app_releases", [])
    }
    for rel in curr.get("app_releases", []):
        key = (rel.get("product", "Antigravity App"), rel.get("version", ""))
        if key not in prev_app_rels:
            diff["app_releases_new"].append(rel)

    prev_rss = (prev or {}).get("rss_posts", {})
    for feed_id, posts in curr.get("rss_posts", {}).items():
        prev_urls = {p["url"] for p in prev_rss.get(feed_id, [])}
        for post in posts:
            if post["url"] not in prev_urls:
                diff["rss_new"].append({"feed": feed_id, **post})

    prev_gh = (prev or {}).get("github_repos", {})
    for repo, info in curr.get("github_repos", {}).items():
        old = prev_gh.get(repo, {})
        tag_changed = bool(info.get("latest_tag") and info.get("latest_tag") != old.get("latest_tag"))
        commit_changed = bool(
            info.get("latest_commit_sha")
            and info.get("latest_commit_sha") != old.get("latest_commit_sha")
        )
        if tag_changed or commit_changed:
            diff["github_updates"].append(
                {
                    "repo": repo,
                    "category": info["category"],
                    "why": info["why"],
                    "prev_tag": old.get("latest_tag", ""),
                    "new_tag": info.get("latest_tag", ""),
                    "release_date": info.get("release_date", ""),
                    "release_url": info.get("release_url", "") or info.get("url", ""),
                    "prev_commit": old.get("latest_commit_sha", ""),
                    "new_commit": info.get("latest_commit_sha", ""),
                    "commit_date": info.get("latest_commit_date", ""),
                    "commit_msg": info.get("latest_commit_msg", ""),
                }
            )

    # Build prioritized action items for agy-scope (deduplicated by URL)
    action_items: list[dict[str, Any]] = []
    seen_action_urls: set[str] = set()

    def add_action(item: dict[str, Any]) -> None:
        key = (item["kind"], item["url"])
        url_key = item["url"]
        if item["kind"] == "blog" and url_key in seen_action_urls:
            return
        seen_action_urls.add(url_key)
        action_items.append(item)

    for rel in diff["changelog_new"]:
        if rel["priority"] in ("CRITICAL", "HIGH"):
            add_action(
                {
                    "priority": rel["priority"],
                    "kind": "changelog",
                    "title": f"{rel['product']} {rel['version']}: {rel['headline'] or rel['date']}",
                    "url": rel["url"],
                    "targets": rel["targets"],
                    "categories": rel["categories"],
                }
            )
    for rel in diff["app_releases_new"]:
        if rel["priority"] in ("CRITICAL", "HIGH"):
            add_action(
                {
                    "priority": rel["priority"],
                    "kind": "releases_json",
                    "title": f"{rel['product']} {rel['version']}: {rel['headline'] or rel['date']}",
                    "url": rel["url"],
                    "targets": rel["targets"],
                    "categories": rel["categories"],
                }
            )
    for post in diff["rss_new"]:
        if post["priority"] in ("CRITICAL", "HIGH"):
            add_action(
                {
                    "priority": post["priority"],
                    "kind": "blog",
                    "title": f"[{post['feed']}] {post['title']}",
                    "url": post["url"],
                    "targets": post["targets"],
                    "categories": post["categories"],
                }
            )
    if not is_initial:
        for doc in diff["docs_added"]:
            if doc["priority"] in ("CRITICAL", "HIGH"):
                add_action(
                    {
                        "priority": doc["priority"],
                        "kind": "doc",
                        "title": f"New doc ({doc['source']}): {doc['title']}",
                        "url": doc["url"],
                        "targets": doc["targets"],
                        "categories": doc["categories"],
                    }
                )
    for gh in diff["github_updates"]:
        if gh["new_tag"] != gh["prev_tag"] and gh["new_tag"]:
            add_action(
                {
                    "priority": "HIGH",
                    "kind": "github",
                    "title": f"{gh['repo']} released {gh['new_tag']} ({gh['release_date']})",
                    "url": gh["release_url"],
                    "targets": ["scripts/pricing_and_cost.py", "scripts/transcript_metrics.py"],
                    "categories": [gh["category"]],
                }
            )

    action_items.sort(key=lambda x: (PRIORITY_ORDER.get(x["priority"], 9), x["kind"], x["title"]))
    diff["action_items"] = action_items

    diff["has_changes"] = bool(
        diff["docs_added"]
        or diff["docs_removed"]
        or diff["changelog_new"]
        or diff["app_releases_new"]
        or diff["rss_new"]
        or diff["github_updates"]
    )
    return diff


# ---------------------------------------------------------------------------
# Markdown renderers
# ---------------------------------------------------------------------------


def render_catalog_md(state: dict[str, Any]) -> str:
    """Render docs/upstream-tracker/CATALOG.md with every tracked doc, repo, feed, and engineer."""
    lines: list[str] = [
        "# Google Antigravity & Gemini Upstream Tracker Catalog",
        "",
        f"_Last synced: `{state['last_synced_utc']}` via `python3 scripts/sync_upstream_docs.py`_",
        "",
        "This catalog indexes every official Google Antigravity doc, Gemini API / AI Studio doc, changelog, GitHub repository, engineering blog RSS feed, and engineer channel used to keep `agy-scope` up to date.",
        "",
    ]

    # Summary stats
    total_agy_docs = len(state.get("docs", {}).get("antigravity_llms", {}))
    total_gem_docs = len(state.get("docs", {}).get("gemini_api_llms", {}))
    total_posts = sum(len(v) for v in state.get("rss_posts", {}).values())
    total_releases = sum(len(v) for v in state.get("changelog", {}).values())

    lines += [
        "## Overview",
        "",
        f"- **Antigravity docs indexed**: {total_agy_docs} (`https://antigravity.google/llms.txt`)",
        f"- **Gemini API / AI Studio docs indexed**: {total_gem_docs} (`https://ai.google.dev/gemini-api/docs/llms.txt`)",
        f"- **Antigravity changelog releases tracked**: {total_releases} across {len(state.get('changelog', {}))} product surfaces",
        f"- **Antigravity App releases API (`releases.json`)**: {len(state.get('app_releases', []))} releases tracked",
        f"- **GitHub repositories tracked**: {len(state.get('github_repos', {}))}",
        f"- **Engineering blog RSS feeds tracked**: {len(RSS_SOURCES)} ({total_posts} relevant posts indexed)",
        "",
        "## 1. Official GitHub Repositories",
        "",
        "| Repository | Surface | Latest Release | Latest Commit | Why Track for `agy-scope` |",
        "| --- | --- | --- | --- | --- |",
    ]

    for repo_meta in GITHUB_REPOS:
        info = state.get("github_repos", {}).get(repo_meta["repo"], {})
        tag = info.get("latest_tag") or ""
        rel_date = md_text(info.get("release_date"))
        rel_url = info.get("release_url") or info.get("url") or ""
        rel_cell = f"{md_link(tag, rel_url, 60)} ({rel_date})" if tag else "—"
        sha = _sha(info.get("latest_commit_sha"))
        cdate = md_text(info.get("latest_commit_date"))
        cmsg = md_text(info.get("latest_commit_msg"), 60)
        commit_cell = f"`{sha}` ({cdate}) {cmsg}" if sha else "—"
        lines.append(
            f"| [{repo_meta['repo']}](https://github.com/{repo_meta['repo']}) | {repo_meta['category']} | {rel_cell} | {commit_cell} | {repo_meta['why']} |"
        )

    lines += [
        "",
        "## 2. Engineering Blogs & Engineer Watchlist",
        "",
        "### Automated RSS Feeds",
        "",
        "| Feed | URL | Indexed Relevant Posts |",
        "| --- | --- | --- |",
    ]
    for feed in RSS_SOURCES:
        cnt = len(state.get("rss_posts", {}).get(feed["id"], []))
        lines.append(f"| {feed['name']} | {feed['url']} | {cnt} |")

    lines += [
        "",
        "### Key Engineers & Official Channels (Manual / Social Watch)",
        "",
        "| Person / Channel | Role | Where They Post | Focus Areas |",
        "| --- | --- | --- | --- |",
    ]
    for w in ENGINEER_WATCHLIST:
        lines.append(f"| {w['who']} | {w['role']} | {w['channels']} | {w['focus']} |")

    # Latest Antigravity Changelog snapshot
    lines += [
        "",
        "## 3. Latest Antigravity Changelog Releases",
        "",
        "| Product | Version | Date | Priority | Headline | `agy-scope` Targets |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for product, releases in state.get("changelog", {}).items():
        for rel in releases[:3]:
            headline = md_text(rel.get("headline") or rel.get("summary") or "", 90)
            targets = ", ".join(f"`{t}`" for t in rel.get("targets", [])[:3]) or "—"
            lines.append(
                f"| {md_text(product)} | {md_link(rel['version'], rel['url'])} | {md_text(rel.get('date')) or '—'} | `{rel['priority']}` | {headline} | {targets} |"
            )

    # Latest Engineering Blog Posts
    lines += [
        "",
        "## 4. Recent Relevant Engineering & Product Blog Posts",
        "",
        "| Date | Feed | Priority | Title | `agy-scope` Targets |",
        "| --- | --- | --- | --- | --- |",
    ]
    all_posts: list[dict[str, Any]] = []
    seen_post_urls: set[str] = set()
    for feed in RSS_SOURCES:
        for p in state.get("rss_posts", {}).get(feed["id"], []):
            if p["url"] in seen_post_urls:
                continue
            seen_post_urls.add(p["url"])
            all_posts.append({"feed_name": feed["name"], **p})
    all_posts.sort(key=lambda x: (x.get("published", ""), -PRIORITY_ORDER.get(x["priority"], 9)), reverse=True)
    for p in all_posts[:35]:
        targets = ", ".join(f"`{t}`" for t in p.get("targets", [])[:2]) or "—"
        lines.append(
            f"| {md_text(p.get('published')) or '—'} | {p['feed_name']} | `{p['priority']}` | {md_link(p['title'], p['url'])} | {targets} |"
        )

    # Full Docs Catalogs
    for idx, src in enumerate(LLMS_SOURCES, start=5):
        doc_map = state.get("docs", {}).get(src["id"], {})
        lines += [
            "",
            f"## {idx}. {src['name']} ({len(doc_map)} pages)",
            "",
            f"Source: {src['url']}",
            "",
        ]
        # Group by section preserving insertion order
        by_section: dict[str, list[dict[str, Any]]] = {}
        for item in doc_map.values():
            by_section.setdefault(item["section"], []).append(item)

        for section, items in by_section.items():
            lines.append(f"### {md_text(section)} ({len(items)})")
            lines.append("")
            lines.append("| Page | Priority | `agy-scope` Targets |")
            lines.append("| --- | --- | --- |")
            for it in items:
                targets = ", ".join(f"`{t}`" for t in it.get("targets", [])[:3]) or "—"
                lines.append(f"| {md_link(it['title'], it['url'])} | `{it['priority']}` | {targets} |")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_update_entry_md(diff: dict[str, Any]) -> str:
    """Render a single timestamped update section for docs/upstream-tracker/UPDATES.md."""
    date_tag = diff["synced_utc"][:10]
    header = (
        f"## {date_tag} — Initial Baseline Sync (`{diff['synced_utc']}`)"
        if diff["is_initial"]
        else f"## {date_tag} — Upstream Sync (`{diff['synced_utc']}`)"
    )
    lines: list[str] = [header, ""]

    lines.append(
        f"- Docs added: **{len(diff['docs_added'])}** | Docs removed: **{len(diff['docs_removed'])}** "
        f"| New changelog releases: **{len(diff['changelog_new'])}** "
        f"| New blog posts: **{len(diff['rss_new'])}** "
        f"| GitHub updates: **{len(diff['github_updates'])}**"
    )
    lines.append("")

    if diff["action_items"]:
        lines.append("### Prioritized `agy-scope` Optimization & Review Queue")
        lines.append("")
        for item in diff["action_items"][:25]:
            targets = ", ".join(f"`{t}`" for t in item.get("targets", [])) or "general"
            lines.append(
                f"- [ ] **`[{item['priority']}]`** {md_link(item['title'], item['url'])} — review {targets}"
            )
        lines.append("")

    if diff["changelog_new"]:
        lines.append("### New Antigravity Changelog Releases")
        lines.append("")
        for rel in diff["changelog_new"][:12]:
            lines.append(
                f"- **{md_text(rel['product'])} {md_link(rel['version'], rel['url'])}** ({md_text(rel.get('date')) or 'n/a'}) — "
                f"{md_text(rel.get('headline') or rel.get('summary') or '', 120)}"
            )
            for hl in rel.get("highlights", [])[:4]:
                lines.append(f"  - {md_text(hl, 300)}")
        lines.append("")

    app_releases_new = diff.get("app_releases_new", [])
    if app_releases_new:
        lines.append("### New Antigravity Releases API Entries (`releases.json`)")
        lines.append("")
        for rel in app_releases_new[:12]:
            lines.append(
                f"- **{md_text(rel.get('product', 'Antigravity App'))} {md_link(rel['version'], rel['url'])}** "
                f"({md_text(rel.get('date')) or 'n/a'}) — {md_text(rel.get('headline') or rel.get('summary') or '', 120)}"
            )
        lines.append("")

    if diff["github_updates"]:
        lines.append("### GitHub Repo Updates")
        lines.append("")
        for gh in diff["github_updates"]:
            tag_info = (
                f"release {md_text(gh['new_tag'], 60)} ({md_text(gh['release_date'])})" if gh["new_tag"] else "no release tag"
            )
            lines.append(
                f"- **{md_link(gh['repo'], gh['release_url'])}**: {tag_info} | commit `{_sha(gh['new_commit'])}` "
                f"({md_text(gh['commit_date'])}): {md_text(gh['commit_msg'], 140)}"
            )
        lines.append("")

    if not diff["is_initial"] and (diff["docs_added"] or diff["docs_removed"]):
        lines.append("### Documentation Index Changes")
        lines.append("")
        for d in diff["docs_added"][:30]:
            lines.append(
                f"- **ADDED** `{d['priority']}` {md_link(d['title'], d['url'])} ({d['source']} / {md_text(d['section'])})"
            )
        for d in diff["docs_removed"][:30]:
            lines.append(f"- **REMOVED** {md_link(d['title'], d['url'])} ({d['source']} / {md_text(d['section'])})")
        lines.append("")

    if diff["rss_new"]:
        lines.append("### New Engineering & Product Blog Posts")
        lines.append("")
        for p in diff["rss_new"][:15]:
            lines.append(
                f"- `{p['priority']}` ({md_text(p.get('published')) or 'n/a'}) **{md_link(p['title'], p['url'])}** _({p['feed']})_"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def update_updates_md(updates_path: Path, diff: dict[str, Any]) -> None:
    """Prepend new diff section to docs/upstream-tracker/UPDATES.md."""
    preamble = (
        "# Upstream Updates & `agy-scope` Optimization Queue\n\n"
        "Run `python3 scripts/sync_upstream_docs.py` anytime to check for new Google Antigravity docs, "
        "changelogs, Gemini API model/pricing changes, GitHub releases, and engineering blog posts.\n\n"
        "---\n\n"
    )
    entry = render_update_entry_md(diff)
    if updates_path.exists():
        existing = updates_path.read_text(encoding="utf-8")
        marker = "---\n\n"
        if marker in existing:
            _, rest = existing.split(marker, 1)
            new_content = preamble + entry + "\n---\n\n" + rest.lstrip()
        else:
            new_content = preamble + entry + "\n---\n\n" + existing
    else:
        new_content = preamble + entry
    updates_path.write_text(new_content, encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync and diff Google Antigravity & Gemini API upstream docs, changelogs, repos, and blogs."
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=DEFAULT_STATE_DIR,
        help="Directory for state.json, CATALOG.md, and UPDATES.md (default: docs/upstream-tracker)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Check for upstream changes without writing files. Exit 2 if changes were found, "
            "3 if no changes were found but some sources failed to fetch (result unreliable), 0 otherwise"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and print diff summary without writing files",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured diff summary as JSON",
    )
    parser.add_argument(
        "--critical-only",
        action="store_true",
        help="Only show CRITICAL/HIGH action items in text output",
    )
    args = parser.parse_args(argv)

    state_dir: Path = args.state_dir
    state_path = state_dir / "state.json"
    catalog_path = state_dir / "CATALOG.md"
    updates_path = state_dir / "UPDATES.md"

    prev_state: dict[str, Any] | None = None
    if state_path.exists():
        try:
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev_state = loaded
        except (OSError, json.JSONDecodeError):
            prev_state = None

    live_state = collect_live_state()
    merged_state = merge_preserving_on_error(prev_state or {}, live_state)
    diff = compute_diff(prev_state, merged_state)

    if not args.check and not args.dry_run:
        state_dir.mkdir(parents=True, exist_ok=True)
        for target_p, content in (
            (state_path, json.dumps(merged_state, indent=2, sort_keys=False) + "\n"),
            (catalog_path, render_catalog_md(merged_state)),
        ):
            tmp_p = target_p.with_suffix(target_p.suffix + f".tmp.{os.getpid()}")
            try:
                tmp_p.write_text(content, encoding="utf-8")
                os.replace(tmp_p, target_p)
            finally:
                try:
                    if tmp_p.exists():
                        tmp_p.unlink()
                except OSError:
                    pass
        if diff["has_changes"] or not updates_path.exists():
            update_updates_md(updates_path, diff)

    if args.json:
        print(json.dumps({"diff": diff, "errors": live_state["errors"]}, indent=2))
    else:
        status = "CHANGES DETECTED" if diff["has_changes"] else "UP TO DATE"
        print(f"Upstream Sync [{status}] @ {diff['synced_utc']}")
        print(
            f"  Docs: +{len(diff['docs_added'])} / -{len(diff['docs_removed'])} | "
            f"Changelog: +{len(diff['changelog_new'])} | "
            f"Blog: +{len(diff['rss_new'])} | "
            f"GitHub: {len(diff['github_updates'])} updated"
        )
        if live_state["errors"]:
            print(f"  Warnings ({len(live_state['errors'])} fetch errors):")
            for err in live_state["errors"]:
                print(term_safe(f"    - {err['kind']}:{err['source']} -> {err['error']}"))

        items = diff["action_items"]
        if args.critical_only:
            items = [i for i in items if i["priority"] in ("CRITICAL", "HIGH")]
        if items:
            print(f"  Prioritized agy-scope action items ({len(items)}):")
            for it in items[:15]:
                targets = ", ".join(it["targets"][:3])
                print(term_safe(f"    [{it['priority']}] {it['title']} -> {targets}"))

        if not args.check and not args.dry_run:
            print(f"  Wrote: {state_path}, {catalog_path}, {updates_path}")

    if args.check:
        if diff["has_changes"]:
            return EXIT_CHANGES
        if live_state["errors"]:
            return EXIT_FETCH_ERRORS
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
