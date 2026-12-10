"""Live Language Server quota collector & pool capacity calibration for AGY Scope.

Polls the local Antigravity Language Server (`GetUserStatus`) with a short
debounce, appends changes to `qa_quota_snapshots.jsonl` (shared schema with
antigravity-qa), and calibrates each quota pool's capacity in weighted tokens.
"""

from __future__ import annotations

import json
import os
import re
import time
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

QUOTA_SNAPSHOTS_FILENAME = "qa_quota_snapshots.jsonl"
POLL_STAMP_FILENAME = "qa_quota_poll_stamp.json"
DEFAULT_HEARTBEAT_S = 300.0
DEFAULT_POLL_INTERVAL_S = 30.0
MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024
KEEP_SNAPSHOT_LINES = 4000

# Empirically calibrated pool capacities (2026-12-04 probes):
# - Gemini 4: ~393.3M Hydrogen-Medium weighted tokens (1 : 0.05 : 5)
# - Claude:   ~5.00M Sonnet-Medium weighted tokens per 5h window (Sonnet=1x, Opus=2x)
CALIBRATED_POOL_CAPACITY_WT: dict[str, int] = {
    "Gemini 4": 393_309_591,
    "Claude": 5_004_193,
}


def estimate_pool_runway(
    pool_name: str,
    remaining_pct: float,
    model_label: str | None = None,
) -> dict[str, int | float] | None:
    """Return calibrated remaining weighted tokens and model-equivalent tokens for a pool."""
    cap = CALIBRATED_POOL_CAPACITY_WT.get(pool_name)
    if not cap or remaining_pct < 0:
        return None
    rem_wt = round(cap * (float(remaining_pct) / 100.0))
    mult = get_model_quota_multiplier(model_label) if model_label else 1.0
    if pool_name == "Claude" and model_label and "opus" in model_label.lower():
        mult = 2.0
    elif pool_name == "Claude":
        mult = 1.0
    rem_model_tokens = round(rem_wt / max(0.1, mult))
    return {
        "poolCapacityWt": cap,
        "remainingWt": rem_wt,
        "modelMultiplier": mult,
        "remainingModelFreshEq": rem_model_tokens,
    }


def _candidate_homes() -> list[Path]:
    import sys

    tm_mod = sys.modules.get("transcript_metrics")
    if tm_mod is not None and hasattr(tm_mod, "candidate_antigravity_homes"):
        return list(tm_mod.candidate_antigravity_homes())
    import home_paths as hp

    return hp.candidate_antigravity_homes()


def classify_quota_pool(model_label: str | None) -> str:
    lower = (model_label or "").lower()
    if "claude" in lower or "opus" in lower or "sonnet" in lower or "haiku" in lower:
        return "Claude"
    if any(k in lower for k in ("gemini", "carbon", "hydrogen", "neon", "argon", "orchestrator")):
        return "Gemini 4"
    return "Other"


def get_model_quota_multiplier(model_label: str | None) -> float:
    if not model_label:
        return 1.0
    eff = model_label.strip().lower()
    is_high = "(high)" in eff or eff.endswith("-high") or "tiered-high" in eff
    is_low = "(low)" in eff or eff.endswith("-low")
    if "opus" in eff:
        return 2.5 if is_high else 2.0
    if "flash" in eff or "haiku" in eff or "lite" in eff:
        return 0.35 if is_high else 0.25
    if "carbon" in eff or "argon" in eff:
        return 8.0
    if "neon" in eff:
        return 2.0
    if "hydrogen" in eff:
        return 0.5 if is_low else 1.0
    if is_low:
        return 0.5
    return 1.0


def compute_weighted_burn_tokens(
    fresh_input: int,
    cache_read: int,
    output: int,
    model_label: str | None = None,
) -> int:
    base = (
        max(0, int(fresh_input)) * 1.0
        + max(0, int(cache_read)) * 0.05
        + max(0, int(output)) * 5.0
    )
    return round(base * get_model_quota_multiplier(model_label))


def _is_pid_alive(pid: int, *, hub_path: Path | str | None = None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if hub_path is not None:
        norm = str(hub_path).replace("\\", "/")
        if norm.startswith("/mnt/") and len(norm) > 6 and norm[6] == "/":
            # Windows LS hub inspected from WSL2: Windows PIDs do not exist in Linux /proc,
            # so os.kill(pid, 0) would falsely reject a live Windows Language Server.
            return True
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def find_live_ls_hub(roots: list[Path] | None = None) -> dict[str, Any] | None:
    search_roots = roots if roots is not None else _candidate_homes()
    candidates: list[dict[str, Any]] = []
    for root in search_roots:
        daemon_dir = root / "daemon"
        if not daemon_dir.is_dir():
            continue
        try:
            entries = list(daemon_dir.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not (entry.is_file() and entry.name.startswith("hub_") and entry.name.endswith(".json")):
                continue
            try:
                st = entry.stat()
                parsed = json.loads(entry.read_text(encoding="utf-8"))
                pid = parsed.get("pid")
                https_port = parsed.get("httpsPort")
                csrf = parsed.get("csrfToken")
                if (
                    isinstance(pid, int)
                    and isinstance(https_port, int)
                    and https_port > 0
                    and isinstance(csrf, str)
                    and csrf
                    and _is_pid_alive(pid, hub_path=entry)
                ):
                    candidates.append(
                        {
                            "pid": pid,
                            "httpsPort": https_port,
                            "lsVersion": parsed.get("lsVersion"),
                            "csrfToken": csrf,
                            "mtime": st.st_mtime,
                            "root": root,
                        }
                    )
            except (OSError, ValueError, TypeError):
                continue
    if not candidates:
        return None
    candidates.sort(key=lambda c: c["mtime"], reverse=True)
    return candidates[0]


def parse_user_status_quota_response(
    raw_json: Any,
    *,
    captured_at: str | None = None,
    ls_version: str | None = None,
    ls_pid: int | None = None,
) -> dict[str, Any] | None:
    if not isinstance(raw_json, dict):
        return None
    user_status = raw_json.get("userStatus")
    if not isinstance(user_status, dict):
        return None
    cascade = user_status.get("cascadeModelConfigData")
    if not isinstance(cascade, dict):
        return None
    configs = cascade.get("clientModelConfigs")
    if not isinstance(configs, list) or not configs:
        return None

    pool_map: dict[str, dict[str, Any]] = {}
    for item in configs:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        qi = item.get("quotaInfo")
        if not label or not isinstance(qi, dict):
            continue
        frac = qi.get("remainingFraction")
        if not isinstance(frac, (int, float)):
            continue
        frac_f = float(frac)
        pool_name = classify_quota_pool(label)
        reset_iso = qi.get("resetTime") if isinstance(qi.get("resetTime"), str) else None
        existing = pool_map.get(pool_name)
        if existing is None:
            pool_map[pool_name] = {
                "remainingFraction": frac_f,
                "resetTimeIso": reset_iso,
                "modelLabels": [label],
            }
        else:
            if label not in existing["modelLabels"]:
                existing["modelLabels"].append(label)
            if frac_f < existing["remainingFraction"]:
                existing["remainingFraction"] = frac_f
                if reset_iso:
                    existing["resetTimeIso"] = reset_iso

    if not pool_map:
        return None

    pools = [
        {
            "poolName": name,
            "remainingFraction": round(data["remainingFraction"], 7),
            "remainingPct": round(data["remainingFraction"] * 100.0, 4),
            "resetTimeIso": data["resetTimeIso"],
            "modelLabels": data["modelLabels"],
        }
        for name, data in pool_map.items()
    ]
    return {
        "capturedAt": captured_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "lsVersion": ls_version,
        "lsPid": ls_pid,
        "pools": pools,
    }


def fetch_live_ls_quota(
    roots: list[Path] | None = None,
    timeout_s: float = 0.6,
) -> tuple[dict[str, Any] | None, Path | None]:
    hub = find_live_ls_hub(roots)
    if not hub:
        return None, None

    import ssl  # lazy: ~50ms import cost, only needed when a live LS hub exists
    import urllib.error
    import urllib.request

    url = f"https://127.0.0.1:{hub['httpsPort']}/exa.language_server_pb.LanguageServerService/GetUserStatus"
    body = json.dumps({"metadata": {"ideName": "antigravity"}}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Codeium-Csrf-Token": hub["csrfToken"],
        },
    )
    ctx = ssl._create_unverified_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
    )
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            if resp.status < 200 or resp.status >= 300:
                return None, hub["root"]
            raw = resp.read(1024 * 1024).decode("utf-8", errors="replace")
            parsed = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None, hub["root"]

    snap = parse_user_status_quota_response(
        parsed,
        ls_version=hub.get("lsVersion"),
        ls_pid=hub.get("pid"),
    )
    return snap, hub["root"]


def _parse_iso_ms(iso_str: Any) -> float | None:
    """Epoch milliseconds for an ISO/epoch timestamp via the shared transcript_metrics.parse_timestamp."""
    import transcript_metrics as tm  # noqa: PLC0415 - lazy: transcript_metrics imports this module lazily too

    sec = tm.parse_timestamp(iso_str)
    return sec * 1000.0 if sec is not None else None


def _snapshots_have_meaningful_delta(prev: dict[str, Any], nxt: dict[str, Any]) -> bool:
    if (prev.get("lsVersion") or "") != (nxt.get("lsVersion") or ""):
        return True
    prev_by_pool = {p.get("poolName"): p for p in (prev.get("pools") or []) if isinstance(p, dict)}
    for np in nxt.get("pools") or []:
        if not isinstance(np, dict):
            continue
        pp = prev_by_pool.get(np.get("poolName"))
        if pp is None:
            return True
        if (pp.get("resetTimeIso") or "") != (np.get("resetTimeIso") or ""):
            return True
        try:
            if abs(float(pp.get("remainingFraction", 0.0)) - float(np.get("remainingFraction", 0.0))) >= 0.00001:
                return True
        except (TypeError, ValueError):
            return True
    return False


def _read_last_snapshot(file_path: Path) -> dict[str, Any] | None:
    try:
        if not file_path.is_file():
            return None
        size = file_path.stat().st_size
        if size == 0:
            return None
        read_size = min(size, 8192)
        with file_path.open("rb") as f:
            f.seek(size - read_size)
            chunk = f.read(read_size).decode("utf-8", errors="replace")
        for line in reversed(chunk.strip().splitlines()):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if isinstance(rec, dict):
                return rec
    except (OSError, ValueError):
        return None
    return None


def append_quota_snapshot_if_changed(
    snapshot: dict[str, Any],
    primary_root: Path | None = None,
    heartbeat_s: float = DEFAULT_HEARTBEAT_S,
) -> bool:
    root = primary_root
    if root is None:
        homes = _candidate_homes()
        root = next((h for h in homes if h.is_dir()), homes[0] if homes else None)
    if root is None:
        return False

    file_path = root / QUOTA_SNAPSHOTS_FILENAME
    try:
        import subagent_ledger as _sl

        lock_ctx = _sl.file_lock(str(file_path) + ".lock")
        replace_fn = _sl.replace_with_retry
    except Exception:
        from contextlib import nullcontext

        lock_ctx = nullcontext()
        replace_fn = os.replace

    try:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_ctx:
            prev = _read_last_snapshot(file_path)
            if prev is not None:
                prev_ms = _parse_iso_ms(prev.get("capturedAt"))
                next_ms = _parse_iso_ms(snapshot.get("capturedAt"))
                elapsed_s = ((next_ms - prev_ms) / 1000.0) if (prev_ms and next_ms) else heartbeat_s
                if not _snapshots_have_meaningful_delta(prev, snapshot) and elapsed_s < heartbeat_s:
                    return False

            if file_path.is_file() and file_path.stat().st_size > MAX_SNAPSHOT_BYTES:
                lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP_SNAPSHOT_LINES:]
                tmp_path = file_path.with_suffix(file_path.suffix + f".tmp.{os.getpid()}")
                try:
                    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    replace_fn(tmp_path, file_path)
                finally:
                    try:
                        if tmp_path.exists():
                            tmp_path.unlink()
                    except OSError:
                        pass

            with file_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(snapshot, separators=(",", ":")) + "\n")
            return True
    except OSError:
        return False


def poll_and_record_quota(
    min_poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    timeout_s: float = 0.6,
    roots: list[Path] | None = None,
) -> dict[str, Any] | None:
    """Poll the live LS quota at most once per `min_poll_interval_s` and log changes."""
    homes = roots if roots is not None else _candidate_homes()
    primary = next((h for h in homes if h.is_dir()), homes[0] if homes else None)
    if primary is None:
        return None

    stamp_path = primary / POLL_STAMP_FILENAME
    now = time.time()
    try:
        if stamp_path.is_file() and (now - stamp_path.stat().st_mtime) < min_poll_interval_s:
            return None
        stamp_path.write_text(str(now), encoding="utf-8")
    except OSError:
        pass

    snap, hub_root = fetch_live_ls_quota(roots=homes, timeout_s=timeout_s)
    if snap is not None:
        append_quota_snapshot_if_changed(snap, primary_root=hub_root or primary)
    return snap


def load_quota_snapshots(roots: list[Path] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
    search_roots = roots if roots is not None else _candidate_homes()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in search_roots:
        fp = root / QUOTA_SNAPSHOTS_FILENAME
        if not fp.is_file():
            continue
        try:
            lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or not isinstance(rec.get("pools"), list):
                continue
            key = f"{rec.get('capturedAt', '')}::{rec.get('lsVersion', '')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(rec)
    out.sort(key=lambda r: _parse_iso_ms(r.get("capturedAt")) or 0.0)
    return out


def compute_quota_calibration(
    snapshots: list[dict[str, Any]],
    turns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if len(snapshots) < 2 or not turns:
        return []

    sorted_snaps = sorted(snapshots, key=lambda s: _parse_iso_ms(s.get("capturedAt")) or 0.0)
    sorted_turns = sorted(turns, key=lambda t: float(t.get("epochMs") or 0.0))
    turn_epochs = [float(t.get("epochMs") or 0.0) for t in sorted_turns]
    turn_pools = [classify_quota_pool(t.get("modelLabel")) for t in sorted_turns]

    agg: dict[str, dict[str, Any]] = {}
    latest_pool_state: dict[str, dict[str, Any]] = {}
    for snap in sorted_snaps:
        for p in snap.get("pools") or []:
            if isinstance(p, dict) and p.get("poolName"):
                latest_pool_state[p["poolName"]] = p

    for i in range(len(sorted_snaps) - 1):
        s1, s2 = sorted_snaps[i], sorted_snaps[i + 1]
        t1 = _parse_iso_ms(s1.get("capturedAt"))
        t2 = _parse_iso_ms(s2.get("capturedAt"))
        if t1 is None or t2 is None or t2 <= t1:
            continue
        s2_pools = {p.get("poolName"): p for p in (s2.get("pools") or []) if isinstance(p, dict)}
        for p1 in s1.get("pools") or []:
            if not isinstance(p1, dict):
                continue
            pool_name = p1.get("poolName")
            p2 = s2_pools.get(pool_name)
            if not pool_name or not p2:
                continue
            r1 = p1.get("resetTimeIso")
            r2 = p2.get("resetTimeIso")
            if r1 and r2 and r1 != r2:
                continue
            try:
                drop_frac = float(p1.get("remainingFraction", 0.0)) - float(p2.get("remainingFraction", 0.0))
            except (TypeError, ValueError):
                continue
            if drop_frac <= 0.00001:
                continue

            wt_sum = 0
            fresh_sum = 0
            cached_sum = 0
            out_sum = 0
            for idx in range(bisect_right(turn_epochs, t1), bisect_right(turn_epochs, t2)):
                if turn_pools[idx] != pool_name:
                    continue
                turn = sorted_turns[idx]
                turn_wt = int(turn.get("weightedBurnTokens") or 0)
                if turn_wt <= 0:
                    turn_wt = compute_weighted_burn_tokens(
                        int(turn.get("freshInputTokens") or 0),
                        int(turn.get("cacheReadTokens") or 0),
                        int(turn.get("outputTokens") or 0),
                        turn.get("modelLabel"),
                    )
                wt_sum += turn_wt
                fresh_sum += int(turn.get("freshInputTokens") or 0)
                cached_sum += int(turn.get("cacheReadTokens") or 0)
                out_sum += int(turn.get("outputTokens") or 0)

            if wt_sum <= 0:
                continue

            ls_ver = s2.get("lsVersion") or s1.get("lsVersion") or "unknown"
            key = f"{pool_name}::{ls_ver}"
            acc = agg.setdefault(
                key,
                {
                    "poolName": pool_name,
                    "lsVersion": ls_ver,
                    "sampleIntervals": 0,
                    "quotaPctDropped": 0.0,
                    "weightedBurnTokens": 0,
                    "freshInputTokens": 0,
                    "cacheReadTokens": 0,
                    "outputTokens": 0,
                },
            )
            acc["sampleIntervals"] += 1
            acc["quotaPctDropped"] += drop_frac * 100.0
            acc["weightedBurnTokens"] += wt_sum
            acc["freshInputTokens"] += fresh_sum
            acc["cacheReadTokens"] += cached_sum
            acc["outputTokens"] += out_sum

    rows: list[dict[str, Any]] = []
    for acc in agg.values():
        if acc["quotaPctDropped"] <= 0.001 or acc["weightedBurnTokens"] <= 0:
            continue
        pct_per_1m = (acc["quotaPctDropped"] / acc["weightedBurnTokens"]) * 1_000_000.0
        cap_wt = round(acc["weightedBurnTokens"] / (acc["quotaPctDropped"] / 100.0))
        latest_p = latest_pool_state.get(acc["poolName"], {})
        rem_frac = float(latest_p.get("remainingFraction") or 0.0)
        rows.append(
            {
                "poolName": acc["poolName"],
                "lsVersion": acc["lsVersion"],
                "sampleIntervals": acc["sampleIntervals"],
                "quotaPctDropped": round(acc["quotaPctDropped"], 3),
                "weightedBurnTokens": acc["weightedBurnTokens"],
                "quotaPctPer1MWtTokens": round(pct_per_1m, 3),
                "estimatedPoolCapacityWtTokens": cap_wt,
                "estimatedRemainingWtTokens": round(cap_wt * rem_frac),
                "remainingPct": latest_p.get("remainingPct"),
                "resetTimeIso": latest_p.get("resetTimeIso"),
            }
        )
    rows.sort(key=lambda r: (r["poolName"], -r["sampleIntervals"]))
    return rows


_LS_LIGHT_SAFETY_RE = re.compile(r"\b(?:sir_flash_lite|agy_tool_safety)\b")
_LS_HEAVY_SAFETY_RE = re.compile(r"\b(?:severe_internal_risks_agy|gemini-4-hydrogen-sonar)\b")
_LS_TRIGGERED_TRUE_RE = re.compile(r'triggered\s*[=:]\s*true\b', re.IGNORECASE)
_LS_FTS_CORTEX_RE = re.compile(r"CORTEX_TRAJECTORY|conversations_fts", re.IGNORECASE)


def scan_language_server_log(
    roots: list[Path] | None = None,
    tail_bytes: int = 262_144,
) -> dict[str, Any]:
    """Tail-scan language_server.log for background safety-monitor tax and FTS indexing loops."""
    search_roots = roots if roots is not None else _candidate_homes()
    candidates: list[Path] = []
    for root in search_roots:
        if not root.is_dir():
            continue
        for rel in (
            "language_server.log",
            "logs/language_server.log",
            "daemon/language_server.log",
        ):
            fp = root / rel
            if fp.is_file() and not fp.is_symlink():
                candidates.append(fp)

    if not candidates:
        return {
            "found": False,
            "log_path": None,
            "safety_light_calls": 0,
            "safety_heavy_calls": 0,
            "safety_total_calls": 0,
            "safety_triggered_true": 0,
            "fts_cortex_loop_count": 0,
            "alerts": [],
        }

    def _safe_mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    candidates.sort(key=_safe_mtime, reverse=True)
    target = candidates[0]
    try:
        size = target.stat().st_size
        with target.open("rb") as fh:
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
            raw = fh.read(tail_bytes)
        text = raw.decode("utf-8", errors="replace")
    except OSError:
        return {
            "found": False,
            "log_path": str(target),
            "safety_light_calls": 0,
            "safety_heavy_calls": 0,
            "safety_total_calls": 0,
            "safety_triggered_true": 0,
            "fts_cortex_loop_count": 0,
            "alerts": [],
        }

    light_calls = 0
    heavy_calls = 0
    triggered_true = 0
    fts_loop_count = 0
    for line in text.splitlines():
        has_light = bool(_LS_LIGHT_SAFETY_RE.search(line))
        has_heavy = bool(_LS_HEAVY_SAFETY_RE.search(line))
        if has_light:
            light_calls += 1
        if has_heavy:
            heavy_calls += 1
        if (has_light or has_heavy) and _LS_TRIGGERED_TRUE_RE.search(line):
            triggered_true += 1
        if _LS_FTS_CORTEX_RE.search(line) and (
            "fail" in line.lower() or "error" in line.lower() or "retry" in line.lower()
        ):
            fts_loop_count += 1

    total_safety = light_calls + heavy_calls
    alerts: list[str] = []
    if (heavy_calls >= 10 or total_safety >= 30) and triggered_true == 0:
        alerts.append(
            f"Background safety monitor overhead: {total_safety} calls "
            f"({light_calls} light, {heavy_calls} heavy escalations) in language_server.log tail with 0 true positives."
        )
    if fts_loop_count >= 5:
        alerts.append(
            f"Desktop indexer loop suspected: {fts_loop_count} CORTEX_TRAJECTORY/conversations_fts entries in language_server.log."
        )

    return {
        "found": True,
        "log_path": str(target),
        "safety_light_calls": light_calls,
        "safety_heavy_calls": heavy_calls,
        "safety_total_calls": total_safety,
        "safety_triggered_true": triggered_true,
        "fts_cortex_loop_count": fts_loop_count,
        "alerts": alerts,
    }
