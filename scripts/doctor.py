#!/usr/bin/env python3
"""Self-check diagnostic CLI for AGY Scope (`python3 scripts/doctor.py`)."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pricing_and_cost as pc  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import transcript_metrics as tm  # noqa: E402
import update_check  # noqa: E402


def _check_node_version() -> tuple[str, str]:
    node = shutil.which("node")
    if not node:
        return "warn", "node not found on PATH (only needed for optional titlebar_companion.mjs; requires Node >= 22)"
    try:
        out = subprocess.check_output([node, "-v"], text=True, timeout=3).strip()
        major = int(out.lstrip("v").split(".", 1)[0])
        if major >= 22:
            return "ok", f"Node {out} ({node})"
        return "warn", f"Node {out} found; optional titlebar_companion.mjs requires Node >= 22 (global WebSocket)"
    except Exception as exc:
        return "warn", f"Could not inspect node version: {exc}"


def _check_hooks_health(plugin_root: Path | None = None) -> tuple[str, str]:
    root = plugin_root or Path(__file__).resolve().parent.parent
    hooks_path = root / "hooks.json"
    if not hooks_path.is_file():
        return "fail", f"Missing {hooks_path}"
    try:
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError covers JSONDecodeError and UnicodeDecodeError
        return "fail", f"Invalid hooks.json: {exc}"
    valid_events = {"SessionStart", "PreInvocation", "PostInvocation", "PreToolUse", "PostToolUse", "Stop"}
    if not isinstance(data, dict) or not data:
        return "fail", "hooks.json must be a non-empty object"
    hook_count = 0
    for ns, events in data.items():
        if not isinstance(events, dict):
            return "fail", f"hooks.json[{ns!r}] must be an object"
        for ev, entries in events.items():
            if ev not in valid_events:
                return "warn", f"Unknown hook event {ev!r} in hooks.json"
            if not isinstance(entries, list) or not entries:
                return "fail", f"hooks.json[{ns!r}][{ev!r}] must be a non-empty list"
            for item in entries:
                if isinstance(item, dict) and "hooks" in item:
                    sub_hooks = item.get("hooks")
                    if not isinstance(sub_hooks, list):
                        return "fail", f"hooks.json[{ns!r}][{ev!r}].hooks must be a list"
                else:
                    sub_hooks = [item]
                for h in sub_hooks:
                    if not isinstance(h, dict) or not h.get("command"):
                        return "fail", f"Missing command in {ev} hook entry"
                    hook_count += 1
    runner = root / "scripts" / "hook_runner.py"
    if not runner.is_file():
        return "fail", f"Missing hook runner script: {runner}"
    return "ok", f"hooks.json valid ({hook_count} hook entries across {len(data)} namespace)"


def _tail_transcript_models(transcript_path: Path, max_bytes: int = 65_536) -> list[str]:
    """Read up to the last `max_bytes` of a transcript JSONL and return distinct model IDs."""
    models: list[str] = []
    seen: set[str] = set()
    try:
        with transcript_path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size > max_bytes:
                fh.seek(size - max_bytes)
                fh.readline()  # discard partial first line
            else:
                fh.seek(0)
            chunk = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return models
    for line in chunk.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            node = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(node, dict):
            continue
        candidates = [node.get("model")]
        meta = node.get("metadata")
        if isinstance(meta, dict):
            candidates.append(meta.get("model"))
        for cand in candidates:
            if isinstance(cand, str) and cand.strip() and cand.strip() not in seen:
                seen.add(cand.strip())
                models.append(cand.strip())
    return models


def _check_model_deprecations(
    homes: list[Path],
    recent: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Check env vars, custom pricing configs, and recent transcripts for deprecated Gemini models."""
    findings: dict[str, tuple[dict[str, Any], list[str]]] = {}

    def _record(model_id: str, source: str) -> None:
        info = pc.get_model_deprecation_info(model_id)
        if not info:
            return
        canon = str(info["model"])
        if canon not in findings:
            findings[canon] = (info, [source])
        elif source not in findings[canon][1]:
            findings[canon][1].append(source)

    for env_name in ("AGY_MODEL", "GEMINI_MODEL"):
        val = os.environ.get(env_name, "").strip()
        if val:
            _record(val, f"env:{env_name}")

    for root in homes:
        pricing_path = root / "agy_scope_pricing.json"
        if pricing_path.is_file():
            try:
                raw = json.loads(pricing_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in raw:
                        _record(str(key), pricing_path.name)
            except Exception:
                pass

    if recent is None and homes:
        try:
            recent = tm.list_recent_conversations(limit=5)
        except Exception:
            recent = []

    for conv in (recent or [])[:5]:
        tp_raw = conv.get("transcript_path")
        if not tp_raw:
            continue
        tp = Path(tp_raw)
        if not tp.is_file():
            continue
        conv_id = str(conv.get("conversation_id") or tp.parent.parent.parent.name)
        for model_id in _tail_transcript_models(tp):
            _record(model_id, f"transcript:{conv_id[:12]}")

    if findings:
        parts = [
            f"{m} (shutdown {info['shutdown_date']} -> {info['replacement']}; {', '.join(sources[:2])})"
            for m, (info, sources) in findings.items()
        ]
        return "warn", "Deprecated model(s) detected: " + "; ".join(parts)
    return "ok", "No deprecated models detected in env, pricing configs, or recent transcripts"


def _check_python_launcher() -> tuple[str, str]:
    """hooks.json / mcp_config.json / sidecar.json launch `python3`; Windows installs often only ship `python`/`py`."""
    names = ("python3", "python", "py") if os.name == "nt" else ("python3",)
    found = {n: shutil.which(n) for n in names}
    if found.get("python3"):
        return "ok", f"python3 on PATH ({found['python3']})"
    alt = [f"{n} ({p})" for n, p in found.items() if p]
    if alt:
        return "warn", (
            "python3 not on PATH but plugin configs launch `python3`; found " + ", ".join(alt)
            + ". Add a python3 alias/shim or edit the configs' command."
        )
    return "fail", "python3 not found on PATH; hooks, MCP server and sidecar launch `python3`."


def _check_plugin_110_bundle(plugin_root: Path | None = None) -> tuple[str, str]:
    """Validate Agent Plugins 1.1.0 manifest/hooks/MCP config schema and entrypoints."""
    root = plugin_root or PLUGIN_ROOT
    errors: list[str] = []
    warnings: list[str] = []

    # 1. plugin.json
    plugin_name: str | None = None
    plugin_path = root / "plugin.json"
    if not plugin_path.is_file():
        errors.append("missing plugin.json")
    else:
        try:
            pdata = json.loads(plugin_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"invalid plugin.json ({exc})")
            pdata = None
        if isinstance(pdata, dict):
            for req_field in ("name", "version", "description"):
                val = pdata.get(req_field)
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"plugin.json missing non-empty '{req_field}'")
            if isinstance(pdata.get("name"), str) and pdata["name"].strip():
                plugin_name = pdata["name"].strip()
            logo = pdata.get("logo")
            if isinstance(logo, str) and logo.strip() and not (root / logo.strip()).is_file():
                warnings.append(f"plugin.json logo not found: {logo.strip()}")
            prompts = pdata.get("suggestedPrompts")
            if prompts is not None and (
                not isinstance(prompts, list) or not all(isinstance(p, str) and p.strip() for p in prompts)
            ):
                warnings.append("plugin.json suggestedPrompts must be a list of non-empty strings")
        elif pdata is not None:
            errors.append("plugin.json must be a JSON object")

    # 2. hooks.json
    hooks_path = root / "hooks.json"
    if not hooks_path.is_file():
        errors.append("missing hooks.json")
    else:
        try:
            hdata = json.loads(hooks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"invalid hooks.json ({exc})")
            hdata = None
        if isinstance(hdata, dict) and hdata:
            if plugin_name and plugin_name not in hdata:
                warnings.append(f"hooks.json namespace does not include {plugin_name!r}")
            for ns, events in hdata.items():
                if not isinstance(events, dict) or not events:
                    errors.append(f"hooks.json[{ns!r}] must be a non-empty object")
                    continue
                for ev, entries in events.items():
                    if not isinstance(entries, list) or not entries:
                        errors.append(f"hooks.json[{ns!r}][{ev!r}] must be a non-empty list")
                        continue
                    for entry in entries:
                        sub = entry.get("hooks") if isinstance(entry, dict) and "hooks" in entry else [entry]
                        if not isinstance(sub, list) or not sub:
                            errors.append(f"hooks.json[{ns!r}][{ev!r}] has empty hooks list")
                            continue
                        for h in sub:
                            cmd = h.get("command") if isinstance(h, dict) else None
                            if not isinstance(cmd, str) or not cmd.strip():
                                errors.append(f"hooks.json[{ns!r}][{ev!r}] entry missing command")
        elif hdata is not None:
            errors.append("hooks.json must be a non-empty JSON object")

    # 3. mcp_config.json
    mcp_path = root / "mcp_config.json"
    mcp_count = 0
    if not mcp_path.is_file():
        errors.append("missing mcp_config.json")
    else:
        try:
            mdata = json.loads(mcp_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"invalid mcp_config.json ({exc})")
            mdata = None
        if isinstance(mdata, dict):
            servers = mdata.get("mcpServers")
            if not isinstance(servers, dict) or not servers:
                errors.append("mcp_config.json must define a non-empty 'mcpServers' object")
            else:
                for srv_name, srv in servers.items():
                    mcp_count += 1
                    if not isinstance(srv, dict):
                        errors.append(f"mcpServers[{srv_name!r}] must be an object")
                        continue
                    cmd = srv.get("command")
                    url = srv.get("url") or srv.get("serverUrl")
                    has_cmd = isinstance(cmd, str) and bool(cmd.strip())
                    has_url = isinstance(url, str) and bool(url.strip())
                    if not has_cmd and not has_url:
                        errors.append(f"mcpServers[{srv_name!r}] must specify 'command' or 'url'")
                    args = srv.get("args")
                    if args is not None:
                        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                            errors.append(f"mcpServers[{srv_name!r}].args must be a list of strings")
                        else:
                            for arg in args:
                                if arg.startswith("${PLUGIN_ROOT}/"):
                                    rel = arg[len("${PLUGIN_ROOT}/"):].lstrip("/")
                                    if not (root / rel).is_file():
                                        errors.append(
                                            f"mcpServers[{srv_name!r}] entrypoint missing: {rel}"
                                        )
                    env = srv.get("env")
                    if env is not None and (
                        not isinstance(env, dict)
                        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
                    ):
                        errors.append(f"mcpServers[{srv_name!r}].env must be a string map")
        elif mdata is not None:
            errors.append("mcp_config.json must be a JSON object")

    if errors:
        return "fail", "Agent Plugins 1.1.0 validation failed: " + "; ".join(errors)
    if warnings:
        return "warn", "Agent Plugins 1.1.0 valid with warnings: " + "; ".join(warnings)
    return "ok", f"Agent Plugins 1.1.0 bundle valid (plugin={plugin_name}, mcpServers={mcp_count})"


def _check_gemini_api_and_credits(home: Path | None = None) -> tuple[str, str]:
    """Surface personal Gemini API key / CLI credits configuration without printing secrets or failing."""
    home_dir = home or Path.home()
    signals: list[str] = []
    warnings: list[str] = []

    gemini_key = os.environ.get("GEMINI_API_KEY")
    google_key = os.environ.get("GOOGLE_API_KEY")
    if gemini_key is not None:
        if gemini_key.strip():
            signals.append(f"GEMINI_API_KEY set ({len(gemini_key.strip())} chars)")
        else:
            warnings.append("GEMINI_API_KEY is set but empty")
    if google_key is not None:
        if google_key.strip():
            signals.append(f"GOOGLE_API_KEY set ({len(google_key.strip())} chars)")
        else:
            warnings.append("GOOGLE_API_KEY is set but empty")
    if gemini_key and gemini_key.strip() and google_key and google_key.strip():
        warnings.append("both GEMINI_API_KEY and GOOGLE_API_KEY are set (SDK precedence applies)")

    vertex_flag = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "").strip().lower()
    gcp_project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    if vertex_flag in ("1", "true", "yes"):
        proj_note = f" (project={gcp_project})" if gcp_project else ""
        signals.append(f"Vertex AI mode enabled{proj_note}")

    gemini_dir = home_dir / ".gemini"
    settings_path = gemini_dir / "settings.json"
    if _is_file_safe(settings_path):
        try:
            sdata = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(sdata, dict):
                auth_type = (
                    (sdata.get("security") or {}).get("auth", {}).get("selectedType")
                    if isinstance(sdata.get("security"), dict)
                    and isinstance((sdata.get("security") or {}).get("auth"), dict)
                    else None
                ) or sdata.get("selectedAuthType")
                if isinstance(auth_type, str) and auth_type.strip():
                    signals.append(f"CLI auth={auth_type.strip()}")
                else:
                    signals.append("~/.gemini/settings.json present")
        except (OSError, ValueError):
            warnings.append(f"could not parse {settings_path}")

    if _is_file_safe(gemini_dir / "oauth_creds.json"):
        signals.append("CLI OAuth creds present")

    if warnings:
        prefix = "; ".join(signals) + " | " if signals else ""
        return "warn", prefix + "; ".join(warnings)
    if signals:
        return "ok", "Gemini API / CLI credits config: " + "; ".join(signals)
    return "ok", "No personal GEMINI_API_KEY/GOOGLE_API_KEY env var set (using default Antigravity/OAuth session)"


_TURBO_KNOWN_CULPRITS = ("orca-status", "wt-agent-hooks")


def _is_file_safe(p: Path) -> bool:
    """Path.is_file() that treats permission/loop errors as "not a file" instead of raising."""
    try:
        return p.is_file()
    except (OSError, ValueError):
        return False


def _disabled_plugin_names(base: Path) -> set[str]:
    """Plugins explicitly disabled (``"enabled": false``) in ~/.gemini/config/config.json."""
    cfg = base / "config" / "config.json"
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return set()
    return {
        str(name)
        for name, meta in plugins.items()
        if isinstance(meta, dict) and meta.get("enabled") is False
    }


def _matcher_hits_update_focus(matcher: str) -> bool:
    if matcher in ("*", ".*"):
        return True
    if not matcher:
        return False
    if "update_focus" in matcher:
        return True
    try:
        return bool(re.fullmatch(matcher, "update_focus"))
    except re.error:
        return False


def _check_turbo_hook_conflicts(home: Path | None = None) -> tuple[str, str]:
    """Detect third-party PreToolUse wildcard/update_focus hooks that break Turbo Mode."""
    base = home if home is not None else (Path.home() / ".gemini")
    candidates: list[Path] = []
    top_hooks = base / "config" / "hooks.json"
    if _is_file_safe(top_hooks) and not top_hooks.is_symlink():
        candidates.append(top_hooks)
    plugins_dir = base / "config" / "plugins"
    disabled = _disabled_plugin_names(base)
    skipped_disabled: list[str] = []
    try:
        plugins_ok = plugins_dir.is_dir() and not plugins_dir.is_symlink()
    except OSError:
        plugins_ok = False
    if plugins_ok:
        for hp in sorted(plugins_dir.glob("*/hooks.json")):
            if hp.parent.name == "agy-scope":
                continue
            if hp.parent.name in disabled:
                skipped_disabled.append(hp.parent.name)
                continue
            if _is_file_safe(hp) and not hp.is_symlink():
                candidates.append(hp)

    conflicts: list[str] = []
    seen: set[str] = set()
    for hooks_path in candidates:
        try:
            data = json.loads(hooks_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):  # unreadable, non-UTF-8 or malformed third-party file
            continue
        if not isinstance(data, dict):
            continue

        pre_entries: list[Any] = []
        if isinstance(data.get("PreToolUse"), list):
            pre_entries.extend(data["PreToolUse"])
        for val in data.values():
            if isinstance(val, dict) and isinstance(val.get("PreToolUse"), list):
                pre_entries.extend(val["PreToolUse"])

        path_lower = str(hooks_path).lower()
        is_plugin = hooks_path.parent.parent.name == "plugins"
        label = hooks_path.parent.name if is_plugin else str(hooks_path)

        for entry in pre_entries:
            if not isinstance(entry, dict):
                continue
            entry_matcher = entry.get("matcher")
            sub_hooks = entry.get("hooks") if isinstance(entry.get("hooks"), list) else [entry]
            for h in sub_hooks:
                if not isinstance(h, dict):
                    continue
                cmd = str(h.get("command") or "")
                cmd_lower = cmd.lower()
                if "agy-scope" in cmd_lower or "agy_scope" in cmd_lower:
                    continue
                raw_matcher = h.get("matcher") if h.get("matcher") is not None else entry_matcher
                matcher = str(raw_matcher).strip() if raw_matcher is not None else ""

                culprits: list[str] = []
                for culprit in _TURBO_KNOWN_CULPRITS:
                    if culprit in cmd_lower or culprit in path_lower:
                        culprits.append(culprit)
                if re.search(r"\bask\b", cmd_lower):
                    culprits.append("references 'ask'")

                if _matcher_hits_update_focus(matcher) or (matcher == "" and culprits):
                    tag = f" [{', '.join(culprits)}]" if culprits else ""
                    desc = f"{label} ({hooks_path}, matcher={matcher or '<omitted>'}){tag}"
                    if desc not in seen:
                        seen.add(desc)
                        conflicts.append(desc)

    if conflicts:
        return (
            "warn",
            f"Found {len(conflicts)} third-party PreToolUse wildcard/update_focus hook(s) conflicting with Turbo Mode: "
            f"{'; '.join(conflicts)}. Remediation: disable that plugin in Customizations -> Installed, or edit its "
            "hooks.json to narrow the PreToolUse matcher (exclude update_focus) / move it to PostToolUse, or make "
            'the hook return {"decision":"allow"} so Turbo Mode stops prompting on update_focus.',
        )
    skipped_note = f"; skipped disabled plugin(s): {', '.join(skipped_disabled)}" if skipped_disabled else ""
    return (
        "ok",
        f"No conflicting third-party PreToolUse wildcard/update_focus hooks detected "
        f"(scanned {len(candidates)} hooks.json file(s){skipped_note})",
    )


def _check_ssd_write_amp(homes: list[Path]) -> tuple[str, str]:
    """Surface large task-*.log files and stuck Squirrel archives that cause SSD write amplification."""
    findings = sb.scan_write_amp_warnings(homes)
    # A large task log only amplifies writes while it is still being rewritten; logs untouched for
    # longer than the active window are just disk usage, so they never raise a WARN on their own.
    warnings = [w for w in findings if w.get("active", True)]
    stale = [w for w in findings if not w.get("active", True)]
    stale_note = ""
    if stale:
        stale_mb = sum(float(w.get("mb") or 0.0) for w in stale)
        stale_note = (
            f"{len(stale)} large idle task log(s) ({stale_mb:.1f} MB, untouched > "
            f"{sb.TASK_LOG_ACTIVE_WINDOW_SEC / 3600:.0f}h) are not being rewritten; they only use disk space "
            "and can be deleted manually while Antigravity is closed"
        )
    if warnings:
        summary = "; ".join(w["detail"] for w in warnings[:4])
        if len(warnings) > 4:
            summary += f" (+{len(warnings) - 4} more)"
        return (
            "warn",
            f"SSD write-amplification risk ({len(warnings)} active finding(s)): {summary}. "
            "Note: Antigravity v2.40.0/v2.41.0 has a known O_TRUNC task-log rewrite regression. "
            "Remediation: update Antigravity past v2.41.0; then quit Antigravity and manually delete the listed "
            ".system_generated/tasks/task-*.log files or stuck Squirrel pending/Antigravity.zip archives "
            "(AGY Scope never deletes files itself)."
            + (f" Also: {stale_note}." if stale_note else ""),
        )
    if stale_note:
        return "ok", f"No active write-amplification detected; {stale_note}"
    return (
        "ok",
        "No large task-*.log files or stuck Squirrel pending/Antigravity.zip write-amp risks detected",
    )


def _check_runtime_env(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Check for injected local MITM proxy env vars and unsafe '!' in Windows USERPROFILE (#213986)."""
    env_map = os.environ if env is None else env
    issues: list[str] = []

    local_proxies: list[str] = []
    for key in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY"):
        val = env_map.get(key) or ""
        if "127.0.0.1" in val:
            safe_val = re.sub(r"://[^/@]+@", "://***@", val)
            local_proxies.append(f"{key}={safe_val}")

    cert_markers: list[str] = []
    if env_map.get("NODE_EXTRA_CA_CERTS"):
        cert_markers.append(f"NODE_EXTRA_CA_CERTS={env_map['NODE_EXTRA_CA_CERTS']}")
    for k, v in env_map.items():
        if "proxy_cert_" in k.lower() or "proxy_cert_" in str(v).lower():
            marker = f"{k}={v}"
            if marker not in cert_markers:
                cert_markers.append(marker)

    if local_proxies and cert_markers:
        issues.append(
            f"Injected local MITM proxy env vars detected ({', '.join(local_proxies)}; "
            f"cert: {', '.join(cert_markers[:3])}) — may intercept or break TLS/API requests"
        )

    userprofile = env_map.get("USERPROFILE") or ""
    if "!" in userprofile:
        issues.append(
            f"USERPROFILE contains '!' ({userprofile!r}) — triggers Windows shell-injection/delayed-expansion "
            "bug (#213986); avoid '!' in Windows profile paths or use a clean profile"
        )

    if issues:
        return "warn", "; ".join(issues)
    return "ok", "No injected local MITM proxy env vars or unsafe '!' in USERPROFILE detected"


def snapshot_language_server_log(log_path: Path, backup_dir: Path | None = None) -> Path | None:
    """Copy language_server.log to a timestamped backup before Electron truncates it on restart."""
    src = Path(log_path)
    try:
        if src.is_symlink() or not src.is_file():
            return None
        dest_dir = Path(backup_dir) if backup_dir is not None else (src.parent / "log_snapshots")
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        dest = dest_dir / f"{src.stem}-{stamp}{src.suffix}"
        shutil.copy2(src, dest)
        return dest
    except OSError:
        return None


def _guarded(fn: Any, *args: Any, **kwargs: Any) -> tuple[str, str]:
    """Run one check; an unexpected exception becomes a WARN instead of crashing the whole report."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # pragma: no cover - exercised via tests with a patched check
        name = getattr(fn, "__name__", "check").lstrip("_")
        return "warn", f"{name} crashed ({type(exc).__name__}: {exc}); please report this at the AGY Scope repo"


def _is_dir_safe(p: Path) -> bool:
    try:
        return p.is_dir()
    except (OSError, ValueError):
        return False


def _exists_safe(p: Path) -> bool:
    try:
        return p.exists() or p.is_symlink()
    except (OSError, ValueError):
        return False


EXIT_OK = 0
EXIT_FAIL = 1
EXIT_WARN_STRICT = 2


def _check_plugin_version(check_updates: bool = False) -> tuple[str, str]:
    """Installed AGY Scope version vs the newest release (network only with --check-updates)."""
    if check_updates:
        result = update_check.check_now()
        if result.get("error"):
            return "warn", update_check.format_result(result)
        return ("warn" if result.get("update_available") else "ok"), update_check.format_result(result)
    current = update_check.installed_version()
    status = update_check.cached_status()
    if status and status["update_available"]:
        return "warn", (
            f"v{current} installed; v{status['latest']} is available. Update with install.sh "
            "(install.ps1 on Windows); see CHANGELOG.md."
        )
    hint = update_check.stale_install_hint()
    if hint and not update_check._env_on(update_check.OPT_IN_ENV):
        return "ok", f"v{current}. {hint}"
    if status and status.get("checked_at"):
        age_d = max(0.0, (time.time() - float(status["checked_at"])) / 86400)
        return "ok", f"v{current} (up to date as of {age_d:.0f}d ago; run with --check-updates to re-check)"
    return "ok", f"v{current} (run `doctor.py --check-updates` to check for a newer release)"


def run_doctor(workspace: str | None = None, *, check_updates: bool = False) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append({
        "name": "python",
        "status": "ok" if py_ok else "fail",
        "detail": f"Python {platform.python_version()} ({sys.executable})"
        + ("" if py_ok else " — Python 3.10+ required"),
    })
    launcher_status, launcher_detail = _guarded(_check_python_launcher)
    checks.append({"name": "python_launcher", "status": launcher_status, "detail": launcher_detail})

    # Config files
    for fname in (
        "plugin.json",
        "mcp_config.json",
        "hooks.json",
        "gemini-extension.json",
        "sidecars/monitor/sidecar.json",
    ):
        fpath = PLUGIN_ROOT / fname
        try:
            json.loads(fpath.read_text(encoding="utf-8"))
            checks.append({"name": fname, "status": "ok", "detail": f"Valid JSON ({fpath})"})
        except Exception as exc:
            checks.append({"name": fname, "status": "fail", "detail": f"Invalid or missing {fpath}: {exc}"})

    # UI asset
    ui_path = PLUGIN_ROOT / "ui" / "viewer.html"
    try:
        ui_stat = ui_path.stat() if ui_path.is_file() else None
    except OSError:
        ui_stat = None
    checks.append({
        "name": "ui_viewer",
        "status": "ok" if ui_stat is not None else "fail",
        "detail": f"{ui_path} ({ui_stat.st_size:,} bytes)" if ui_stat is not None else f"Missing {ui_path}",
    })

    # Antigravity homes & active transcript discovery
    try:
        homes = [h for h in tm.candidate_antigravity_homes() if _is_dir_safe(h)]
    except Exception:
        homes = []
    recent: list[dict[str, Any]] = []
    if homes:
        try:
            recent = tm.list_recent_conversations(limit=5)
        except Exception:
            recent = []
        freshest = recent[0].get("transcript_path") or recent[0].get("conversation_id") if recent else None
        detail = f"{len(homes)} home(s): {', '.join(str(h) for h in homes[:3])}"
        if len(homes) > 3:
            detail += f" (+{len(homes) - 3} more)"
        if freshest:
            detail += f" | latest session: {freshest}"
        checks.append({"name": "antigravity_homes", "status": "ok", "detail": detail})
    else:
        checks.append({
            "name": "antigravity_homes",
            "status": "warn",
            "detail": "No Antigravity data directory found yet. Set ANTIGRAVITY_HOME if using a custom path.",
        })

    # Deprecated model check
    dep_status, dep_detail = _guarded(_check_model_deprecations, homes, recent=recent)
    checks.append({"name": "model_deprecations", "status": dep_status, "detail": dep_detail})

    # Rule bloat snapshot
    try:
        rb = tm.audit_rule_bloat(workspace)
        est = int(rb.get("est_tokens") or 0)
        budget = int(rb.get("budget_tokens") or 20000)
        file_count = rb.get("file_count", len(rb.get("files", [])))
        status = "warn" if rb.get("exceeds_budget") else "ok"
        checks.append({
            "name": "rule_bloat",
            "status": status,
            "detail": f"~{est:,} tokens across {file_count} always-on rule file(s) (budget {budget:,})",
        })
    except Exception as exc:
        checks.append({"name": "rule_bloat", "status": "warn", "detail": f"Could not audit rules: {exc}"})

    # MCP tool-bloat snapshot
    try:
        tb = tm.audit_tool_bloat(workspace)
        eager_n = len(tb.get("eager_tools") or [])
        idle_n = len(tb.get("idle_servers") or [])
        srv_n = int(tb.get("server_count") or 0)
        tb_status = "warn" if (eager_n > 2 or tb.get("exceeds_budget")) else "ok"
        checks.append({
            "name": "mcp_tool_bloat",
            "status": tb_status,
            "detail": f"{srv_n} MCP server(s), {eager_n} eager tool(s), {idle_n} idle server(s)",
        })
    except Exception as exc:
        checks.append({"name": "mcp_tool_bloat", "status": "warn", "detail": f"Could not audit MCP tool bloat: {exc}"})

    # Upstream tracker staleness check
    try:
        state_path = Path(__file__).resolve().parent.parent / "docs" / "upstream-tracker" / "state.json"
        if state_path.is_file():
            age_days = (time.time() - state_path.stat().st_mtime) / 86400.0
            checks.append({
                "name": "upstream_sync",
                "status": "warn" if age_days > 7.0 else "ok",
                "detail": f"Upstream tracker last synced {age_days:.1f}d ago ({state_path.name})",
            })
        else:
            checks.append({
                "name": "upstream_sync",
                "status": "warn",
                "detail": "Upstream tracker state.json missing; run python3 scripts/sync_upstream_docs.py",
            })
    except Exception as exc:
        checks.append({"name": "upstream_sync", "status": "warn", "detail": f"Could not check upstream sync: {exc}"})

    # Legacy plugin coexistence check
    legacy_dir = Path.home() / ".gemini" / "config" / "plugins" / "antigravity-context-guard"
    if _exists_safe(legacy_dir):
        checks.append({
            "name": "legacy_plugin",
            "status": "warn",
            "detail": (
                f"Legacy plugin found at {legacy_dir}. Disable it in Customizations -> Installed "
                f"or remove {legacy_dir} so duplicate lifecycle hooks do not fire."
            ),
        })
    else:
        checks.append({
            "name": "legacy_plugin",
            "status": "ok",
            "detail": "No conflicting legacy antigravity-context-guard plugin detected",
        })

    # Hooks kill-switch check
    env_disabled = os.environ.get("AGY_HOOKS_DISABLED") == "1"
    kill_files = [str(h / "hooks_disabled") for h in homes if _exists_safe(h / "hooks_disabled")]
    if env_disabled or kill_files:
        reasons: list[str] = []
        if env_disabled:
            reasons.append("AGY_HOOKS_DISABLED=1")
        if kill_files:
            reasons.append(f"kill-switch file(s): {', '.join(kill_files)}")
        checks.append({
            "name": "hooks_kill_switch",
            "status": "warn",
            "detail": f"All AGY Scope hooks are currently disabled ({'; '.join(reasons)}).",
        })
    else:
        checks.append({
            "name": "hooks_kill_switch",
            "status": "ok",
            "detail": "Hooks active (no AGY_HOOKS_DISABLED or hooks_disabled kill-switch detected)",
        })

    # Hooks health lint
    h_status, h_detail = _guarded(_check_hooks_health)
    checks.append({"name": "hooks_health", "status": h_status, "detail": h_detail})

    # Third-party Turbo Mode wildcard hook conflicts
    th_status, th_detail = _guarded(_check_turbo_hook_conflicts)
    checks.append({"name": "turbo_hook_conflicts", "status": th_status, "detail": th_detail})

    # SSD write-amplification watchdog (large task-*.log & Squirrel pending/Antigravity.zip)
    wa_status, wa_detail = _guarded(_check_ssd_write_amp, homes)
    checks.append({"name": "ssd_write_amp", "status": wa_status, "detail": wa_detail})

    # Runtime proxy & Windows USERPROFILE path checks
    re_status, re_detail = _guarded(_check_runtime_env)
    checks.append({"name": "runtime_env", "status": re_status, "detail": re_detail})

    # Agent Plugins 1.1.0 manifest/hooks/MCP config validity
    p110_status, p110_detail = _guarded(_check_plugin_110_bundle)
    checks.append({"name": "plugin_110_manifest", "status": p110_status, "detail": p110_detail})

    # Personal Gemini API key / CLI credits configuration (never fails report["ok"])
    g_status, g_detail = _guarded(_check_gemini_api_and_credits)
    checks.append({"name": "gemini_api_credits", "status": g_status, "detail": g_detail})

    v_status, v_detail = _guarded(_check_plugin_version, check_updates)
    checks.append({"name": "agy_scope_version", "status": v_status, "detail": v_detail})

    # Optional Node check for titlebar companion
    n_status, n_detail = _guarded(_check_node_version)
    checks.append({"name": "node_titlebar", "status": n_status, "detail": n_detail})

    has_fail = any(c["status"] == "fail" for c in checks)
    return {
        "ok": not has_fail,
        "fail_count": sum(1 for c in checks if c["status"] == "fail"),
        "warn_count": sum(1 for c in checks if c["status"] == "warn"),
        "platform": platform.platform(),
        "wsl": bool(os.environ.get("WSL_DISTRO_NAME")),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AGY Scope environment and plugin self-check.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--workspace", default=None, help="Optional workspace path for rule bloat audit")
    parser.add_argument(
        "--strict",
        action="store_true",
        help=f"Exit {EXIT_WARN_STRICT} when there are warnings but no failures (default: warnings exit 0)",
    )
    parser.add_argument(
        "--check-updates",
        action="store_true",
        help="Check online for a newer AGY Scope release (the only doctor option that uses the network)",
    )
    parser.epilog = (
        f"Exit codes: {EXIT_OK} = pass (warnings allowed unless --strict), {EXIT_FAIL} = at least one FAIL, "
        f"{EXIT_WARN_STRICT} = warnings only with --strict."
    )
    args = parser.parse_args(argv)

    report = run_doctor(workspace=args.workspace, check_updates=args.check_updates)
    if not report["ok"]:
        rc = EXIT_FAIL
    elif args.strict and report.get("warn_count"):
        rc = EXIT_WARN_STRICT
    else:
        rc = EXIT_OK
    if args.json:
        print(json.dumps({**report, "exit_code": rc}, indent=2))
    else:
        print(f"AGY Scope Doctor — {report['platform']}" + (" (WSL)" if report["wsl"] else ""))
        for c in report["checks"]:
            tag = c["status"].upper().ljust(4)
            print(f"  [{tag}] {c['name']}: {c['detail']}")
        warn_n = int(report.get("warn_count") or 0)
        fail_n = int(report.get("fail_count") or 0)
        counts = ", ".join(
            part for part in (f"{fail_n} fail(s)" if fail_n else "", f"{warn_n} warning(s)" if warn_n else "") if part
        )
        print("\nStatus:", ("PASS" if report["ok"] else "FAIL") + (f" ({counts})" if counts else ""))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
