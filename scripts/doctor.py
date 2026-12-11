#!/usr/bin/env python3
"""Self-check diagnostic CLI for AGY Scope (`python3 scripts/doctor.py`)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pricing_and_cost as pc  # noqa: E402
import transcript_metrics as tm  # noqa: E402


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
    except (OSError, json.JSONDecodeError) as exc:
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
        except (OSError, json.JSONDecodeError) as exc:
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
        except (OSError, json.JSONDecodeError) as exc:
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
        except (OSError, json.JSONDecodeError) as exc:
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
    if settings_path.is_file():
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
        except (OSError, json.JSONDecodeError):
            warnings.append(f"could not parse {settings_path}")

    if (gemini_dir / "oauth_creds.json").is_file():
        signals.append("CLI OAuth creds present")

    if warnings:
        prefix = "; ".join(signals) + " | " if signals else ""
        return "warn", prefix + "; ".join(warnings)
    if signals:
        return "ok", "Gemini API / CLI credits config: " + "; ".join(signals)
    return "ok", "No personal GEMINI_API_KEY/GOOGLE_API_KEY env var set (using default Antigravity/OAuth session)"


def run_doctor(workspace: str | None = None) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append({
        "name": "python",
        "status": "ok" if py_ok else "fail",
        "detail": f"Python {platform.python_version()} ({sys.executable})"
        + ("" if py_ok else " — Python 3.10+ required"),
    })
    launcher_status, launcher_detail = _check_python_launcher()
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
    homes = [h for h in tm.candidate_antigravity_homes() if h.is_dir()]
    recent: list[dict[str, Any]] = []
    if homes:
        try:
            recent = tm.list_recent_conversations(limit=5)
        except Exception:
            recent = []
        freshest = recent[0].get("transcript_path") or recent[0].get("conversation_id") if recent else None
        detail = f"{len(homes)} home(s): {', '.join(str(h) for h in homes[:3])}"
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
    dep_status, dep_detail = _check_model_deprecations(homes, recent=recent)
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

    # Legacy plugin coexistence check
    legacy_dir = Path.home() / ".gemini" / "config" / "plugins" / "antigravity-context-guard"
    if legacy_dir.exists():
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
    kill_files = [str(h / "hooks_disabled") for h in homes if (h / "hooks_disabled").exists()]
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
    h_status, h_detail = _check_hooks_health()
    checks.append({"name": "hooks_health", "status": h_status, "detail": h_detail})

    # Agent Plugins 1.1.0 manifest/hooks/MCP config validity
    p110_status, p110_detail = _check_plugin_110_bundle()
    checks.append({"name": "plugin_110_manifest", "status": p110_status, "detail": p110_detail})

    # Personal Gemini API key / CLI credits configuration (never fails report["ok"])
    g_status, g_detail = _check_gemini_api_and_credits()
    checks.append({"name": "gemini_api_credits", "status": g_status, "detail": g_detail})

    # Optional Node check for titlebar companion
    n_status, n_detail = _check_node_version()
    checks.append({"name": "node_titlebar", "status": n_status, "detail": n_detail})

    has_fail = any(c["status"] == "fail" for c in checks)
    return {
        "ok": not has_fail,
        "platform": platform.platform(),
        "wsl": bool(os.environ.get("WSL_DISTRO_NAME")),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AGY Scope environment and plugin self-check.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    parser.add_argument("--workspace", default=None, help="Optional workspace path for rule bloat audit")
    args = parser.parse_args(argv)

    report = run_doctor(workspace=args.workspace)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"AGY Scope Doctor — {report['platform']}" + (" (WSL)" if report["wsl"] else ""))
        for c in report["checks"]:
            tag = c["status"].upper().ljust(4)
            print(f"  [{tag}] {c['name']}: {c['detail']}")
        print("\nStatus:", "PASS" if report["ok"] else "FAIL")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
