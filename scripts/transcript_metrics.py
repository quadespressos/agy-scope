"""Bounded backward transcript.jsonl telemetry reader for AGY Scope.

Reads ~/.gemini/antigravity[-insiders]/brain/<id>/.system_generated/logs/transcript.jsonl
directly (avoiding SQLite WAL lock contention on conversations/*.db) to compute:
- Live context window size (input_tokens + cache_read_tokens)
- KV cache hit rate & consecutive zero-cache-hit turns
- Inter-turn elapsed time (KV cache-TTL eviction risk >= 35s / 19m)
- Steps since last USER_EXPLICIT turn & identical tool-call streaks (runaway loops)
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

import home_paths as hp  # noqa: E402
import pricing_and_cost as pc  # noqa: E402
import storage_and_bloat as sb  # noqa: E402
import subagent_ledger as sl  # noqa: E402
import telemetry_learner as tl  # noqa: E402

INITIAL_CHUNK_BYTES = 256 * 1024
MAX_CHUNK_BYTES = 4 * 1024 * 1024
MAX_CARRY_BYTES = 8 * 1024 * 1024


def _safe_int(val: Any, default: int = 0) -> int:
    """Coerce val to int safely, catching TypeError/ValueError and rejecting booleans."""
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Coerce val to finite float safely, catching TypeError/ValueError and rejecting booleans."""
    if val is None or isinstance(val, bool):
        return default
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (
        re.compile(
            r"\b(?:"
            r"AIza[0-9A-Za-z\-_]{20,}|"
            r"sk-(?:proj|svcacct|admin|ant-(?:api\d{2}|admin\d{2}|oat\d{2}))-[A-Za-z0-9\-_]{16,}|"
            r"sk-(?:live|test)_[A-Za-z0-9]{16,}|"
            r"sk-[A-Za-z0-9]{20,}|"
            r"(?:ghp|gho|ghr|ghs|ghu)_[A-Za-z0-9]{20,}|"
            r"github_pat_[A-Za-z0-9_]{20,}|"
            r"(?:AKIA|ASIA)[0-9A-Z]{16}|"
            r"glpat-[A-Za-z0-9\-_]{16,}|"
            r"hf_[A-Za-z0-9]{20,}|"
            r"sbp_[A-Za-z0-9]{20,}|"
            r"xox[baprs]-[A-Za-z0-9\-]{16,}|"
            r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
            r")\b"
        ),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9\-_.~+/=]{12,}"),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^:\s/@]+:[^@\s/]+@"),
        r"\1[REDACTED]@",
    ),
    (
        re.compile(
            r"(?i)\b((?:api[_-]?key|secret(?:_key)?|(?:auth|access|refresh|session)_?token|"
            r"password|passwd|private_key|client_secret|service_role_key|database_url)"
            r"\s*[:=]\s*['\"]?)([^\s'\",;]{6,})"
        ),
        r"\1[REDACTED]",
    ),
)


def redact_secrets(text: str) -> str:
    """Redact common API keys, private keys, tokens, and credential URLs from text."""
    if not text:
        return ""
    out = str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


DEFAULT_WARN_TOKENS = _safe_int(os.environ.get("AGY_CONTEXT_WARN_TOKENS"), 120000)
DEFAULT_URGENT_TOKENS = _safe_int(os.environ.get("AGY_CONTEXT_URGENT_TOKENS"), 160000)
DEFAULT_EOF_CHUNK_TOKENS = _safe_int(os.environ.get("AGY_CONTEXT_EOF_TOKENS"), 140000)
# Hard RAM KV-cache TTL cliff shown in the UI countdown; never below the learned gap threshold.
DEFAULT_CACHE_TTL_CLIFF_S = _safe_int(os.environ.get("AGY_CACHE_TTL_CLIFF_S"), 300)
# Gemini 4 Durable Implicit Caching SSD TTL (12h = 43,200s) for neon, carbon, and hydrogen.
DEFAULT_DURABLE_SSD_TTL_S = _safe_int(os.environ.get("AGY_DURABLE_SSD_TTL_S"), tl.DEFAULT_DURABLE_SSD_TTL_S)
DEFAULT_LOOP_STEPS = _safe_int(os.environ.get("AGY_LOOP_MAX_STEPS"), 25)
DEFAULT_COMPACTION_CEILING = _safe_int(os.environ.get("AGY_COMPACTION_CEILING"), 200000)
_BLOAT_FLOOR_TOKENS = 300_000
_BLOAT_CEILING_FACTOR = 1.15


class Thresholds(NamedTuple):
    """Context-size alert thresholds (tokens) for one compaction ceiling."""

    warn_tokens: int
    eof_tokens: int
    urgent_tokens: int
    bloat_tokens: int


def thresholds_for_ceiling(compaction_ceiling: int) -> Thresholds:
    """Warn/EOF/urgent/bloat thresholds, the single place they are derived.

    A 200K ceiling uses the (env-overridable) defaults; any other ceiling scales them
    proportionally. EOF chunking never exceeds DEFAULT_EOF_CHUNK_TOKENS, for streaming stability.
    """
    bloat = max(_BLOAT_FLOOR_TOKENS, int(compaction_ceiling * _BLOAT_CEILING_FACTOR))
    if compaction_ceiling == 200_000:
        return Thresholds(DEFAULT_WARN_TOKENS, DEFAULT_EOF_CHUNK_TOKENS, DEFAULT_URGENT_TOKENS, bloat)
    env_warn = os.environ.get("AGY_CONTEXT_WARN_TOKENS")
    env_urgent = os.environ.get("AGY_CONTEXT_URGENT_TOKENS")
    warn_val = int(compaction_ceiling * 0.60)
    urgent_val = int(compaction_ceiling * 0.80)
    if env_warn:
        try:
            warn_val = max(1_000, int(env_warn))
        except ValueError:
            pass
    if env_urgent:
        try:
            urgent_val = max(warn_val, int(env_urgent))
        except ValueError:
            pass
    return Thresholds(
        warn_tokens=warn_val,
        eof_tokens=min(DEFAULT_EOF_CHUNK_TOKENS, int(compaction_ceiling * 0.70)),
        urgent_tokens=urgent_val,
        bloat_tokens=bloat,
    )

def _record(cls: type) -> type:
    """Minimal @dataclass stand-in for the internal result records below (keyword/positional __init__ with
    defaults, __eq__, __repr__). Importing dataclasses pulls in inspect/ast (~10ms), paid by every hook run."""
    names = list(getattr(cls, "__annotations__", {}))
    defaults = {n: cls.__dict__[n] for n in names if n in cls.__dict__}

    def __init__(self: Any, *args: Any, **kwargs: Any) -> None:
        if len(args) > len(names):
            raise TypeError(f"{cls.__name__}() takes {len(names)} positional arguments but {len(args)} were given")
        for n, v in zip(names, args):
            if n in kwargs:
                raise TypeError(f"{cls.__name__}() got multiple values for argument '{n}'")
            kwargs[n] = v
        for n in names:
            if n in kwargs:
                object.__setattr__(self, n, kwargs.pop(n))
            elif n in defaults:
                object.__setattr__(self, n, defaults[n])
            else:
                raise TypeError(f"{cls.__name__}() missing required argument: '{n}'")
        if kwargs:
            raise TypeError(f"{cls.__name__}() got an unexpected keyword argument '{next(iter(kwargs))}'")

    def __eq__(self: Any, other: Any) -> Any:
        if other.__class__ is not self.__class__:
            return NotImplemented
        return all(getattr(self, n) == getattr(other, n) for n in names)

    def __repr__(self: Any) -> str:
        return f"{cls.__qualname__}(" + ", ".join(f"{n}={getattr(self, n)!r}" for n in names) + ")"

    cls.__init__ = __init__  # type: ignore[misc]
    cls.__eq__ = __eq__  # type: ignore[method-assign]
    cls.__repr__ = __repr__  # type: ignore[method-assign]
    cls.__hash__ = None  # type: ignore[assignment]  # like an unfrozen dataclass with eq=True
    return cls


_MODEL_PRICING = pc._MODEL_PRICING
_DEFAULT_PRICING = pc._DEFAULT_PRICING


def candidate_antigravity_homes() -> list[Path]:
    """Return existing/candidate Antigravity data directories across OSes and WSL2."""
    return hp.candidate_antigravity_homes()


def _mkstemp_json(directory: Path, prefix: str) -> tuple[int, str]:
    """tempfile.mkstemp(prefix=prefix, suffix=".json", dir=directory) without importing tempfile
    (which drags in shutil/random; ~5ms on every hook). Same O_EXCL / 0600 / retry-on-collision semantics."""
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    for _ in range(100):
        name = os.path.join(str(directory), f"{prefix}{os.urandom(6).hex()}.json")
        try:
            return os.open(name, flags, 0o600), name
        except FileExistsError:
            continue
    raise FileExistsError(f"No usable temporary file name found in {directory}")


def _atomic_write_json(
    target: Path,
    payload: Any,
    *,
    prefix: str = ".cg_tmp_",
    indent: int | None = None,
) -> bool:
    """Atomically persist JSON to target via tempfile.mkstemp + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = _mkstemp_json(target.parent, prefix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=True, indent=indent))  # one write; json.dump issues thousands
            fh.flush()
        os.replace(tmp_name, target)
        return True
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return False


def resolve_mem_db_path() -> Path | None:
    """Resolve antigravity-mem SQLite DB preferring PLUGIN_DATA / plugin_data before legacy ~/.antigravity-mem/mem.db."""
    plugin_data = os.environ.get("PLUGIN_DATA")
    if plugin_data:
        pd = Path(os.path.expanduser(plugin_data))
        for cand in (
            pd / "mem.db" if pd.name == "antigravity-mem" else pd.parent / "antigravity-mem" / "mem.db",
            pd / "antigravity-mem" / "mem.db",
        ):
            if cand.is_file():
                return cand

    homes = candidate_antigravity_homes()
    for root in homes:
        cand = root / "plugin_data" / "antigravity-mem" / "mem.db"
        if cand.is_file():
            return cand

    legacy = Path.home() / ".antigravity-mem" / "mem.db"
    if legacy.is_file():
        return legacy
    return None


_CUSTOM_PRICING_CACHE = pc._CUSTOM_PRICING_CACHE
_CUSTOM_PRICING_TTL_S = pc._CUSTOM_PRICING_TTL_S


def _load_custom_pricing() -> list[tuple[tuple[str, ...], tuple[float, float, float, str]]]:
    return pc._load_custom_pricing(candidate_antigravity_homes)


def _compaction_ceiling_for_model(model: str) -> tuple[int, int]:
    """Return (effective_compaction_ceiling, native_context_limit) for a model family."""
    return pc._compaction_ceiling_for_model(model)


_LARGE_CONTEXT_WINDOW = 1_048_576


def _reconcile_context_window(ceiling: int, native_limit: int, observed_peak: int) -> tuple[int, int, bool]:
    """Widen a model-table window that the transcript itself proves too small.

    A prompt cannot exceed the model's real context window, so an observed prompt above the table's
    ``native_limit`` (real data: claude-sonnet-5-5 at 744K prompt tokens vs a 200K table entry) means the
    table is stale. Returns (ceiling, native_limit, inferred) with both raised to the 1M tier (or the
    observed size when larger). An explicit AGY_COMPACTION_CEILING still wins for the ceiling.
    """
    if observed_peak <= native_limit:
        return ceiling, native_limit, False
    new_native = max(_LARGE_CONTEXT_WINDOW, observed_peak)
    new_ceiling = ceiling if os.environ.get("AGY_COMPACTION_CEILING") else max(ceiling, new_native)
    return new_ceiling, new_native, True


def _resolve_pricing(model: str) -> tuple[float, float, float, str]:
    """Return (input_rate, cached_read_rate, output_rate, tier_label) per 1M tokens."""
    return pc._resolve_pricing(model, candidate_antigravity_homes)


def _cache_min_floor(model: str) -> int:
    """Return implicit context-cache minimum token threshold per model family."""
    return tl.cache_min_floor(model)


def is_durable_ssd_model(model: str) -> bool:
    """Return True for Gemini 4 models supporting 12h Durable Implicit SSD Caching."""
    return tl.is_durable_ssd_model(model)


def _is_durable_ssd_hit(model: str, cache_read_tokens: int, gap_s: float | None) -> bool:
    """Return True when Gemini 4 restores cache_read_tokens > 0 after a >300s idle gap (<=12h)."""
    return bool(
        is_durable_ssd_model(model)
        and cache_read_tokens > 0
        and gap_s is not None
        and float(gap_s) > float(DEFAULT_CACHE_TTL_CLIFF_S)
        and float(gap_s) <= float(DEFAULT_DURABLE_SSD_TTL_S)
    )


def _preserves_high_cache_read(cache_read_tokens: int, total_context_tokens: int, floor_tokens: int) -> bool:
    """Return True when a turn preserves substantial cached prefix (e.g., Interactions API updates)."""
    if cache_read_tokens <= 0:
        return False
    if cache_read_tokens >= max(floor_tokens * 4, 16_384):
        return True
    if cache_read_tokens >= floor_tokens and total_context_tokens > 0:
        return (cache_read_tokens / total_context_tokens) >= 0.35
    return False


def _extract_thinking_level(model: str) -> str:
    """Extract thinking_level suffix (minimal/low/medium/high/xhigh) from model id."""
    return pc._extract_thinking_level(model)


def estimate_turn_cost(
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
) -> tuple[float, float, str]:
    """Return (cost_usd, cache_savings_usd, pricing_tier) for a single turn."""
    return pc.estimate_turn_cost(
        model,
        input_tokens,
        cache_read_tokens,
        output_tokens,
        candidate_antigravity_homes,
        cache_write_tokens=cache_write_tokens,
    )


_CACHE_WRITE_KEYS = ("cache_creation_tokens", "cache_creation_input_tokens", "cache_write_tokens")


def _node_cache_write_tokens(node: dict[str, Any]) -> int:
    """Cache-creation tokens when the transcript reports them separately (0 otherwise)."""
    for key in _CACHE_WRITE_KEYS:
        if node.get(key) is not None:
            return _safe_int(node.get(key))
    return 0


_USAGE_KEYS = ("input_tokens", "cache_read_tokens", "output_tokens", "inputTokens", "cacheReadTokens", "outputTokens")
_UNBILLED_PLANNER_STATUSES = frozenset({"ERROR", "FAILED", "CANCELED", "CANCELLED"})


def _is_unbilled_planner_node(node: dict[str, Any]) -> bool:
    """True for a PLANNER_RESPONSE that never produced a model call (e.g. blocked by a safety filter).

    Such attempts carry ``status: ERROR`` (plus an ``error`` string) and no usage fields at all. Counting
    them as turns zeroes the live context, inflates turn counts, and fakes a "context spike" on the next
    real turn, so token/cost accounting skips them. Nodes that report any usage are always billed turns.
    """
    if any(key in node for key in _USAGE_KEYS):
        return False
    return bool(node.get("error")) or str(node.get("status") or "").upper() in _UNBILLED_PLANNER_STATUSES


class _TurnCost(NamedTuple):
    cost_usd: float
    savings_usd: float
    tier: str
    actual_in_cost_usd: float
    uncached_in_cost_usd: float
    cold_penalty_usd: float
    write_surcharge_usd: float = 0.0
    projected_2027_write_surcharge_usd: float = 0.0


def _turn_cost(
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    cache_write_tokens: int = 0,
    *,
    cold_penalty_eligible: bool = True,
    as_of_date: str | None = None,
) -> _TurnCost:
    """Per-turn cost, cache savings, input-side cost (actual vs. all-uncached), and cold-cache penalty.

    The cold penalty is the extra paid for re-reading uncached input that could have been a cache read; it is
    not charged when the turn could never have been cached (first turn of a session, first turn after a
    compaction: pass cold_penalty_eligible=False).
    """
    cost, savings, tier = pc.estimate_turn_cost(
        model,
        input_tokens,
        cache_read_tokens,
        output_tokens,
        candidate_antigravity_homes,
        cache_write_tokens,
        as_of_date=as_of_date,
    )
    roi = pc.estimate_turn_cache_roi(
        model,
        cache_read_tokens,
        cache_write_tokens,
        candidate_antigravity_homes,
        as_of_date=as_of_date,
    )
    in_rate, cache_rate, _, _ = _resolve_pricing(model)
    actual_in = (
        input_tokens * in_rate
        + cache_read_tokens * cache_rate
        + cache_write_tokens * in_rate * pc.cache_write_multiplier(model, as_of_date=as_of_date)
    ) / 1_000_000.0
    uncached_in = ((input_tokens + cache_read_tokens + cache_write_tokens) * in_rate) / 1_000_000.0
    penalty = (
        round((input_tokens * max(0.0, in_rate - cache_rate)) / 1_000_000.0, 6)
        if (cold_penalty_eligible and cache_read_tokens == 0 and input_tokens >= _cache_min_floor(model))
        else 0.0
    )
    return _TurnCost(
        cost,
        savings,
        tier,
        actual_in,
        uncached_in,
        penalty,
        roi["cache_write_surcharge_usd"],
        roi["projected_2027_write_surcharge_usd"],
    )


def _effective_cache_hit_pct(actual_in_cost: float, uncached_in_cost: float, fallback_pct: float) -> float:
    """Input-cost-weighted cache efficiency: share of the all-uncached input bill avoided by cache reads."""
    if uncached_in_cost > 0:
        return round(max(0.0, (1.0 - (actual_in_cost / uncached_in_cost)) * 100.0), 1)
    return fallback_pct


def _extract_conversation_title(path: Path, max_lines: int = 30, max_chars: int = 44) -> str:
    """Read the first USER_INPUT/USER_EXPLICIT prompt from transcript.jsonl for a readable label."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= max_lines:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    node = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(node, dict):
                    continue
                if node.get("type") not in ("USER_INPUT", "USER_EXPLICIT"):
                    continue
                raw = node.get("content") or node.get("text") or ""
                if isinstance(raw, list):
                    raw = " ".join(str(x.get("text") or "") for x in raw if isinstance(x, dict))
                raw_str = str(raw).lstrip()
                low = raw_str.lower()
                if (
                    raw_str.startswith(("[Message]", "[Notice]"))
                    or low.startswith("<system_message>")
                    or "resuming from a compaction" in low
                    or "sender=" in low[:120]
                ):
                    continue
                m = _USER_REQ_RE.search(raw_str)
                text = " ".join((m.group(1).strip() if m else raw_str).split())
                if not text:
                    continue
                return text[: max_chars - 1].rstrip() + "…" if len(text) > max_chars else text
    except OSError:
        return ""
    return ""


_VALID_CONV_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_PB_TITLE_RE = re.compile(r'\btitle:\s*"((?:[^"\\]|\\.)*)"')
_PB_VIEW_TIME_RE = re.compile(r"\blast_user_view_time:\s*\{\s*seconds:\s*(\d+)(?:\s+nanos:\s*(\d+))?\s*\}")
_PB_FORK_RE = re.compile(r'\b(?:forked_from|parent_conversation_id):\s*"((?:[^"\\]|\\.)*)"')
_FORK_LINEAGE_KEYS = (
    "forked_from",
    "forkedFrom",
    "parent_conversation_id",
    "parentConversationId",
    "fork_parent_id",
    "forkParentId",
    "source_conversation_id",
    "sourceConversationId",
)


def _extract_fork_val(mapping: dict[str, Any], self_conv_id: str = "") -> str:
    """Extract a parent conversation ID from known fork-lineage keys in a mapping."""
    for key in _FORK_LINEAGE_KEYS:
        val = mapping.get(key)
        if isinstance(val, dict):
            val = val.get("conversation_id") or val.get("conversationId") or val.get("id")
        if isinstance(val, str):
            s = val.strip()
            if s and s != self_conv_id:
                return s
    return ""


def _extract_forked_from(
    path: Path,
    root: Path | None = None,
    conversation_id: str = "",
    max_lines: int = 30,
) -> str:
    """Detect parent conversation ID if the transcript header/metadata or annotation records a fork."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= max_lines:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    node = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(node, dict):
                    continue
                found = _extract_fork_val(node, conversation_id)
                if found:
                    return found
                meta = node.get("metadata")
                if isinstance(meta, dict):
                    found = _extract_fork_val(meta, conversation_id)
                    if found:
                        return found
    except OSError:
        pass
    if root is not None and conversation_id and _VALID_CONV_ID_RE.match(conversation_id):
        ann_dir = root / "annotations"
        ann_path = ann_dir / f"{conversation_id}.pbtxt"
        if not ann_dir.is_symlink() and not ann_path.is_symlink() and ann_path.is_file():
            try:
                resolved_root = root.expanduser().resolve()
                resolved_ann_dir = ann_dir.resolve()
                resolved_ann = ann_path.resolve()
                if resolved_ann_dir.is_relative_to(resolved_root) and resolved_ann.is_relative_to(resolved_ann_dir):
                    raw = resolved_ann.read_text(encoding="utf-8", errors="replace")
                    m = _PB_FORK_RE.search(raw)
                    if m and m.group(1):
                        s = m.group(1).replace('\\"', '"').strip()
                        if s and s != conversation_id:
                            return s
            except OSError:
                pass
    return ""


def _read_annotation_pbtxt(root: Path, conversation_id: str) -> tuple[str, float]:
    """Read title and last_user_view_time (epoch seconds) from annotations/<id>.pbtxt if present."""
    if not conversation_id or not _VALID_CONV_ID_RE.match(conversation_id):
        return "", 0.0
    ann_dir = root / "annotations"
    ann_path = ann_dir / f"{conversation_id}.pbtxt"
    if ann_dir.is_symlink() or ann_path.is_symlink() or not ann_path.is_file():
        return "", 0.0
    try:
        resolved_root = root.expanduser().resolve()
        resolved_ann_dir = ann_dir.resolve()
        resolved_ann = ann_path.resolve()
        if not resolved_ann_dir.is_relative_to(resolved_root) or not resolved_ann.is_relative_to(resolved_ann_dir):
            return "", 0.0
    except OSError:
        return "", 0.0
    try:
        raw = resolved_ann.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", 0.0
    title = ""
    tm_match = _PB_TITLE_RE.search(raw)
    if tm_match and tm_match.group(1):
        title = tm_match.group(1).replace('\\"', '"').strip()
    view_ts = 0.0
    vm_match = _PB_VIEW_TIME_RE.search(raw)
    if vm_match and vm_match.group(1):
        try:
            sec = int(vm_match.group(1))
            nanos = int(vm_match.group(2)) if vm_match.group(2) else 0
            if sec > 0:
                view_ts = float(sec) + (nanos / 1_000_000_000.0)
        except ValueError:
            view_ts = 0.0
    return title, view_ts


def _active_session_path() -> Path | None:
    homes = candidate_antigravity_homes()
    for root in homes:
        if root.is_dir():
            return root / "agy_scope_active_session.json"
    return homes[0] / "agy_scope_active_session.json" if homes else None


def record_active_session(
    conversation_id: str | None,
    workspace_path: str | None = None,
    transcript_path: str | None = None,
) -> None:
    """Persist the most recently invoked top-level conversationId (subagents skipped).

    The file keeps legacy top-level keys plus a ``by_workspace`` map so concurrent
    workspaces do not overwrite each other.
    """
    cid = str(conversation_id or "").strip()
    if not cid:
        return
    p = _active_session_path()
    if p is None:
        return
    try:
        if is_subagent_session(transcript_path=transcript_path, conversation_id=cid):
            return
    except Exception:
        pass
    with sl.file_lock(str(p) + ".lock"):
        try:
            now = time.time()
            ws_str = str(workspace_path or "")
            tp_str = str(transcript_path or "")
            prev: dict[str, Any] = {}
            if p.is_file() and not p.is_symlink():
                try:
                    loaded = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        prev = loaded
                except Exception:
                    prev = {}
            if prev:
                prev_entry = prev
                if ws_str and isinstance(prev.get("by_workspace"), dict):
                    prev_entry = prev["by_workspace"].get(ws_str) or {}
                if (
                    isinstance(prev_entry, dict)
                    and prev_entry.get("conversation_id") == cid
                    and str(prev_entry.get("workspace_path") or "") == ws_str
                    and str(prev_entry.get("transcript_path") or "") == tp_str
                    and (now - _safe_float(prev_entry.get("updated_at"))) < 15.0
                    and prev.get("conversation_id") == cid
                ):
                    return
            entry = {
                "conversation_id": cid,
                "workspace_path": ws_str,
                "transcript_path": tp_str,
                "updated_at": now,
            }
            by_ws = prev.get("by_workspace") if isinstance(prev.get("by_workspace"), dict) else {}
            by_ws = dict(by_ws)
            if ws_str:
                by_ws[ws_str] = entry
                if len(by_ws) > 32:
                    oldest = sorted(by_ws, key=lambda k: _safe_float((by_ws[k] or {}).get("updated_at")))
                    for k in oldest[: len(by_ws) - 32]:
                        by_ws.pop(k, None)
            payload = dict(entry)
            payload["by_workspace"] = by_ws
            _atomic_write_json(p, payload, prefix=".cg_active_")
        except OSError:
            pass


_CACHE_LOCK = threading.Lock()
_USER_TS_CACHE: dict[str, tuple[float, int, float]] = {}
_SUBAGENT_CACHE: dict[str, tuple[float, int, bool]] = {}
_CONV_ENTRY_CACHE: dict[str, tuple[int, int, float, float, float, dict[str, Any]]] = {}
_USER_TS_TAIL_STEPS = (256 * 1024, 2 * 1024 * 1024, 16 * 1024 * 1024)


def _node_user_ts(obj: Any) -> float:
    if not isinstance(obj, dict):
        return 0.0
    if obj.get("source") != "USER_EXPLICIT" and obj.get("type") not in ("USER_INPUT", "USER_EXPLICIT"):
        return 0.0
    return parse_timestamp(_node_created_at(obj)) or 0.0


def last_user_step_ts(transcript_path: str | Path) -> float:
    """Newest USER_EXPLICIT/USER_INPUT created_at (epoch seconds), cached by mtime/size, tail-read."""
    try:
        path = Path(transcript_path)
        st = path.stat()
    except OSError:
        return 0.0
    key = str(path)
    with _CACHE_LOCK:
        hit = _USER_TS_CACHE.get(key)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    best = 0.0
    try:
        with path.open("rb") as fh:
            for window in _USER_TS_TAIL_STEPS:
                start = max(0, st.st_size - window)
                fh.seek(start)
                chunk = fh.read(st.st_size - start).decode("utf-8", errors="replace")
                # split on "\n" only: str.splitlines() also breaks on U+0085/U+2028 inside JSON strings.
                lines = chunk.split("\n")
                if start > 0 and lines:
                    lines = lines[1:]  # drop partial first line
                for raw_line in reversed(lines):
                    raw_line = raw_line.strip()
                    if not raw_line or "USER_" not in raw_line:
                        continue
                    try:
                        obj = json.loads(raw_line)
                    except Exception:
                        continue
                    ts = _node_user_ts(obj)
                    if ts > best:
                        best = ts
                if best > 0 or start == 0:
                    break
    except OSError:
        return 0.0
    with _CACHE_LOCK:
        if len(_USER_TS_CACHE) > 4096:
            _USER_TS_CACHE.clear()
        _USER_TS_CACHE[key] = (st.st_mtime, st.st_size, best)
    return best


def _cached_is_subagent(transcript_path: Path, conversation_id: str) -> bool:
    try:
        st = transcript_path.stat()
    except OSError:
        return False
    key = str(transcript_path)
    with _CACHE_LOCK:
        hit = _SUBAGENT_CACHE.get(key)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    try:
        res = is_subagent_session(transcript_path=transcript_path, conversation_id=conversation_id)
    except Exception:
        res = False
    with _CACHE_LOCK:
        if len(_SUBAGENT_CACHE) > 4096:
            _SUBAGENT_CACHE.clear()
        _SUBAGENT_CACHE[key] = (st.st_mtime, st.st_size, res)
    return res


def _read_active_session_file(workspace_path: str | None = None) -> dict[str, Any] | None:
    for root in candidate_antigravity_homes():
        p = root / "agy_scope_active_session.json"
        if p.is_symlink() or not p.is_file():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        ws = str(workspace_path or "")
        by_ws = data.get("by_workspace")
        if ws and isinstance(by_ws, dict):
            entry = by_ws.get(ws)
            if isinstance(entry, dict) and entry.get("conversation_id"):
                return entry
        if data.get("conversation_id"):
            return data
    return None


def get_active_session(workspace_path: str | None = None) -> dict[str, Any] | None:
    """Return the conversation the user most recently typed into (non-subagent).

    Falls back to the hook-written active-session file (keyed by workspace when
    available) if no transcript has a user step.
    """
    try:
        recent = list_recent_conversations(limit=1)
    except Exception:
        recent = []
    if recent and _safe_float(recent[0].get("last_user_ts")) > 0:
        top = recent[0]
        return {
            "conversation_id": top["conversation_id"],
            "workspace_path": str(workspace_path or ""),
            "transcript_path": top.get("transcript_path", ""),
            "updated_at": top["last_user_ts"],
            "source": "user_step",
        }
    return _read_active_session_file(workspace_path)


def list_recent_conversations(limit: int = 15) -> list[dict[str, Any]]:
    """Discover recent local Antigravity conversations ranked by view/active/transcript recency."""
    target_limit = max(1, limit)
    found: list[tuple[float, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    uncached: list[tuple[float, Path, Path, str, str, str, str, str, os.stat_result, float, float, str]] = []
    for root in candidate_antigravity_homes():
        base = root / "brain"
        if base.is_symlink() or not base.is_dir():
            continue
        try:
            resolved_root = root.expanduser().resolve()
            resolved_base = base.resolve()
            if not resolved_base.is_relative_to(resolved_root):
                continue
            resolved_base_str = str(resolved_base)
            conv_dir_str = str(resolved_root / "conversations")
            ann_dir_str = str(resolved_root / "annotations")
            with os.scandir(resolved_base_str) as it:
                for entry in it:
                    name = entry.name
                    if not _VALID_CONV_ID_RE.match(name) or name in seen_ids:
                        continue
                    try:
                        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    entry_path = entry.path
                    sg_dir_str = f"{entry_path}{os.sep}.system_generated"
                    logs_dir_str = f"{sg_dir_str}{os.sep}logs"
                    tpath_str = f"{logs_dir_str}{os.sep}transcript.jsonl"
                    try:
                        st = os.stat(tpath_str, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode) or st.st_size == 0:
                        continue
                    pb_mtime = 0.0
                    try:
                        pb_st = os.stat(f"{conv_dir_str}{os.sep}{name}.pb", follow_symlinks=False)
                        if stat.S_ISREG(pb_st.st_mode):
                            pb_mtime = pb_st.st_mtime
                    except OSError:
                        pb_mtime = 0.0
                    ann_mtime = 0.0
                    try:
                        ann_st = os.stat(f"{ann_dir_str}{os.sep}{name}.pbtxt", follow_symlinks=False)
                        if stat.S_ISREG(ann_st.st_mode):
                            ann_mtime = ann_st.st_mtime
                    except OSError:
                        ann_mtime = 0.0
                    cache_key = f"{resolved_base_str}:{name}"
                    with _CACHE_LOCK:
                        cached_entry = _CONV_ENTRY_CACHE.get(cache_key)
                    if (
                        cached_entry is not None
                        and cached_entry[0] == st.st_mtime_ns
                        and cached_entry[1] == st.st_size
                        and cached_entry[2] == pb_mtime
                        and cached_entry[3] == ann_mtime
                    ):
                        seen_ids.add(name)
                        found.append((cached_entry[4], cached_entry[5]))
                        continue
                    seen_ids.add(name)
                    upper_ts = max(st.st_mtime, pb_mtime, ann_mtime)
                    uncached.append(
                        (
                            upper_ts,
                            root,
                            resolved_base,
                            name,
                            sg_dir_str,
                            logs_dir_str,
                            tpath_str,
                            cache_key,
                            st,
                            pb_mtime,
                            ann_mtime,
                            resolved_base_str,
                        )
                    )
        except OSError:
            continue
    if uncached:
        uncached.sort(key=lambda item: item[0], reverse=True)
        min_inspect = max(target_limit * 4, 60)
        non_sub_count = sum(1 for _, item in found if not item.get("is_subagent"))
        inspected = 0
        for (
            upper_ts,
            root,
            resolved_base,
            name,
            sg_dir_str,
            logs_dir_str,
            tpath_str,
            cache_key,
            st,
            pb_mtime,
            ann_mtime,
            _resolved_base_str,
        ) in uncached:
            if inspected >= min_inspect and non_sub_count >= target_limit:
                break
            inspected += 1
            try:
                if os.path.islink(sg_dir_str) or os.path.islink(logs_dir_str):
                    continue
                resolved_tp = Path(tpath_str).resolve()
                if not resolved_tp.is_relative_to(resolved_base):
                    continue
            except OSError:
                continue
            ann_title, last_viewed_ts = _read_annotation_pbtxt(root, name)
            is_sub = _cached_is_subagent(resolved_tp, name)
            user_ts = 0.0 if is_sub else last_user_step_ts(resolved_tp)
            if is_sub:
                effective_ts = min(st.st_mtime, 1.0)  # subagents sink below real conversations
            elif user_ts > 0:
                effective_ts = max(user_ts, last_viewed_ts)
            else:
                effective_ts = max(st.st_mtime, last_viewed_ts, pb_mtime)
            if not is_sub:
                non_sub_count += 1
            item_dict = {
                "conversation_id": name,
                "title": ann_title or _extract_conversation_title(resolved_tp),
                "mtime": st.st_mtime,
                "last_viewed_ts": last_viewed_ts,
                "effective_ts": effective_ts,
                "last_user_ts": user_ts,
                "is_subagent": is_sub,
                "size_bytes": st.st_size,
                "transcript_path": str(resolved_tp),
            }
            with _CACHE_LOCK:
                if len(_CONV_ENTRY_CACHE) > 4096:
                    _CONV_ENTRY_CACHE.clear()
                _CONV_ENTRY_CACHE[cache_key] = (
                    st.st_mtime_ns,
                    st.st_size,
                    pb_mtime,
                    ann_mtime,
                    effective_ts,
                    item_dict,
                )
            found.append((effective_ts, item_dict))
    found.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in found[:target_limit]]


def find_transcript_path(
    conversation_id: str | None = None,
    transcript_path: str | None = None,
    *,
    auto_discover: bool = False,
) -> Path | None:
    """Resolve transcript.jsonl from an explicit path or conversation_id."""
    if transcript_path:
        tstr = str(transcript_path)
        if "\x00" in tstr:
            return None
        raw_p = Path(os.path.expanduser(tstr))
        if raw_p.is_symlink():
            return None
        try:
            p = raw_p.resolve()
        except OSError:
            return None
        if not p.is_symlink() and p.is_file():
            return p
    if not conversation_id:
        if auto_discover:
            recent = list_recent_conversations(limit=1)
            if recent:
                return Path(recent[0]["transcript_path"])
        return None
    if not isinstance(conversation_id, str) or not _VALID_CONV_ID_RE.match(conversation_id):
        return None
    for root in candidate_antigravity_homes():
        brain_dir = root / "brain"
        conv_dir = brain_dir / conversation_id
        sg_dir = conv_dir / ".system_generated"
        logs_dir = sg_dir / "logs"
        candidate = logs_dir / "transcript.jsonl"
        if (
            brain_dir.is_symlink()
            or conv_dir.is_symlink()
            or sg_dir.is_symlink()
            or logs_dir.is_symlink()
            or candidate.is_symlink()
            or not candidate.is_file()
        ):
            continue
        try:
            resolved_brain = brain_dir.resolve()
            resolved_cand = candidate.resolve()
            if resolved_cand.name == "transcript.jsonl" and resolved_cand.is_relative_to(resolved_brain):
                return resolved_cand
        except OSError:
            continue
    return None


def iter_jsonl_backward(
    path: Path,
    *,
    initial_bytes: int = INITIAL_CHUNK_BYTES,
    max_bytes: int = MAX_CHUNK_BYTES,
    max_carry_bytes: int = MAX_CARRY_BYTES,
    stats: dict[str, int] | None = None,
    line_filter: Callable[[bytes], bool] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield JSONL dicts from EOF backward in bounded chunks.

    Lines that are not valid JSON are skipped; if ``stats`` is given they are counted under
    ``stats["malformed"]`` so callers can tell a drifted transcript format from a clean one.
    ``line_filter`` (raw bytes -> bool) skips lines before JSON decoding, for cheap targeted scans.
    """
    if path.is_symlink() or not path.is_file():
        return
    file_size = path.stat().st_size
    if file_size == 0:
        return

    with path.open("rb") as fh:
        end = file_size
        chunk_size = initial_bytes
        carry = b""

        while end > 0:
            start = max(0, end - chunk_size)
            fh.seek(start)
            buf = fh.read(end - start) + carry
            lines = buf.split(b"\n")
            if start > 0:
                carry = lines[0]
                if len(carry) > max_carry_bytes:
                    carry = b""
                lines = lines[1:]
            else:
                carry = b""

            for raw_line in reversed(lines):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                if line_filter is not None and not line_filter(stripped):
                    continue
                try:
                    parsed = json.loads(stripped.decode("utf-8", errors="replace"))
                except (ValueError, RecursionError):
                    if stats is not None:
                        stats["malformed"] = stats.get("malformed", 0) + 1
                    continue
                if isinstance(parsed, dict):
                    yield parsed

            end = start
            chunk_size = min(chunk_size * 2, max_bytes)


def _node_created_at(node: dict[str, Any]) -> Any:
    """Return created_at or createdAt timestamp string from a transcript node."""
    return node.get("created_at") or node.get("createdAt") or ""


_ISO_FRACTION_RE = re.compile(r"\.(\d+)(?=[+-]\d|$)")


def _normalize_iso_fraction(text: str) -> str:
    """Pad/truncate an ISO fractional-seconds field to 6 digits (Python 3.10 fromisoformat accepts only 3 or 6)."""
    return _ISO_FRACTION_RE.sub(lambda m: "." + (m.group(1) + "000000")[:6], text, count=1)


# Python 3.10's fromisoformat rejects a UTC offset without a colon ('+0530'); 3.11+ accepts it.
_ISO_TZ_NO_COLON_RE = re.compile(r"(?<=\d)([+-]\d\d)(\d\d)$")


def _normalize_iso_offset(text: str) -> str:
    """Rewrite a trailing '+HHMM'/'-HHMM' offset on a timestamp with a time part to '+HH:MM'."""
    if ":" not in text:
        return text
    return _ISO_TZ_NO_COLON_RE.sub(r"\1:\2", text, count=1)


_EPOCH_MS_CUTOFF = 1e11  # numbers above this are epoch milliseconds (1e11 s is year 5138)


def parse_timestamp(value: Any) -> float | None:
    """Parse a transcript/snapshot timestamp to epoch seconds, the one shared parser.

    Accepts ISO-8601 strings (naive values are treated as UTC, not local time), and epoch numbers or
    digit strings in seconds or milliseconds (> 1e11 is read as ms). Returns None when unparseable.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
        except ValueError:
            iso = text[:-1] + "+00:00" if text[-1:] in ("Z", "z") else text
            # Python 3.10's fromisoformat only accepts 3- or 6-digit fractions; normalize to 6
            # (nanosecond stamps like .355633031Z appear in Antigravity message files).
            iso = _normalize_iso_offset(_normalize_iso_fraction(iso))
            try:
                dt = datetime.fromisoformat(iso)
            except ValueError:
                return None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
    else:
        return None
    if not math.isfinite(num) or num <= 0:
        return None
    return num / 1000.0 if num > _EPOCH_MS_CUTOFF else num


def _parse_iso_ts(value: Any) -> float | None:
    """Backward-compatible alias of parse_timestamp."""
    return parse_timestamp(value)


def _models_match(ui_model: str, routed_model: str) -> bool:
    """Compare UI-selected model name against routed PLANNER_RESPONSE model id."""
    u = re.sub(r"[^a-z0-9.]+", "-", ui_model.lower()).strip("-")
    r = re.sub(r"[^a-z0-9.]+", "-", routed_model.lower()).strip("-")
    if not u or not r:
        return True
    if u == r:
        return True
    u_base, u_effort = pc.split_effort_suffix(u)
    r_base, r_effort = pc.split_effort_suffix(r)
    if not u_effort or not r_effort:
        return u_base == r_base
    return False


def _classify_model_switch(prev_model: str, cur_model: str) -> str:
    """Classify a mid-session model change as tiered_backend, effort, orchestrator_handoff, or model_family."""
    p_base = pc.split_effort_suffix(prev_model.lower())[0]
    c_base = pc.split_effort_suffix(cur_model.lower())[0]
    if p_base.removesuffix("-tiered") == c_base.removesuffix("-tiered") and (
        p_base.endswith("-tiered") != c_base.endswith("-tiered")
        or prev_model.removesuffix("-tiered") == cur_model.removesuffix("-tiered")
    ):
        return "tiered_backend"
    if p_base == c_base:
        return "effort"
    p_is_planner = any(k in p_base for k in ("carbon", "neon", "opus"))
    c_is_planner = any(k in c_base for k in ("carbon", "neon", "opus"))
    p_is_exec = any(k in p_base for k in ("hydrogen", "sonnet"))
    c_is_exec = any(k in c_base for k in ("hydrogen", "sonnet"))
    opus_neon = ("opus" in p_base and "neon" in c_base) or ("neon" in p_base and "opus" in c_base)
    if (p_is_planner and c_is_exec) or (p_is_exec and c_is_planner) or opus_neon:
        return "orchestrator_handoff"
    return "model_family"


def _extract_turn_payload_chips(node: dict[str, Any]) -> list[str]:
    """Extract compact tool/media payload chips for a planner node (capped at 4)."""
    chips: list[str] = []
    _, nimages = _node_text_and_images(node)
    if nimages > 0:
        chips.append(f"{nimages} image{'s' if nimages > 1 else ''}")

    calls = node.get("toolCalls") or node.get("tool_calls") or []
    if isinstance(calls, list):
        seen_names: set[str] = set()
        for tc in calls:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or tc.get("toolName") or "").strip()
            if not name:
                fn = tc.get("function")
                if isinstance(fn, dict):
                    name = str(fn.get("name") or "").strip()
            if not name:
                continue
            payload_bytes = 0
            for k in ("result", "output", "response", "arguments", "args"):
                val = tc.get(k)
                if isinstance(val, str):
                    payload_bytes += len(val.encode("utf-8", errors="ignore"))
                elif isinstance(val, (dict, list)):
                    try:
                        payload_bytes += len(json.dumps(val, ensure_ascii=False))
                    except Exception:
                        pass
            if payload_bytes >= 8192:
                kb = max(1, round(payload_bytes / 1024))
                label = f"{name} {kb} KB"
            else:
                if name in seen_names:
                    continue
                label = name
            seen_names.add(name)
            chips.append(label)
            if len(chips) >= 4:
                break
    return chips[:4]


def _fullness_tier(total_context: int, effective_ceiling: int, getting_heavy: int) -> str:
    """Return plain-English context fullness tier."""
    ceil = max(1, effective_ceiling)
    if total_context > ceil:
        return "Past window"
    if total_context >= int(ceil * 0.85):
        return "Nearly full"
    if total_context >= getting_heavy:
        return "Getting close to compact"
    if total_context >= int(ceil * 0.45):
        return "Past halfway"
    return "Plenty of room"


def _estimate_replies_left(recent_turns: list[dict[str, Any]], headroom_tokens: int) -> int | None:
    """Estimate remaining replies before ceiling using median recent positive turn deltas."""
    if headroom_tokens <= 0:
        return 0
    pos_deltas = [
        int(t["delta_tokens"])
        for t in recent_turns[-8:]
        if isinstance(t.get("delta_tokens"), (int, float)) and 500 <= int(t["delta_tokens"]) <= 120_000
    ]
    if len(pos_deltas) >= 2:
        s = sorted(pos_deltas)
        mid = len(s) // 2
        step = s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) // 2
    elif pos_deltas:
        step = pos_deltas[0]
    else:
        step = 15_000
    return max(0, round(headroom_tokens / max(1000, step)))


def _compute_why_changed(
    recent_turns: list[dict[str, Any]],
    *,
    latest_model_switch: dict[str, Any] | None,
    gap_threshold: float,
) -> dict[str, str] | None:
    """Return a concise event-driven explanation only when the latest turn had a notable shift."""
    if not recent_turns:
        return None
    latest = recent_turns[-1]
    prev = recent_turns[-2] if len(recent_turns) >= 2 else None
    delta = int(latest.get("delta_tokens") or 0)
    chips = latest.get("payload_chips") or []
    gap = latest.get("gap_seconds")
    prev_cached = int(prev.get("cache_read_tokens") or 0) if prev else 0
    cur_cached = int(latest.get("cache_read_tokens") or 0)

    if prev and delta <= -25_000 and int(prev.get("total_context_tokens") or 0) >= 40_000:
        pre_k = round(int(prev["total_context_tokens"]) / 1000, 1)
        post_k = round(int(latest.get("total_context_tokens") or 0) / 1000, 1)
        return {
            "kind": "compact",
            "title": "Why it changed: Chat compacted earlier steps",
            "detail": f"Compaction summarized older turns ({pre_k}k -> {post_k}k) to free context headroom.",
        }
    if latest.get("model_switched") and latest_model_switch:
        to_model = latest_model_switch.get("to") or latest.get("model") or "new model"
        if latest_model_switch.get("plan_execute_split_wipe"):
            rebilled = _safe_int(
                latest_model_switch.get("rebilled_tokens"),
                int(latest.get("input_tokens") or 0),
            )
            return {
                "kind": "plan_execute_split_wipe",
                "title": f"Why it changed: Plan/Execute split-model KV-cache wipe ({to_model})",
                "detail": (
                    f"Switched from {latest_model_switch.get('from', 'previous')} after plan-mode transition, "
                    f"re-billing {rebilled:,} uncached tokens. Use the same model for Executor to preserve KV cache."
                ),
            }
        warmth = "cold cache reset" if latest_model_switch.get("cache_reset") else "warm cache preserved"
        return {
            "kind": "model_switch",
            "title": f"Why it changed: Switched to {to_model}",
            "detail": f"Model switched from {latest_model_switch.get('from', 'previous')} ({warmth}).",
        }
    if latest.get("durable_ssd_hit") and cur_cached > 0:
        away_str = f"{int(round(gap / 60))} min" if gap and gap >= 90 else f"{int(round(gap or 0))}s"
        return {
            "kind": "durable_ssd_hit",
            "title": "Why it changed: Warm SSD cache restore",
            "detail": (
                f"After a {away_str} gap (>{DEFAULT_CACHE_TTL_CLIFF_S}s RAM KV-cache cliff), Gemini 4 restored "
                f"{cur_cached:,} tokens from 12h Durable SSD cache."
            ),
        }
    if cur_cached == 0 and prev_cached >= 10_000:
        if gap is not None and float(gap) >= gap_threshold:
            away_str = f"{int(round(gap / 60))} min" if gap >= 90 else f"{int(round(gap))}s"
            return {
                "kind": "cooldown",
                "title": "Why it changed: Fast memory cooled down",
                "detail": f"You stepped away for {away_str}, so your chat memory cooled down and had to be reloaded.",
            }
        return {
            "kind": "cache_reset",
            "title": "Why it changed: Cache prefix reset",
            "detail": "Prompt cache dropped to 0 on this turn; check for prefix mutation or server cache eviction.",
        }
    if delta >= 12_000:
        delta_k = round(delta / 1000, 1)
        img_chip = next((c for c in chips if "image" in c), None)
        kb_chip = next((c for c in chips if "KB" in c), None)
        if img_chip:
            return {
                "kind": "spike",
                "title": f"Why it changed: Added {img_chip}",
                "detail": f"Visual input added +{delta_k}k to chat space on this reply.",
            }
        if kb_chip:
            return {
                "kind": "spike",
                "title": f"Why it changed: Heavy tool payload ({kb_chip})",
                "detail": f"Large tool output added +{delta_k}k to chat space on this reply.",
            }
        return {
            "kind": "spike",
            "title": f"Why it changed: Large turn (+{delta_k}k)",
            "detail": f"Context grew by +{delta_k}k tokens on this reply.",
        }
    return None


def _tool_arg_str(value: Any) -> str:
    """A tool-call argument as plain text.

    Antigravity transcripts store every string argument JSON-encoded (``"Path": "\\"/a/b.py\\""``), so a
    raw ``str()`` keeps the quote characters. Decode a JSON string literal when present, else strip.
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            decoded = json.loads(text)
        except ValueError:
            decoded = text[1:-1]
        if isinstance(decoded, str):
            text = decoded.strip()
    return text


def _tool_signature(node: dict[str, Any]) -> str | None:
    calls = node.get("tool_calls") or node.get("toolCalls")
    if not isinstance(calls, list) or not calls:
        return None
    parts: list[str] = []
    for c in calls:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or c.get("toolName") or "")
        args = c.get("arguments") or c.get("args") or {}
        try:
            serialized = json.dumps(args, sort_keys=True, ensure_ascii=True)
        except (TypeError, ValueError):
            serialized = str(args)
        import hashlib  # noqa: PLC0415 - lazy (hook startup cost)

        args_key = hashlib.sha256(serialized.encode("utf-8", errors="ignore")).hexdigest()[:16]
        parts.append(f"{name}:{args_key}")
    return "|".join(parts) if parts else None


_CMD_EXIT_CODE_RE = re.compile(r"Command exited with code (\d+)", re.IGNORECASE)
_RATE_LIMIT_429_RE = re.compile(r"(?:HTTP\s*429|RESOURCE_EXHAUSTED|Resource has been exhausted)", re.IGNORECASE)


def is_rate_limit_error(text: str) -> bool:
    """Return True when tool/error text indicates an HTTP 429 / RESOURCE_EXHAUSTED quota or rate limit."""
    return bool(text and _RATE_LIMIT_429_RE.search(text))


def _is_tool_failure_node(node: dict[str, Any], ntext: str) -> bool:
    """Return True when a tool-result node represents a failed tool execution."""
    if bool(node.get("is_error")):
        return True
    status = str(node.get("status") or "").strip().upper()
    if status in ("ERROR", "FAILED", "FAILURE"):
        return True
    if "encountered error in step execution:" in ntext.lower():
        return True
    m = _CMD_EXIT_CODE_RE.search(ntext)
    if m:
        try:
            if int(m.group(1)) != 0:
                return True
        except ValueError:
            pass
    return False


_IMAGE_MARKER_RE = re.compile(r"\[Attachment:\s*image/[^\]\r\n]+\]", re.IGNORECASE)

_SYS_TAG_BUCKETS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"<user_rules>[\s\S]*?</user_rules>", re.IGNORECASE), "system_rules"),
    (re.compile(r"<mcp_servers>[\s\S]*?</mcp_servers>", re.IGNORECASE), "mcp_tools"),
    (re.compile(r"<skills>[\s\S]*?</skills>", re.IGNORECASE), "skills"),
    (re.compile(r"<USER_REQUEST>[\s\S]*?</USER_REQUEST>", re.IGNORECASE), "user_messages"),
)


def _classify_user_system_chars(ntext: str, ntype: str) -> dict[str, int]:
    """Split user/system node text across system_rules, mcp_tools, skills, and user_messages."""
    counts = {"system_rules": 0, "mcp_tools": 0, "skills": 0, "user_messages": 0}
    if not ntext:
        return counts
    matched_len = 0
    for pat, bucket in _SYS_TAG_BUCKETS:
        for m in pat.finditer(ntext):
            seg_len = len(m.group(0))
            counts[bucket] += seg_len
            matched_len += seg_len
    rem = max(0, len(ntext) - matched_len)
    if rem > 0:
        low = ntext.lower()
        if any(k in low for k in ("<rule[", "gemini.md", "agents.md", "<identity>", "<guidelines>")):
            counts["system_rules"] += rem
        elif "available skills:" in low or "skill.md" in low:
            counts["skills"] += rem
        elif "mcp_" in low or "mcp server" in low:
            counts["mcp_tools"] += rem
        elif ntype in ("USER_INPUT", "USER_EXPLICIT"):
            counts["user_messages"] += rem
        else:
            counts["system_rules"] += rem
    return counts


def _extract_mcp_server_tokens(ntext: str) -> dict[str, int]:
    """Estimate per-MCP-server token footprint from <mcp_servers> blocks."""
    out: dict[str, int] = {}
    for block in re.findall(r"<mcp_servers>([\s\S]*?)</mcp_servers>", ntext, re.IGNORECASE):
        cur_name: str | None = None
        cur_chars = 0
        for line in block.splitlines():
            if line.startswith("# "):
                if cur_name and cur_chars > 0:
                    out[cur_name] = out.get(cur_name, 0) + max(1, cur_chars // 4)
                cur_name = line[2:].strip()
                cur_chars = len(line) + 1
            elif cur_name:
                cur_chars += len(line) + 1
        if cur_name and cur_chars > 0:
            out[cur_name] = out.get(cur_name, 0) + max(1, cur_chars // 4)
    return out


_DYNAMIC_PREFIX_RE = re.compile(
    r"(\b20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)",
    re.IGNORECASE,
)


def _extract_ui_model(node: dict[str, Any]) -> str:
    """Extract UI-selected model from USER_SETTINGS_CHANGE or metadata fields if present."""
    for key in ("model", "selected_model", "selectedModel", "new_model", "newModel"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for container_key in ("settings", "user_settings", "userSettings", "value", "payload"):
        sub = node.get(container_key)
        if isinstance(sub, dict):
            for key in ("model", "selected_model", "selectedModel", "new_model", "newModel"):
                val = sub.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return ""


_PLAN_MODE_TOOL_NAMES = frozenset({"enter_plan_mode", "exit_plan_mode"})
COLD_RESUME_IDLE_S = 300.0
COLD_RESUME_MIN_TOKENS = 200_000
INLINE_MEDIA_BLOAT_BYTES = 4 * 1024 * 1024  # 4 MiB
_DATA_URI_B64_RE = re.compile(r"data:[a-zA-Z0-9.+/-]+;base64,([A-Za-z0-9+/=]+)")


def _node_text_and_media(node: dict[str, Any]) -> tuple[str, int, int, int]:
    """Extract concatenated text, image attachment count, inline media block count, and inline media bytes."""
    texts: list[str] = []
    images = 0
    inline_media_count = 0
    inline_media_bytes = 0

    def _walk(val: Any, *, inside_image: bool = False) -> None:
        nonlocal images, inline_media_count, inline_media_bytes
        if isinstance(val, str):
            texts.append(val)
            if not inside_image:
                images += len(_IMAGE_MARKER_RE.findall(val))
            if ";base64," in val and "data:" in val:
                for m in _DATA_URI_B64_RE.finditer(val):
                    inline_media_count += 1
                    inline_media_bytes += len(m.group(1))
        elif isinstance(val, list):
            for item in val:
                _walk(item, inside_image=inside_image)
        elif isinstance(val, dict):
            ptype = str(val.get("type") or "").lower()
            mime = str(val.get("mime_type") or val.get("mimeType") or "").lower()
            is_img = ptype in ("image", "image_url") or "inline_data" in val or "inlineData" in val or mime.startswith("image/")
            if is_img:
                images += 1
            inline_obj = val.get("inline_data") if "inline_data" in val else val.get("inlineData")
            if isinstance(inline_obj, dict):
                data_str = inline_obj.get("data") or inline_obj.get("bytes") or inline_obj.get("base64")
                if isinstance(data_str, str) and data_str:
                    inline_media_count += 1
                    inline_media_bytes += len(data_str)
            elif isinstance(inline_obj, str) and inline_obj:
                inline_media_count += 1
                inline_media_bytes += len(inline_obj)
            else:
                src = val.get("source")
                img_url = val.get("image_url") if "image_url" in val else val.get("imageUrl")
                url_str = img_url.get("url") if isinstance(img_url, dict) else (img_url if isinstance(img_url, str) else "")
                if isinstance(src, dict) and isinstance(src.get("data"), str) and src.get("data"):
                    inline_media_count += 1
                    inline_media_bytes += len(src["data"])
                elif isinstance(url_str, str) and ";base64," in url_str:
                    b64_part = url_str.split(";base64,", 1)[1]
                    if b64_part:
                        inline_media_count += 1
                        inline_media_bytes += len(b64_part)
                elif ptype in ("image", "image_url", "media", "audio", "video", "document") or mime.startswith(
                    ("image/", "audio/", "video/", "application/pdf")
                ):
                    data_str = val.get("data") or val.get("base64") or val.get("bytes")
                    if isinstance(data_str, str) and data_str:
                        inline_media_count += 1
                        inline_media_bytes += len(data_str)
            for key in ("text", "content", "systemMessage", "message", "parts"):
                if key in val and val[key] is not None:
                    _walk(val[key], inside_image=inside_image or is_img)

    if "inline_data" in node or "inlineData" in node:
        _walk({"inline_data": node.get("inline_data") if "inline_data" in node else node.get("inlineData")})
    for top_key in ("content", "text", "systemMessage", "parts", "message", "attachments", "media"):
        if top_key in node and node[top_key] is not None:
            _walk(node[top_key])
    return "\n".join(texts), images, inline_media_count, inline_media_bytes


def _node_text_and_images(node: dict[str, Any]) -> tuple[str, int]:
    """Extract concatenated text and count image attachment parts in a transcript node."""
    text, images, _, _ = _node_text_and_media(node)
    return text, images


_TAIL_FINGERPRINT_BYTES = 4096


def _tail_fingerprint(path: Path, offset: int) -> str:
    """sha256 of the (up to) 4KB ending at offset; detects a transcript rewritten under a saved offset."""
    if offset <= 0:
        return ""
    try:
        with path.open("rb") as fh:
            start = max(0, offset - _TAIL_FINGERPRINT_BYTES)
            fh.seek(start)
            import hashlib  # noqa: PLC0415 - lazy (hook startup cost)

            return hashlib.sha256(fh.read(offset - start)).hexdigest()[:32]
    except OSError:
        return ""


def _scan_transcript_totals_range(
    path: Path,
    start_offset: int = 0,
    seed_totals: dict[str, Any] | None = None,
    fallback_model: str = "",
) -> tuple[dict[str, Any], int]:
    """Scan complete JSONL lines from start_offset, returning (totals, consumed_byte_offset)."""
    seed = seed_totals or {}
    f_cost = float(seed.get("session_cost_usd") or 0.0)
    f_save = float(seed.get("session_savings_usd") or 0.0)
    f_pen = float(seed.get("session_cold_penalty_usd") or 0.0)
    f_inp = int(seed.get("total_inp") or 0)
    f_cached = int(seed.get("total_cached") or 0)
    f_comp = int(seed.get("compaction_count") or 0)
    f_in_cost = float(seed.get("input_cost_usd") or 0.0)
    f_uncached_in_cost = float(seed.get("uncached_input_cost_usd") or 0.0)
    f_turns = int(seed.get("turn_count") or 0)
    # The next planner turn cannot hit cache: session start, or first turn after a compaction.
    cold_skip = bool(seed.get("cold_skip_pending")) if seed_totals else True

    consumed_offset = max(0, int(start_offset))
    with path.open("rb") as fh:
        if consumed_offset > 0:
            fh.seek(consumed_offset)
        while True:
            raw_bytes = fh.readline()
            if not raw_bytes:
                break
            if not raw_bytes.endswith(b"\n"):
                # Leave partial trailing line for the next incremental pass once flushed.
                break
            consumed_offset = fh.tell()
            raw_line = raw_bytes.decode("utf-8", errors="replace")
            if (
                "PLANNER_RESPONSE" not in raw_line
                and "CHECKPOINT" not in raw_line
                and "resuming from a compaction" not in raw_line.lower()
            ):
                continue
            try:
                node = json.loads(raw_line)
            except Exception:
                continue
            if not isinstance(node, dict):
                continue
            ntype = node.get("type")
            if ntype == "CHECKPOINT" or (
                ntype in ("USER_INPUT", "USER_EXPLICIT")
                and "resuming from a compaction" in str(node.get("content") or node.get("text") or "").lower()
            ):
                f_comp += 1
                cold_skip = True
            elif ntype == "PLANNER_RESPONSE" and not _is_unbilled_planner_node(node):
                p_inp = _safe_int(node.get("input_tokens"))
                p_cached = _safe_int(node.get("cache_read_tokens"))
                tcost = _turn_cost(
                    str(node.get("model") or fallback_model or ""),
                    p_inp,
                    p_cached,
                    _safe_int(node.get("output_tokens")),
                    _node_cache_write_tokens(node),
                    cold_penalty_eligible=not cold_skip,
                )
                cold_skip = False
                f_cost += tcost.cost_usd
                f_save += tcost.savings_usd
                f_pen += tcost.cold_penalty_usd
                f_in_cost += tcost.actual_in_cost_usd
                f_uncached_in_cost += tcost.uncached_in_cost_usd
                f_inp += p_inp
                f_cached += p_cached
                f_turns += 1

    return {
        "session_cost_usd": round(f_cost, 6),
        "session_savings_usd": round(f_save, 6),
        "session_cold_penalty_usd": round(f_pen, 6),
        "total_inp": f_inp,
        "total_cached": f_cached,
        "compaction_count": f_comp,
        "input_cost_usd": round(f_in_cost, 6),
        "uncached_input_cost_usd": round(f_uncached_in_cost, 6),
        "turn_count": f_turns,
        "cold_skip_pending": cold_skip,
    }, consumed_offset


def get_latest_context_summary(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_nodes: int = 40,
) -> dict[str, Any]:
    """Fast-path reader for PreToolUse/PostToolUse: returns latest context tokens and ceiling without subagent/quota I/O."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
        auto_discover=False,
    )
    if path is None:
        return {"found": False, "total_context_tokens": 0, "compaction_ceiling": DEFAULT_COMPACTION_CEILING}
    scanned = 0
    for node in iter_jsonl_backward(path):
        scanned += 1
        if node.get("type") == "PLANNER_RESPONSE" and not _is_unbilled_planner_node(node):
            inp = _safe_int(node.get("input_tokens"))
            cached = _safe_int(node.get("cache_read_tokens"))
            model_name = str(node.get("model") or "")
            ceiling, native_limit = _compaction_ceiling_for_model(model_name)
            ceiling, native_limit, _ = _reconcile_context_window(ceiling, native_limit, inp + cached)
            return {
                "found": True,
                "has_planner_data": True,
                "model": model_name,
                "total_context_tokens": inp + cached,
                "compaction_ceiling": ceiling,
                "native_context_limit": native_limit,
            }
        if scanned >= max_nodes:
            break
    return {"found": True, "has_planner_data": False, "total_context_tokens": 0, "compaction_ceiling": DEFAULT_COMPACTION_CEILING}


@_record
class _TurnWalk:
    """Result of the chronological per-turn pass in analyze_transcript."""

    cache_miss_attribution: Any
    chrono_nodes: Any
    consec_sig: Any
    durable_ssd_hits: Any
    idx: Any
    latest_durable_ssd_hit: Any
    latest_model_switch: Any
    latest_tps: Any
    latest_ttft_s: Any
    latest_turn_duration_s: Any
    model_switches: Any
    prefix_invalidation_detail: Any
    prefix_invalidation_detected: Any
    pricing_tier: Any
    recent_sigs: Any
    recent_turns: Any
    roi_edit_turns: Any
    roi_error_turns: Any
    roi_tool_turns: Any
    server_cache_reset_suspected: Any
    session_cold_penalty: Any
    session_cost: Any
    session_savings: Any
    total_actual_in_cost: Any
    total_session_cached: Any
    total_session_inp: Any
    total_uncached_in_cost: Any
    tps_samples: Any
    ttft_samples: Any
    recent_turn_signals: Any = None
    active_forward_progress: bool = False
    session_write_surcharge: float = 0.0
    session_projected_2027_write_surcharge: float = 0.0
    cache_discard_count: int = 0
    rebilled_uncached_tokens: int = 0
    latest_cache_discard: Any = None


def _walk_planner_turns(
    planner_nodes: list[dict[str, Any]],
    *,
    model_name: str,
    gap_threshold: float,
    compaction_seen: bool,
    post_compaction_planner_nodes: list[dict[str, Any]],
    dynamic_prefix_suspected: bool,
    window_starts_session: bool = False,
) -> _TurnWalk:
    """Per-turn cost, cache savings, cold-cache penalty, model switches, TPS, and cache-miss attribution."""
    idx = 0
    chrono_nodes = list(reversed(planner_nodes))
    session_cost = 0.0
    session_savings = 0.0
    session_cold_penalty = 0.0
    session_write_surcharge = 0.0
    session_projected_2027_write_surcharge = 0.0
    total_session_inp = 0
    total_session_cached = 0
    total_actual_in_cost = 0.0
    total_uncached_in_cost = 0.0
    tps_samples: list[float] = []
    ttft_samples: list[float] = []
    latest_turn_duration_s: float | None = None
    latest_tps: float | None = None
    latest_ttft_s: float | None = None
    pricing_tier = _DEFAULT_PRICING[3]
    recent_turns: list[dict[str, Any]] = []
    prev_ts: float | None = None
    prev_sig: str | None = None
    prev_model: str | None = None
    prev_mode: str | None = None
    prev_plan_mode_tool: str | None = None
    prev_cached: int | None = None
    prev_ctx: int | None = None
    consec_sig = 0
    model_switches = 0
    latest_model_switch: dict[str, Any] | None = None
    prefix_invalidation_detected = False
    prefix_invalidation_detail: tuple[int, int] | None = None
    server_cache_reset_suspected = False
    cache_miss_attribution: dict[str, Any] | None = None
    cache_discard_count = 0
    rebilled_uncached_tokens = 0
    latest_cache_discard: dict[str, Any] | None = None
    durable_ssd_hits = 0
    latest_durable_ssd_hit: dict[str, Any] | None = None
    roi_tool_turns = 0
    roi_edit_turns = 0
    roi_error_turns = 0
    recent_sigs: list[str] = []
    recent_turn_signals: list[dict[str, Any]] = []
    first_post_compaction_node = (
        post_compaction_planner_nodes[-1]
        if (compaction_seen and post_compaction_planner_nodes)
        else None
    )
    for idx, pn in enumerate(chrono_nodes, start=1):
        p_inp = _safe_int(pn.get("input_tokens"))
        p_cached = _safe_int(pn.get("cache_read_tokens"))
        p_out = _safe_int(pn.get("output_tokens"))
        p_ctx = p_inp + p_cached
        total_session_inp += p_inp
        total_session_cached += p_cached
        p_hit = round((p_cached / p_ctx) * 100.0, 1) if p_ctx > 0 else 0.0
        p_model = str(pn.get("model") or model_name or "")
        p_floor = _cache_min_floor(p_model)
        is_first_post_compaction = pn is first_post_compaction_node
        p_created_at = str(pn.get("created_at") or pn.get("createdAt") or "")
        tcost = _turn_cost(
            p_model,
            p_inp,
            p_cached,
            p_out,
            _node_cache_write_tokens(pn),
            cold_penalty_eligible=not (is_first_post_compaction or (idx == 1 and window_starts_session)),
            as_of_date=p_created_at or None,
        )
        session_write_surcharge += tcost.write_surcharge_usd
        session_projected_2027_write_surcharge += tcost.projected_2027_write_surcharge_usd
        t_cost, t_save, t_tier, t_penalty = tcost.cost_usd, tcost.savings_usd, tcost.tier, tcost.cold_penalty_usd
        total_actual_in_cost += tcost.actual_in_cost_usd
        total_uncached_in_cost += tcost.uncached_in_cost_usd
        session_cost += t_cost
        session_savings += t_save
        session_cold_penalty += t_penalty
        pricing_tier = t_tier

        t_start = _parse_iso_ts(pn.get("created_at") or pn.get("createdAt"))
        t_end = _parse_iso_ts(pn.get("completed_at") or pn.get("completedAt") or pn.get("updated_at") or pn.get("updatedAt"))
        t_dur: float | None = None
        t_tps: float | None = None
        if t_start is not None and t_end is not None and t_end > t_start:
            t_dur = round(t_end - t_start, 2)
        elif pn.get("duration_ms") is not None:
            try:
                dur_ms = float(pn["duration_ms"])
                if dur_ms > 0:
                    t_dur = round(dur_ms / 1000.0, 2)
            except (TypeError, ValueError):
                pass
        if t_dur is not None and p_out > 0 and t_dur >= 0.05:
            t_tps = round(p_out / t_dur, 1)
            tps_samples.append(t_tps)
        latest_turn_duration_s = t_dur
        latest_tps = t_tps

        t_ttft: float | None = None
        if pn.get("ttft_s") is not None:
            try:
                val = float(pn["ttft_s"])
                if val >= 0:
                    t_ttft = round(val, 3)
            except (TypeError, ValueError):
                pass
        elif pn.get("ttft_ms") is not None:
            try:
                val = float(pn["ttft_ms"])
                if val >= 0:
                    t_ttft = round(val / 1000.0, 3)
            except (TypeError, ValueError):
                pass
        elif pn.get("first_token_at") is not None and t_start is not None:
            t_first = _parse_iso_ts(pn.get("first_token_at"))
            if t_first is not None and t_first >= t_start:
                t_ttft = round(t_first - t_start, 3)
        if t_ttft is not None:
            ttft_samples.append(t_ttft)
        latest_ttft_s = t_ttft

        p_mode = str(pn.get("mode") or pn.get("step_type") or pn.get("phase") or "").strip().lower()
        plan_execute_handoff = bool(
            prev_mode
            and p_mode
            and p_mode != prev_mode
            and ("plan" in prev_mode or "plan" in p_mode)
        )
        cur_plan_mode_tool: str | None = None
        for tc in pn.get("toolCalls") or pn.get("tool_calls") or []:
            if isinstance(tc, dict):
                tc_name = str(tc.get("name") or tc.get("toolName") or "").strip()
                if tc_name in _PLAN_MODE_TOOL_NAMES:
                    cur_plan_mode_tool = tc_name
                    break

        model_switched = bool(prev_model and p_model and p_model != prev_model and p_ctx >= p_floor)
        plan_execute_split_wipe = bool(
            model_switched and p_cached == 0 and (prev_plan_mode_tool or plan_execute_handoff)
        )
        if model_switched:
            model_switches += 1
            latest_model_switch = {
                "from": prev_model,
                "to": p_model,
                "switch_kind": _classify_model_switch(prev_model, p_model),
                "turn": idx,
                "context_tokens": p_ctx,
                "cache_reset": p_cached == 0,
            }
            if plan_execute_split_wipe:
                latest_model_switch["plan_execute_split_wipe"] = True
                latest_model_switch["rebilled_tokens"] = max(0, p_inp)
                if prev_plan_mode_tool:
                    latest_model_switch["plan_mode_tool"] = prev_plan_mode_tool
        if p_model:
            prev_model = p_model

        cur_ts = _parse_iso_ts(pn.get("created_at") or pn.get("createdAt"))
        t_gap: float | None = None
        if cur_ts is not None and prev_ts is not None and cur_ts >= prev_ts:
            t_gap = round(cur_ts - prev_ts, 1)
        prev_ts = cur_ts if cur_ts is not None else prev_ts

        is_ssd_hit = _is_durable_ssd_hit(p_model, p_cached, t_gap)
        if is_ssd_hit:
            durable_ssd_hits += 1
            latest_durable_ssd_hit = {
                "turn": idx,
                "gap_s": t_gap,
                "cache_read_tokens": p_cached,
                "model": p_model,
            }

        if p_mode:
            prev_mode = p_mode
        prev_plan_mode_tool = cur_plan_mode_tool

        if (
            not is_first_post_compaction
            and prev_cached is not None
            and prev_cached >= p_floor
            and (
                p_cached == 0
                or (p_cached < prev_cached * 0.5 and not _preserves_high_cache_read(p_cached, p_ctx, p_floor))
            )
            and (t_gap is None or t_gap < gap_threshold)
            and not model_switched
            and (prev_ctx is None or p_ctx >= prev_ctx * 0.8)
        ):
            prefix_invalidation_detected = True
            prefix_invalidation_detail = (prev_cached, p_cached)
            is_server_reset = (
                p_cached == 0
                and t_gap is not None
                and t_gap < 15.0
                and prev_ctx is not None
                and p_ctx >= prev_ctx
                and not dynamic_prefix_suspected
            )
            server_cache_reset_suspected = is_server_reset
            discard_cause = (
                "plan_execute_handoff"
                if plan_execute_handoff
                else ("server_cache_reset" if is_server_reset else "prefix_mutation")
            )
            cache_discard_count += 1
            rebilled_uncached_tokens += max(0, p_inp)
            latest_cache_discard = {
                "turn": idx,
                "prev_cached": prev_cached,
                "cur_cached": p_cached,
                "rebilled_tokens": max(0, p_inp),
                "gap_s": t_gap,
                "cause": discard_cause,
            }
            cache_miss_attribution = {
                "cause": "plan_execute_handoff" if plan_execute_handoff else "prefix_mutation",
                "subcause": discard_cause,
                "server_cache_reset_suspected": is_server_reset,
                "prev_cached": prev_cached,
                "cur_cached": p_cached,
                "gap_s": t_gap,
                "turn": idx,
            }
        elif p_cached == 0 and p_ctx >= p_floor:
            if model_switched:
                cause = "plan_execute_split_model" if plan_execute_split_wipe else "model_switch"
            elif is_first_post_compaction:
                cause = "compaction"
            elif t_gap is not None and t_gap >= gap_threshold:
                cause = "ttl_expiry"
            elif prev_cached is None or prev_cached == 0:
                cause = "cold_start"
            else:
                cause = "prefix_mutation"
            cache_miss_attribution = {
                "cause": cause,
                "server_cache_reset_suspected": server_cache_reset_suspected,
                "prev_cached": prev_cached or 0,
                "cur_cached": p_cached,
                "gap_s": t_gap,
                "turn": idx,
            }
        elif p_cached > 0:
            prefix_invalidation_detected = False
            prefix_invalidation_detail = None
            server_cache_reset_suspected = False
        delta_tokens = (p_ctx - prev_ctx) if prev_ctx is not None else p_ctx
        payload_chips = _extract_turn_payload_chips(pn)
        prev_cached = p_cached
        prev_ctx = p_ctx

        sig = _tool_signature(pn)
        if sig and sig.split(":", 1)[0] in _WAIT_TOOL_NAMES:
            # Waiting on background work is not thrashing; ignore for ROI/loop signatures.
            sig = ""
        sig_is_edit = False
        sig_is_error = False
        if sig:
            roi_tool_turns += 1
            recent_sigs.append(sig)
            if len(recent_sigs) > 8:
                recent_sigs.pop(0)
            sig_base = sig.split(":", 1)[0]
            if sig_base in _EDIT_TOOL_NAMES:
                roi_edit_turns += 1
                sig_is_edit = True
            if _is_tool_failure_node(pn, str(pn.get("text") or "")):
                roi_error_turns += 1
                sig_is_error = True
        recent_turn_signals.append(
            {
                "sig": sig,
                "sig_base": sig.split(":", 1)[0] if sig else "",
                "is_edit": sig_is_edit,
                "is_error": sig_is_error,
                "output_tokens": p_out,
            }
        )
        if len(recent_turn_signals) > 10:
            recent_turn_signals.pop(0)
        if sig and sig == prev_sig:
            consec_sig += 1
        else:
            consec_sig = 1 if sig else 0
            prev_sig = sig

        if consec_sig >= 4:
            status, status_rank = "Loop", 4
        elif p_cached == 0 and p_ctx >= _cache_min_floor(p_model):
            status, status_rank = "Cache Miss", 3
        elif is_ssd_hit:
            status, status_rank = "Healthy", 1
        elif t_gap is not None and t_gap >= gap_threshold and p_ctx >= 30000:
            status, status_rank = "TTL Risk", 2
        else:
            status, status_rank = "Healthy", 1

        recent_turns.append(
            {
                "turn": idx,
                "created_at": pn.get("created_at") or "",
                "model": p_model,
                "model_switched": model_switched,
                "total_context_tokens": p_ctx,
                "input_tokens": p_inp,
                "cache_read_tokens": p_cached,
                "output_tokens": p_out,
                "cache_hit_pct": p_hit,
                "gap_seconds": t_gap,
                "cost_usd": t_cost,
                "cache_savings_usd": t_save,
                "cold_cache_penalty_usd": t_penalty,
                "status": status,
                "status_rank": status_rank,
                "durable_ssd_hit": is_ssd_hit,
                "delta_tokens": delta_tokens,
                "payload_chips": payload_chips,
            }
        )


    tail_signals = recent_turn_signals[-8:]
    unique_edit_targets = {s["sig"] for s in tail_signals if s["is_edit"] and s["sig"]}
    tail_errors = sum(1 for s in tail_signals if s["is_error"])
    active_forward_progress = len(unique_edit_targets) >= 3 and tail_errors <= 1

    return _TurnWalk(
        cache_miss_attribution=cache_miss_attribution,
        chrono_nodes=chrono_nodes,
        consec_sig=consec_sig,
        durable_ssd_hits=durable_ssd_hits,
        idx=idx,
        latest_durable_ssd_hit=latest_durable_ssd_hit,
        latest_model_switch=latest_model_switch,
        latest_tps=latest_tps,
        latest_ttft_s=latest_ttft_s,
        latest_turn_duration_s=latest_turn_duration_s,
        model_switches=model_switches,
        prefix_invalidation_detail=prefix_invalidation_detail,
        prefix_invalidation_detected=prefix_invalidation_detected,
        pricing_tier=pricing_tier,
        recent_sigs=recent_sigs,
        recent_turns=recent_turns,
        roi_edit_turns=roi_edit_turns,
        roi_error_turns=roi_error_turns,
        roi_tool_turns=roi_tool_turns,
        server_cache_reset_suspected=server_cache_reset_suspected,
        session_cold_penalty=session_cold_penalty,
        session_cost=session_cost,
        session_savings=session_savings,
        total_actual_in_cost=total_actual_in_cost,
        total_session_cached=total_session_cached,
        total_session_inp=total_session_inp,
        total_uncached_in_cost=total_uncached_in_cost,
        tps_samples=tps_samples,
        ttft_samples=ttft_samples,
        recent_turn_signals=recent_turn_signals,
        active_forward_progress=active_forward_progress,
        session_write_surcharge=session_write_surcharge,
        session_projected_2027_write_surcharge=session_projected_2027_write_surcharge,
        cache_discard_count=cache_discard_count,
        rebilled_uncached_tokens=rebilled_uncached_tokens,
        latest_cache_discard=latest_cache_discard,
    )


@_record
class _AgenticPatterns:
    """Result of _classify_agentic_patterns."""

    anomalies: Any
    concurrent_subagents: Any
    model_tiering_advisory: Any
    orchestration_pattern: Any
    swarm_pingpong: Any


_PINGPONG_MAX_SINGLE_STEP_SHARE = 0.6


def _is_pingpong_miss_turn(turn: dict[str, Any]) -> bool:
    """A turn that mostly missed cache: more uncached than cached input, at a non-trivial size."""
    inp = _safe_int(turn.get("input_tokens"))
    return inp >= 1000 and inp > _safe_int(turn.get("cache_read_tokens"))


def _classify_agentic_patterns(
    scan: _TailScan,
    walk: _TurnWalk,
    *,
    alerts: Any,
    compaction_pending_turn: Any,
    context_breakdown: Any,
    context_rot_alerted: Any,
    effective_error_turns: Any,
    mcp_server_breakdown: Any,
    model_name: Any,
    prefix_invalidation_alerted: Any,
    repeated_streak: Any,
    repeated_tool: Any,
    session_cost: Any,
    subagent_rollup: Any,
    t_level: Any,
    thrashing_detected: Any,
    total_context: Any,
    gap_threshold: float | None = None,
) -> _AgenticPatterns:
    """Agentic pattern classification and guardrails: anomalies, orchestration pattern, tiering advisory."""
    anomalies: list[str] = []
    if prefix_invalidation_alerted:
        anomalies.append("prefix_mutation")
    if context_rot_alerted:
        anomalies.append("context_rot")
    if not compaction_pending_turn and thrashing_detected and (
        repeated_streak >= 4 or len(walk.recent_sigs) >= 4 or effective_error_turns >= 2
    ):
        anomalies.append("tool_thrashing")
        if repeated_streak < 4:
            tool_label = f"'{repeated_tool}'" if repeated_tool else "tool"
            alerts.append(
                f"Tool thrashing: repeated {tool_label} calls across {walk.roi_tool_turns} recent tool turns "
                f"(edits: {walk.roi_edit_turns}, errors: {effective_error_turns}). Stop cycling, inspect root cause, or call prepare_clean_handoff."
            )
    if not compaction_pending_turn and scan.react_error_streak >= 3:
        anomalies.append("react_cascade")
        alerts.append(
            f"ReAct error cascade: {scan.react_error_streak} consecutive tool failures in recent tail. "
            "Pause, re-read source of truth, or call prepare_clean_handoff."
        )

    active_rollup_subagents = sum(
        1 for s in (subagent_rollup.get("subagents") or []) if _is_colliding_subagent(s)
    )
    concurrent_subagents = max(active_rollup_subagents, scan.invoke_subagent_in_window)
    if concurrent_subagents >= 2:
        anomalies.append("parallel_collision")
        alerts.append(
            f"Parallel collision risk: {concurrent_subagents} concurrent active subagents detected. "
            "Ensure isolated workspaces ('share'/'branch') or disjoint file ownership."
        )

    active_forward_progress = bool(getattr(walk, "active_forward_progress", False))
    runaway_loop_limit = DEFAULT_LOOP_STEPS * 2 if (active_forward_progress and repeated_streak < 3) else DEFAULT_LOOP_STEPS
    in_cycle = bool(
        scan.saw_swarm_tool
        or scan.saw_invoke_subagent
        or scan.subagent_msg_count >= 2
        or scan.steps_since_user >= runaway_loop_limit
        or repeated_streak >= 3
        or _safe_int(subagent_rollup.get("swarm_member_count")) > 0
    )
    swarm_pingpong = False
    if not compaction_pending_turn and in_cycle and len(walk.recent_turns) >= 4:
        tail_turns = walk.recent_turns[-6:]
        gap_thresh_s = float(gap_threshold) if gap_threshold is not None else float(DEFAULT_CACHE_TTL_CLIFF_S)
        ttl_cliff_s = max(float(DEFAULT_CACHE_TTL_CLIFF_S), gap_thresh_s)

        def _is_idle_break_turn(turn: dict[str, Any]) -> bool:
            gap_s = turn.get("gap_seconds")
            if gap_s is None:
                return False
            try:
                gap_val = float(gap_s)
            except (TypeError, ValueError):
                return False
            if gap_val >= ttl_cliff_s:
                return True
            if gap_val >= gap_thresh_s and _safe_int(turn.get("cache_read_tokens")) == 0:
                return True
            return False

        cma = getattr(walk, "cache_miss_attribution", None)
        latest_is_ttl_expiry = isinstance(cma, dict) and cma.get("cause") == "ttl_expiry"
        last_break_idx = -1
        for i, t in enumerate(tail_turns):
            if isinstance(t, dict) and _is_idle_break_turn(t):
                last_break_idx = i
        if latest_is_ttl_expiry:
            last_break_idx = len(tail_turns) - 1
        active_tail = tail_turns[last_break_idx:] if last_break_idx >= 0 else tail_turns

        if len(active_tail) >= 4:
            climb_steps = 0
            max_step = 0
            for idx in range(1, len(active_tail)):
                step = _safe_int(active_tail[idx].get("input_tokens")) - _safe_int(active_tail[idx - 1].get("input_tokens"))
                if step > 0:
                    climb_steps += 1
                    max_step = max(max_step, step)
            net_climb = _safe_int(active_tail[-1].get("input_tokens")) - _safe_int(active_tail[0].get("input_tokens"))
            # A single cache miss (one prefix mutation re-billing the whole prompt) is one jump, not a
            # ping-pong: require the climb to be spread over the cycles, or the misses to repeat.
            repeated_misses = sum(1 for t in active_tail[1:] if _is_pingpong_miss_turn(t)) >= 2
            spread_climb = max_step <= int(net_climb * _PINGPONG_MAX_SINGLE_STEP_SHARE)
            if climb_steps >= 3 and net_climb >= 1000 and (spread_climb or repeated_misses):
                swarm_pingpong = True
                anomalies.append("swarm_pingpong")
                alerts.append(
                    f"Swarm/loop ping-pong: uncached input tokens climbing across repeated cycles "
                    f"(+{net_climb:,} tokens). Pause and synthesize or start a clean handoff."
                )

    if not compaction_pending_turn and walk.recent_turns:
        latest_out = _safe_int(walk.recent_turns[-1].get("output_tokens"))
        prev_outs = sorted(
            _safe_int(t.get("output_tokens"))
            for t in walk.recent_turns[:-1]
            if _safe_int(t.get("output_tokens")) > 0
        )
        median_out = prev_outs[len(prev_outs) // 2] if len(prev_outs) >= 3 else 0
        if latest_out >= 16_000 or (latest_out >= 8_000 and median_out >= 200 and latest_out >= median_out * 4):
            anomalies.append("output_spike")
            vs_note = f" (vs {median_out:,} median)" if median_out >= 200 else ""
            alerts.append(
                f"Output spike: {latest_out:,} output tokens in the last turn{vs_note}. "
                "Verify the response isn't bloated or stuck in verbose generation."
            )

    tail_sigs = (getattr(walk, "recent_turn_signals", None) or [])[-5:]
    if not compaction_pending_turn and len(tail_sigs) >= 3:
        edit_sigs = [s for s in tail_sigs if s.get("is_edit") and s.get("sig")]
        unique_edits = {s["sig"] for s in edit_sigs}
        edit_out = sum(_safe_int(s.get("output_tokens")) for s in edit_sigs)
        no_tool_tail = tail_sigs[-3:]
        no_tool_out = sum(_safe_int(s.get("output_tokens")) for s in no_tool_tail)
        same_target_spin = len(edit_sigs) >= 3 and len(unique_edits) == 1 and edit_out >= 3_000 and repeated_streak < 4
        verbose_no_tool_spin = all(
            not s.get("sig") and _safe_int(s.get("output_tokens")) >= 2_000 for s in no_tool_tail
        ) and no_tool_out >= 7_500
        if same_target_spin or verbose_no_tool_spin:
            spin_turns = len(edit_sigs) if same_target_spin else len(no_tool_tail)
            spin_out = edit_out if same_target_spin else no_tool_out
            anomalies.append("no_progress_spin")
            alerts.append(
                f"Spinning / no-progress rewrites: {spin_turns} recent turns spent {spin_out:,} output tokens "
                "without advancing unique targets. Pause and re-scope or call prepare_clean_handoff."
            )

    if _safe_int(subagent_rollup.get("swarm_member_count")) > 0 or bool(subagent_rollup.get("swarm_title")) or scan.saw_swarm_tool:
        orchestration_pattern = "swarm"
    elif concurrent_subagents >= 2:
        orchestration_pattern = "parallel"
    elif _safe_int(subagent_rollup.get("subagent_count")) >= 1 or scan.saw_invoke_subagent:
        orchestration_pattern = "coordinator"
    elif scan.steps_since_user >= runaway_loop_limit or repeated_streak >= 4 or swarm_pingpong:
        orchestration_pattern = "loop"
    else:
        orchestration_pattern = "single_agent"

    if (
        context_breakdown.get("mcp_tools", 0) >= 8000
        or context_breakdown.get("system_rules", 0) >= 8000
        or len(mcp_server_breakdown) >= 5
    ):
        anomalies.append("tool_bloat")

    low_model = model_name.lower()
    is_medium_or_low = t_level in ("low", "medium") or any(k in low_model for k in ("-low", "-medium"))
    is_heavy_model = (
        t_level in ("high", "xhigh")
        or (any(k in low_model for k in ("carbon", "neon", "opus")) and not is_medium_or_low)
    )
    model_tiering_advisory = ""
    if not compaction_pending_turn and is_heavy_model:
        if (
            orchestration_pattern == "single_agent"
            and len(walk.recent_turns) >= 3
            and total_context < 60000
            and scan.steps_since_user <= 3
        ):
            anomalies.append("over_tiered")
            suggestion = (
                "Consider a lighter model (e.g., Hydrogen/Flash) or Medium thinking for routine edits."
                if t_level in ("high", "xhigh")
                else "Consider a lighter model (e.g., Hydrogen/Flash) for routine edits."
            )
            tier_suffix = f" ({t_level})" if t_level else ""
            model_tiering_advisory = (
                f"Model tiering: {model_name}{tier_suffix} on short single-agent turn ({total_context:,} tokens). "
                f"{suggestion}"
            )
            alerts.append(model_tiering_advisory)
        elif (
            orchestration_pattern in ("coordinator", "parallel", "swarm")
            and int(subagent_rollup.get("subagent_count") or 0) >= 2
            and float(subagent_rollup.get("subagent_cost_usd") or 0.0) > 0.0
            and session_cost > float(subagent_rollup.get("subagent_cost_usd") or 0.0)
        ):
            anomalies.append("over_tiered")
            model_tiering_advisory = (
                f"Model tiering: coordinator ({model_name}, ${session_cost:.4f}) exceeds combined subagent cost "
                f"(${float(subagent_rollup.get('subagent_cost_usd') or 0.0):.4f}). Offload routing/synthesis to a lighter tier."
            )
            alerts.append(model_tiering_advisory)


    return _AgenticPatterns(
        anomalies=anomalies,
        concurrent_subagents=concurrent_subagents,
        model_tiering_advisory=model_tiering_advisory,
        orchestration_pattern=orchestration_pattern,
        swarm_pingpong=swarm_pingpong,
    )


_STEPS_BACK_MAX_NODES = 50_000
_STEPS_BACK_MAX_BYTES = 256 * 1024 * 1024


class _StepsScanBudgetExceeded(Exception):
    """Raised by the step-count line filter to stop a backward scan past its byte budget."""


def _runaway_loop_level(steps: int, limit: int) -> int:
    """Escalation level of a runaway loop: -1 below ``limit``, else floor(log2(steps / DEFAULT_LOOP_STEPS)).

    Level 0 is the base limit (25 steps), 1 is 2x (50), 2 is 4x (100), ... so the hook can re-alert only when
    a long autonomous run reaches the next multiple instead of on every invocation.
    """
    base = max(1, int(DEFAULT_LOOP_STEPS))
    steps = int(steps or 0)
    if steps < max(base, int(limit or 0)):
        return -1
    return (steps // base).bit_length() - 1


def _is_genuine_user_turn(node: dict[str, Any]) -> bool:
    """A real user prompt: USER_INPUT/USER_EXPLICIT that is neither a system notice nor a subagent message.

    Mirrors the user-turn classification in _scan_recent_nodes.
    """
    if node.get("type") not in ("USER_INPUT", "USER_EXPLICIT"):
        return False
    text = _node_text_and_media(node)[0]
    stripped = text.lstrip()
    low = text.lower()
    if stripped.startswith("[Message]") or "sender=" in low:
        return False
    is_notice = (stripped.startswith("[Notice]") or "<system_message>" in low) and "[message]" not in low
    return not is_notice


def _count_steps_back_to_user(nodes: Iterator[dict[str, Any]], *, max_nodes: int = _STEPS_BACK_MAX_NODES) -> int | None:
    """Billed planner steps in ``nodes`` (newest first) before the first genuine user prompt.

    Returns None when no user prompt is found (a subagent transcript, or past the scan budget): the count then
    has no anchor and the caller keeps its bounded-window count.
    """
    steps = 0
    try:
        for seen, node in enumerate(nodes):
            if seen >= max_nodes:
                return None
            ntype = node.get("type")
            if ntype == "PLANNER_RESPONSE":
                if not _is_unbilled_planner_node(node):
                    steps += 1
            elif _is_genuine_user_turn(node):
                return steps
    except _StepsScanBudgetExceeded:
        pass
    return None


@_record
class _TailScan:
    """Result of _scan_recent_nodes."""

    compaction_count: Any
    compaction_seen: Any
    dynamic_prefix_suspected: Any
    idle_30m_wakeup_detected: Any
    image_attachment_count: Any
    interrupted_subagent_resume_detected: Any
    invoke_subagent_in_window: Any
    large_tool_chars: Any
    large_tool_dumps: Any
    mcp_server_tokens: Any
    planner_nodes: Any
    post_compaction_planner_nodes: Any
    pre_compaction_node: Any
    raw_chars: Any
    react_error_streak: Any
    read_file_counts: Any
    saw_invoke_subagent: Any
    saw_swarm_tool: Any
    steps_since_user: Any
    subagent_msg_count: Any
    tool_result_count: Any
    tool_result_error_count: Any
    truncated_scan: Any
    ui_models_rev: Any
    malformed_lines: int = 0
    compaction_node: dict[str, Any] | None = None
    search_web_calls: int = 0
    search_web_errors: int = 0
    search_web_429_count: int = 0
    search_web_429_streak: int = 0
    tool_429_count: int = 0
    inline_media_count: int = 0
    inline_media_bytes: int = 0
    unbilled_planner_attempts: int = 0
    compaction_trigger: str = ""


_MANUAL_COMPACTION_KEY_PREFIX = tl.MANUAL_COMPACTION_KEY_PREFIX
_MANUAL_COMPACT_RE = re.compile(r"^\s*(?:<USER_REQUEST>\s*)?/compact\b", re.IGNORECASE)


def _is_manual_compact_request(text: str) -> bool:
    """True when a user prompt is the /compact slash command (with or without a focus argument)."""
    return bool(_MANUAL_COMPACT_RE.match(text or ""))


def _scan_recent_nodes(
    *,
    max_nodes: Any,
    path: Any,
) -> _TailScan:
    """Single bounded backward pass over the transcript tail, classifying nodes and accumulating raw signals."""
    planner_nodes: list[dict[str, Any]] = []
    steps_since_user = 0
    saw_user_turn = False
    scanned = 0
    compaction_count = 0
    compaction_seen = False
    compaction_node: dict[str, Any] | None = None
    post_compaction_planner_nodes: list[dict[str, Any]] = []
    pre_compaction_node: dict[str, Any] | None = None
    image_attachment_count = 0
    inline_media_count = 0
    inline_media_bytes = 0
    raw_chars = {
        "system_rules": 0,
        "mcp_tools": 0,
        "skills": 0,
        "user_messages": 0,
        "model_replies": 0,
        "tool_results": 0,
        "compaction_summary": 0,
        "subagents": 0,
    }
    idle_30m_wakeup_detected = False
    interrupted_subagent_resume_detected = False
    ui_models_rev: list[str] = []
    mcp_server_tokens: dict[str, int] = {}
    large_tool_dumps = 0
    large_tool_chars = 0
    tool_result_count = 0
    tool_result_error_count = 0
    read_file_counts: dict[str, int] = {}
    dynamic_prefix_suspected = False
    react_error_streak = 0
    react_streak_open = True
    saw_swarm_tool = False
    saw_invoke_subagent = False
    invoke_subagent_in_window = 0
    saw_kill_all_in_window = False
    subagent_msg_count = 0
    search_web_calls = 0
    search_web_errors = 0
    search_web_429_count = 0
    search_web_429_streak = 0
    search_web_429_streak_open = True
    tool_429_count = 0
    unbilled_planner_attempts = 0
    # "manual" when the newest compaction directly follows a user /compact (no model step in between),
    # "auto" when the model was mid-run; "" when no compaction or nothing older is in the window.
    compaction_trigger = ""

    truncated_scan = False
    iter_stats: dict[str, int] = {}
    # Once the bounded window is exhausted, the same reader keeps walking back to the last user prompt but
    # only decodes lines that can be a planner step or a user turn (see _count_steps_back_to_user).
    steps_filter = {"on": False, "bytes": 0}

    def _steps_line_filter(raw: bytes) -> bool:
        if not steps_filter["on"]:
            return True
        steps_filter["bytes"] += len(raw)
        if steps_filter["bytes"] > _STEPS_BACK_MAX_BYTES:
            raise _StepsScanBudgetExceeded
        return b"PLANNER_RESPONSE" in raw or b"USER_" in raw

    node_iter = iter_jsonl_backward(path, stats=iter_stats, line_filter=_steps_line_filter)
    for node in node_iter:
        scanned += 1
        ntype = node.get("type")
        ntext, nimages, nmedia_count, nmedia_bytes = _node_text_and_media(node)
        stripped_text = ntext.lstrip()
        low_text = ntext.lower()
        is_compaction_node = ntype == "CHECKPOINT" or (
            ntype in ("USER_INPUT", "USER_EXPLICIT") and "resuming from a compaction" in low_text
        )
        is_subagent_msg = (
            ntype in ("USER_INPUT", "USER_EXPLICIT")
            and (stripped_text.startswith("[Message]") or "sender=" in low_text)
        )
        is_system_notice = (
            (
                ntype == "SYSTEM_MESSAGE"
                or (
                    ntype in ("USER_INPUT", "USER_EXPLICIT")
                    and (stripped_text.startswith("[Notice]") or "<system_message>" in low_text)
                )
            )
            and "[message]" not in low_text
            and "sender=" not in low_text
        )
        if is_system_notice:
            if "idle for 30m with background tasks" in low_text:
                idle_30m_wakeup_detected = True
            if "interrupted subagents are being resumed automatically" in low_text:
                interrupted_subagent_resume_detected = True
        if ntype == "USER_SETTINGS_CHANGE" or "selected_model" in node or "selectedModel" in node:
            ui_m = _extract_ui_model(node)
            if ui_m:
                ui_models_rev.append(ui_m)
        if not compaction_seen:
            image_attachment_count += nimages
            inline_media_count += nmedia_count
            inline_media_bytes += nmedia_bytes
            if is_compaction_node:
                raw_chars["compaction_summary"] += len(ntext)
            elif ntype == "PLANNER_RESPONSE":
                raw_chars["model_replies"] += max(len(ntext), _safe_int(node.get("output_tokens")) * 4)
            elif is_subagent_msg:
                raw_chars["subagents"] += len(ntext)
                subagent_msg_count += 1
            elif is_system_notice:
                for bk, bval in _classify_user_system_chars(ntext, "").items():
                    raw_chars[bk] += bval
                if _DYNAMIC_PREFIX_RE.search(ntext):
                    dynamic_prefix_suspected = True
                for srv, stok in _extract_mcp_server_tokens(ntext).items():
                    mcp_server_tokens[srv] = max(mcp_server_tokens.get(srv, 0), stok)
            elif ntype in ("USER_INPUT", "USER_EXPLICIT"):
                for bk, bval in _classify_user_system_chars(ntext, str(ntype or "")).items():
                    raw_chars[bk] += bval
                for srv, stok in _extract_mcp_server_tokens(ntext).items():
                    mcp_server_tokens[srv] = max(mcp_server_tokens.get(srv, 0), stok)
            elif ntype in ("TOOL_RESPONSE", "TOOL_RESULT", "GENERIC") or "tool" in str(ntype or "").lower():
                raw_chars["tool_results"] += len(ntext)
                tool_result_count += 1
                is_tool_err = _is_tool_failure_node(node, ntext)
                is_429 = is_rate_limit_error(ntext)
                if is_tool_err:
                    tool_result_error_count += 1
                if is_429:
                    tool_429_count += 1
                tname = str(node.get("tool_name") or node.get("toolName") or node.get("name") or "").strip()
                if tname == "search_web" or (not tname and "search_web" in low_text):
                    if is_tool_err or is_429:
                        search_web_errors += 1
                    if is_429:
                        search_web_429_count += 1
                        if search_web_429_streak_open and not saw_user_turn:
                            search_web_429_streak += 1
                    else:
                        search_web_429_streak_open = False
                if len(ntext) >= 8000:
                    large_tool_dumps += 1
                    large_tool_chars += len(ntext)
                if react_streak_open and not saw_user_turn:
                    if is_tool_err:
                        react_error_streak += 1
                    else:
                        react_streak_open = False
            else:
                for bk, bval in _classify_user_system_chars(ntext, str(ntype or "")).items():
                    raw_chars[bk] += bval
                for srv, stok in _extract_mcp_server_tokens(ntext).items():
                    mcp_server_tokens[srv] = max(mcp_server_tokens.get(srv, 0), stok)
        if compaction_node is not None and not compaction_trigger and node is not compaction_node:
            if ntype in ("USER_INPUT", "USER_EXPLICIT") and not is_system_notice and not is_subagent_msg:
                compaction_trigger = "manual" if _is_manual_compact_request(ntext) else "auto"
            elif ntype == "PLANNER_RESPONSE" or ntype in ("TOOL_RESPONSE", "TOOL_RESULT", "GENERIC", "CHECKPOINT"):
                compaction_trigger = "auto"
        if is_compaction_node:
            compaction_count += 1
            compaction_seen = True
            if compaction_node is None:
                compaction_node = node
            react_streak_open = False

        if (
            ntype in ("USER_INPUT", "USER_EXPLICIT")
            and not is_system_notice
            and not is_subagent_msg
            and not saw_user_turn
        ):
            saw_user_turn = True
            react_streak_open = False
        elif ntype == "PLANNER_RESPONSE" and _is_unbilled_planner_node(node):
            # Blocked/errored attempt with no usage: not a billed turn and not a loop step.
            unbilled_planner_attempts += 1
        elif ntype == "PLANNER_RESPONSE":
            planner_nodes.append(node)
            if not compaction_seen:
                post_compaction_planner_nodes.append(node)
                for tc in node.get("toolCalls") or node.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        tc_name = str(tc.get("name") or tc.get("toolName") or "")
                        if tc_name == "search_web":
                            search_web_calls += 1
                        elif tc_name == "swarm":
                            saw_swarm_tool = True
                        elif tc_name == "invoke_subagent":
                            saw_invoke_subagent = True
                            if not saw_user_turn and not saw_kill_all_in_window:
                                tc_args = tc.get("args") or tc.get("arguments") or {}
                                ws_mode = ""
                                sub_type = ""
                                if isinstance(tc_args, dict):
                                    ws_mode = _tool_arg_str(tc_args.get("Workspace") or tc_args.get("workspace")).lower()
                                    sub_type = _tool_arg_str(tc_args.get("TypeName") or tc_args.get("type_name")).lower()
                                # Isolated workspaces (share/branch) and read-only research subagents cannot collide on file writes.
                                if ws_mode not in ("share", "branch") and sub_type != "research":
                                    invoke_subagent_in_window += 1
                        elif tc_name == "manage_subagents":
                            tc_args = tc.get("args") or tc.get("arguments") or {}
                            if isinstance(tc_args, dict) and _tool_arg_str(tc_args.get("Action")).lower() == "kill_all":
                                saw_kill_all_in_window = True
                        elif tc_name in ("read_file", "view_file"):
                            args = tc.get("args") or tc.get("arguments") or {}
                            if isinstance(args, dict):
                                fpath = _tool_arg_str(args.get("Path") or args.get("AbsolutePath") or args.get("file_path"))
                                if fpath:
                                    # Key by (path, line/byte range) so compliant sliced reads
                                    # of a large file do not trigger false repeated-read rot alerts.
                                    start_ln = args.get("StartLine", args.get("start_line", ""))
                                    end_ln = args.get("EndLine", args.get("end_line", ""))
                                    byte_off = args.get("ByteOffset", args.get("byte_offset", ""))
                                    read_key = fpath if (start_ln == "" and end_ln == "" and byte_off == "") else f"{fpath}:{start_ln}:{end_ln}:{byte_off}"
                                    read_file_counts[read_key] = read_file_counts.get(read_key, 0) + 1
            elif pre_compaction_node is None:
                pre_compaction_node = node
            if not saw_user_turn:
                steps_since_user += 1
        if scanned >= max_nodes:
            truncated_scan = True
            break

    malformed_lines = iter_stats.get("malformed", 0)
    if truncated_scan and not saw_user_turn:
        # The tail window ended mid-run: finish the count so long autonomous runs are not under-reported
        # (real session 8557b696 showed 34 steps at a true 76, and the number shrank as the run went on).
        steps_filter["on"] = True
        steps_since_user += _count_steps_back_to_user(node_iter) or 0

    return _TailScan(
        compaction_count=compaction_count,
        compaction_seen=compaction_seen,
        dynamic_prefix_suspected=dynamic_prefix_suspected,
        idle_30m_wakeup_detected=idle_30m_wakeup_detected,
        image_attachment_count=image_attachment_count,
        interrupted_subagent_resume_detected=interrupted_subagent_resume_detected,
        invoke_subagent_in_window=invoke_subagent_in_window,
        large_tool_chars=large_tool_chars,
        large_tool_dumps=large_tool_dumps,
        mcp_server_tokens=mcp_server_tokens,
        planner_nodes=planner_nodes,
        post_compaction_planner_nodes=post_compaction_planner_nodes,
        pre_compaction_node=pre_compaction_node,
        raw_chars=raw_chars,
        react_error_streak=react_error_streak,
        read_file_counts=read_file_counts,
        saw_invoke_subagent=saw_invoke_subagent,
        saw_swarm_tool=saw_swarm_tool,
        steps_since_user=steps_since_user,
        subagent_msg_count=subagent_msg_count,
        tool_result_count=tool_result_count,
        tool_result_error_count=tool_result_error_count,
        truncated_scan=truncated_scan,
        ui_models_rev=ui_models_rev,
        malformed_lines=malformed_lines,
        compaction_node=compaction_node,
        search_web_calls=search_web_calls,
        search_web_errors=search_web_errors,
        search_web_429_count=search_web_429_count,
        search_web_429_streak=search_web_429_streak,
        tool_429_count=tool_429_count,
        inline_media_count=inline_media_count,
        inline_media_bytes=inline_media_bytes,
        unbilled_planner_attempts=unbilled_planner_attempts,
        compaction_trigger=compaction_trigger,
    )


@_record
class _CoreAlerts:
    """Result of _build_core_alerts."""

    alerts: Any
    bloat_threshold: Any
    model_mismatch_detected: Any
    prefix_invalidation_alerted: Any
    selected_model_ui: Any
    t_level: Any


def _build_core_alerts(
    scan: _TailScan,
    walk: _TurnWalk,
    *,
    cached: Any,
    compaction_ceiling: Any,
    compaction_pending_turn: Any,
    db_path: Any,
    eof_tokens: Any,
    gap_seconds: Any,
    gap_threshold: Any,
    idle_since_last_turn_s: Any,
    include_live_idle_gap: Any,
    model_name: Any,
    repeated_streak: Any,
    resolved_conv_id: Any,
    total_context: Any,
    urgent_tokens: Any,
    use_cooldowns: Any,
    warn_tokens: Any,
    zero_cache_streak: Any,
    bloat_ceiling: int | None = None,
) -> _CoreAlerts:
    """Threshold, cache, gap, loop, model-switch, and idle-wakeup alert rules (with cooldown side effects).

    ``bloat_ceiling`` (default: ``compaction_ceiling``) keys the silent-bloat guard to a different window than
    the effective ceiling (analyze_transcript passes the table/learned ceiling, or the reconciled window when
    observed prompts proved the table too small).
    """
    bloat_threshold = thresholds_for_ceiling(bloat_ceiling or compaction_ceiling).bloat_tokens
    alerts: list[str] = []
    if total_context >= bloat_threshold:
        alerts.append(
            f"CRITICAL SILENT BLOAT: Context reached {total_context:,} tokens (>={bloat_threshold // 1000}K; compaction may have failed). "
            "Call prepare_clean_handoff immediately and start a fresh session."
        )
    elif total_context >= urgent_tokens:
        alerts.append(
            f"URGENT: Context at {total_context:,} tokens (approaching {compaction_ceiling // 1000}K forced compression). "
            "Run /compact <focus> or call prepare_clean_handoff now."
        )
    else:
        milestones = (
            tl.check_and_mark_milestones(
                resolved_conv_id or "",
                total_context,
                warn_tokens=warn_tokens,
                eof_tokens=eof_tokens,
                urgent_tokens=urgent_tokens,
                db_path=db_path,
            )
            if use_cooldowns
            else tl.milestone_flags(total_context, warn_tokens=warn_tokens, eof_tokens=eof_tokens, urgent_tokens=urgent_tokens)
        )
        # The EOF-chunking advisory and the "plan a compact" warn milestone are independent: on large
        # ceilings (512K/1M) EOF (<=140K) fires long before warn (60% of ceiling).
        if milestones.get("show_140k"):
            alerts.append(
                f"Context at {total_context:,} tokens (>={eof_tokens // 1000}K). Chunk any write_file >150 lines into smaller "
                "write_file + edit_file steps to avoid 90s 'unexpected EOF' retry loops."
            )
        if milestones.get("show_120k"):
            alerts.append(
                f"Context at {total_context:,} tokens. Plan a /compact <focus> or clean handoff before {urgent_tokens // 1000}K (use /btw for side lookups)."
            )

    if walk.cache_miss_attribution is not None:
        walk.cache_miss_attribution["is_latest_turn"] = walk.cache_miss_attribution.get("turn") == len(walk.chrono_nodes)

    if not compaction_pending_turn and zero_cache_streak >= 2:
        miss_cause = walk.cache_miss_attribution.get("cause") if walk.cache_miss_attribution else None
        cause_tag = f" (cause: {miss_cause})" if miss_cause else ""
        switch_note = (
            " Toggling model/thinking tier mid-chat invalidates 100% of prompt cache (20x fresh re-read)."
            if miss_cause == "model_switch" and total_context >= 50_000
            else ""
        )
        alerts.append(
            f"Cache-miss streak: {zero_cache_streak} consecutive turns with cache_read_tokens=0 "
            f"at {total_context:,} context tokens{cause_tag}. Check for 30m idle wakeups or high/xhigh cache drops.{switch_note}"
        )

    latest_ssd_hit_obj = getattr(walk, "latest_durable_ssd_hit", None)
    latest_ssd_hit = bool(
        latest_ssd_hit_obj
        and latest_ssd_hit_obj.get("turn") == len(walk.chrono_nodes)
    )
    if not compaction_pending_turn and gap_seconds is not None and gap_seconds >= gap_threshold and total_context >= 30000:
        if latest_ssd_hit:
            if not use_cooldowns or tl.check_and_mark_gap_warning(resolved_conv_id or "", db_path=db_path):
                alerts.append(
                    f"Warm SSD restore (durable_ssd_hit): {gap_seconds}s gap (> {DEFAULT_CACHE_TTL_CLIFF_S}s RAM KV-cache cliff) "
                    f"restored {cached:,} cached tokens from 12h Durable SSD cache."
                )
        elif not use_cooldowns or tl.check_and_mark_gap_warning(resolved_conv_id or "", db_path=db_path):
            alerts.append(
                f"Inter-turn gap was {gap_seconds}s (>= {gap_threshold:.0f}s learned KV-cache eviction window)."
            )
    elif (
        not compaction_pending_turn
        and include_live_idle_gap
        and idle_since_last_turn_s is not None
        and idle_since_last_turn_s >= gap_threshold
        and total_context >= 30000
    ):
        if not use_cooldowns or tl.check_and_mark_gap_warning(resolved_conv_id or "", db_path=db_path):
            if is_durable_ssd_model(model_name) and idle_since_last_turn_s <= DEFAULT_DURABLE_SSD_TTL_S:
                alerts.append(
                    f"Idle gap before turn: {idle_since_last_turn_s}s since last response "
                    f"(>= {gap_threshold:.0f}s RAM KV-cache window; 12h Durable SSD cache remains warm)."
                )
            else:
                alerts.append(
                    f"Idle gap before turn: {idle_since_last_turn_s}s since last response "
                    f"(>= {gap_threshold:.0f}s KV-cache eviction window). Expect cold-cache re-read on this turn."
                )

    cold_resume_gap_s: float | None = None
    if (
        not compaction_pending_turn
        and include_live_idle_gap
        and idle_since_last_turn_s is not None
        and idle_since_last_turn_s >= COLD_RESUME_IDLE_S
    ):
        cold_resume_gap_s = idle_since_last_turn_s
    elif (
        not compaction_pending_turn
        and not latest_ssd_hit
        and gap_seconds is not None
        and gap_seconds >= COLD_RESUME_IDLE_S
    ):
        cold_resume_gap_s = gap_seconds
    if cold_resume_gap_s is not None and total_context >= COLD_RESUME_MIN_TOKENS:
        alerts.append(
            f"Cold resume on large thread: {cold_resume_gap_s:.0f}s idle gap at {total_context:,} context tokens. "
            "Run /compact before heavy work to avoid a 300K-500K uncached prefill."
        )

    if scan.idle_30m_wakeup_detected:
        alerts.append(
            "30m idle wakeup loop detected: background task wakeup may be evicting the KV prefix cache."
        )
    if scan.interrupted_subagent_resume_detected:
        alerts.append(
            "Interrupted subagent auto-resume detected: verify orphaned or looping child agents."
        )

    selected_model_ui = scan.ui_models_rev[0] if scan.ui_models_rev else ""
    model_mismatch_detected = bool(
        selected_model_ui and model_name and not _models_match(selected_model_ui, model_name)
    )
    if model_mismatch_detected:
        alerts.append(
            f"Model mismatch: UI selected {selected_model_ui} routed to {model_name}."
        )

    prefix_invalidation_alerted = False
    if not compaction_pending_turn and walk.prefix_invalidation_detected and walk.prefix_invalidation_detail:
        prev_c, cur_c = walk.prefix_invalidation_detail
        subcause = (walk.cache_miss_attribution or {}).get("subcause") or "prefix_mutation"
        if cur_c > 0 or zero_cache_streak >= 2 or subcause == "plan_execute_handoff":
            prefix_invalidation_alerted = True
            if subcause == "plan_execute_handoff":
                cause_hint = " Likely Plan/Execute handoff cache discard (Antigravity 2.40.0)."
            elif scan.dynamic_prefix_suspected:
                cause_hint = " Likely cause: dynamic timestamp/UUID in <system_message> or MCP schema shift near Token 0."
            elif walk.server_cache_reset_suspected:
                cause_hint = " Likely server-side cache reset (0 cached tokens after <15s gap with monotonic context)."
            else:
                cause_hint = ""
            alerts.append(
                f"Prefix invalidation: cached prefix dropped from {prev_c:,} to {cur_c:,} tokens "
                f"without idle gap, model switch, or compaction (cause: {subcause}).{cause_hint}"
            )

    discard_count = int(getattr(walk, "cache_discard_count", 0) or 0)
    rebilled_tok = int(getattr(walk, "rebilled_uncached_tokens", 0) or 0)
    if not compaction_pending_turn and (discard_count >= 2 or rebilled_tok >= 250_000):
        alerts.append(
            f"Cache-discard storm: {discard_count} mid-session cache wipes (~{rebilled_tok:,} uncached tokens re-billed). "
            "Run /compact or start a clean handoff to stop re-billing."
        )

    if (
        not bool(getattr(scan, "compaction_seen", False))
        and not compaction_pending_turn
        and total_context >= int(compaction_ceiling * 0.95)
        and discard_count >= 1
    ):
        alerts.append(
            f"Late compaction risk: {total_context:,}/{compaction_ceiling:,} tokens without compaction after "
            f"{discard_count} cache discard(s). Run /compact or prepare_clean_handoff now."
        )

    active_forward_progress = bool(getattr(walk, "active_forward_progress", False))
    runaway_loop_limit = DEFAULT_LOOP_STEPS * 2 if (active_forward_progress and repeated_streak < 3) else DEFAULT_LOOP_STEPS
    runaway_level = _runaway_loop_level(scan.steps_since_user, runaway_loop_limit)
    if not compaction_pending_turn:
        show_runaway = runaway_level >= 0
        if use_cooldowns and resolved_conv_id:
            # The alert is critical (the hook never dedups it), so the hook path escalates instead of repeating:
            # it fires when a run first reaches the limit and again at 2x, 4x, ... the base limit.
            show_runaway = tl.check_and_mark_loop_level(
                resolved_conv_id, scan.steps_since_user, runaway_level, db_path=db_path
            )
        if show_runaway:
            multiple = 1 << runaway_level
            escalation = f" ({multiple}x the {DEFAULT_LOOP_STEPS}-step loop limit)" if multiple > 1 else ""
            alerts.append(
                f"Runaway-loop warning: {scan.steps_since_user} model steps since last user prompt{escalation}. "
                "Pause and verify progress (or use /rewind, /fork, or /compact <next-step>)."
            )

    if not compaction_pending_turn and repeated_streak >= 4:
        alerts.append(
            f"Identical tool-call loop detected ({repeated_streak}x repeated). Stop retrying the same call."
        )

    sw_429_streak = int(getattr(scan, "search_web_429_streak", 0) or 0)
    sw_429_count = int(getattr(scan, "search_web_429_count", 0) or 0)
    if not compaction_pending_turn and (sw_429_streak >= 2 or sw_429_count >= 3):
        hit_n = max(sw_429_streak, sw_429_count)
        alerts.append(
            f"Search grounding rate limited (HTTP 429 x{hit_n} on search_web). "
            "Separate from model token quota — stop retrying search_web and use local tools or wait for cooldown."
        )

    t_level = _extract_thinking_level(model_name)
    if not compaction_pending_turn and t_level in ("high", "xhigh") and scan.steps_since_user >= 5:
        alerts.append(
            f"Thinking level '{t_level}' active across {scan.steps_since_user} tool steps; consider Medium/Low for routine edits to cut output-token burn."
        )

    if not compaction_pending_turn and walk.recent_turns and walk.recent_turns[-1].get("model_switched") and walk.latest_model_switch:
        if walk.latest_model_switch.get("plan_execute_split_wipe"):
            rebilled = _safe_int(
                walk.latest_model_switch.get("rebilled_tokens"),
                max(0, total_context - cached),
            )
            pm_tool = walk.latest_model_switch.get("plan_mode_tool") or "plan-mode transition"
            alerts.append(
                f"Plan/Execute split-model KV-cache wipe ({walk.latest_model_switch['from']} -> "
                f"{walk.latest_model_switch['to']} after {pm_tool}): {rebilled:,} uncached tokens re-billed "
                "(cache_read_tokens=0). Use the same model for Planner and Executor to preserve the KV prefix cache."
            )
        else:
            alerts.append(
                f"Model/effort switch detected ({walk.latest_model_switch['from']} -> {walk.latest_model_switch['to']}) "
                f"at {total_context:,} tokens (cache_read_tokens={cached:,}). Mid-session switches reset the KV prefix cache."
            )

    inline_media_bytes = int(getattr(scan, "inline_media_bytes", 0) or 0)
    inline_media_count = int(getattr(scan, "inline_media_count", 0) or 0)
    if not compaction_pending_turn and inline_media_bytes >= INLINE_MEDIA_BLOAT_BYTES:
        media_mib = inline_media_bytes / (1024 * 1024)
        alerts.append(
            f"Inline media bloat: {inline_media_count} inline media block(s) (~{media_mib:.1f} MiB) in active window. "
            "Antigravity re-uploads inline media on every turn (47-59s stalls / high upload bandwidth). "
            "Run /compact or externalize media to files."
        )


    return _CoreAlerts(
        alerts=alerts,
        bloat_threshold=bloat_threshold,
        model_mismatch_detected=model_mismatch_detected,
        prefix_invalidation_alerted=prefix_invalidation_alerted,
        selected_model_ui=selected_model_ui,
        t_level=t_level,
    )


def _load_session_totals(
    path: Path,
    resolved_conv_id: str,
    model_name: str,
    db_path: Path | None,
    degraded: list[str],
) -> dict[str, Any] | None:
    """Cumulative session totals for a truncated tail scan, reusing the incremental prefix cache."""

    def _rescan(start_offset: int, seed: dict[str, Any] | None, st: os.stat_result) -> dict[str, Any]:
        totals, consumed_offset = _scan_transcript_totals_range(
            path,
            start_offset=start_offset,
            seed_totals=seed,
            fallback_model=model_name,
        )
        tl.save_cached_session_totals(
            resolved_conv_id,
            consumed_offset,
            st.st_mtime_ns,
            totals,
            db_path=db_path,
            tail_hash=_tail_fingerprint(path, consumed_offset),
            inode=st.st_ino,
        )
        return totals

    try:
        st = path.stat()
        prev_state = tl.get_session_prefix_state(resolved_conv_id, db_path=db_path)
        if prev_state is not None and prev_state.get("totals_version") != tl.SESSION_TOTALS_VERSION:
            prev_state = None  # row from an older schema lacks newer totals: rebuild once from offset 0
        if (
            prev_state is not None
            and prev_state["file_size"] == st.st_size
            and prev_state["mtime_ns"] == st.st_mtime_ns
            and prev_state["inode"] == st.st_ino
        ):
            return prev_state
        if (
            prev_state is not None
            and 0 < prev_state["file_size"] <= st.st_size
            and prev_state["inode"] == st.st_ino
            and prev_state["tail_hash"] != ""
            and prev_state["tail_hash"] == _tail_fingerprint(path, prev_state["file_size"])
        ):
            return _rescan(prev_state["file_size"], prev_state, st)
        return _rescan(0, None, st)
    except Exception:
        degraded.append("session_totals")
        return None


def _compaction_metrics(
    alerts: list[str],
    *,
    compaction_seen: bool,
    post_compaction_planner_nodes: list[dict[str, Any]],
    pre_compaction_node: dict[str, Any] | None,
    image_attachment_count: int,
) -> tuple[int | None, int | None, int | None]:
    """Pre/post-compaction context sizes and their delta; appends post-compaction alerts."""
    if not compaction_seen:
        return None, None, None
    post_tokens: int | None = None
    pre_tokens: int | None = None
    delta_tokens: int | None = None
    if post_compaction_planner_nodes:
        first_post = post_compaction_planner_nodes[-1]
        post_tokens = _safe_int(first_post.get("input_tokens")) + _safe_int(first_post.get("cache_read_tokens"))
    if pre_compaction_node is not None:
        pre_tokens = _safe_int(pre_compaction_node.get("input_tokens")) + _safe_int(pre_compaction_node.get("cache_read_tokens"))
    if post_tokens is not None and pre_tokens is not None:
        delta_tokens = post_tokens - pre_tokens
    if post_tokens is not None and post_tokens >= 100000 and len(post_compaction_planner_nodes) <= 3:
        alerts.append(
            f"Post-compaction context remains high ({post_tokens:,} tokens, "
            f"{image_attachment_count} image attachment(s) in window). Consider a clean handoff."
        )
    elif image_attachment_count > 0 and len(post_compaction_planner_nodes) <= 5:
        alerts.append(
            f"Post-compaction window retains {image_attachment_count} image attachment(s), which can hijack model attention (#203096)."
        )
    if len(post_compaction_planner_nodes) <= 2:
        alerts.append(
            "Compaction detected: verify always_on workspace rules (GEMINI.md / .agents/rules) are still active (#202731)."
        )
    return post_tokens, pre_tokens, delta_tokens


def _compaction_event_key(
    compaction_node: dict[str, Any] | None,
    pre_compaction_node: dict[str, Any] | None,
    *,
    manual: bool = False,
) -> str:
    """Stable id for the latest compaction (survives the tail window sliding), "" when none is visible.

    A user-initiated /compact is prefixed ``manual|`` so the learner never takes it for the model's
    auto-compaction point (it can happen at any size).
    """
    if manual:
        return _MANUAL_COMPACTION_KEY_PREFIX + _compaction_event_key(compaction_node, pre_compaction_node)
    for node in (compaction_node, pre_compaction_node):
        if not node:
            continue
        for key in ("step_index", "stepIndex", "id", "uuid"):
            if node.get(key) not in (None, ""):
                return f"{key}:{node.get(key)}"
        ts = parse_timestamp(_node_created_at(node))
        if ts is not None:
            return f"ts:{ts:.3f}"
    return ""


def _burn_rate(recent_turns: list[dict[str, Any]], latest_turn_cost: float) -> tuple[float, float, float]:
    """(tokens/min, USD/hour, anomaly multiplier vs. average well-cached turn) over the last 10 turns."""
    tokens_per_min = 0.0
    cost_per_hour = 0.0
    anomaly_multiplier = 1.0
    if len(recent_turns) < 2:
        return tokens_per_min, cost_per_hour, anomaly_multiplier
    window = recent_turns[-10:]
    t0 = _parse_iso_ts(window[0].get("created_at"))
    t1 = _parse_iso_ts(window[-1].get("created_at"))
    if t0 is not None and t1 is not None and t1 > t0:
        elapsed_min = max(1.0 / 60.0, (t1 - t0) / 60.0)
        # N timestamps bound N-1 gaps: the first turn's spend happened before t0, so it is excluded.
        win_toks = sum(int(t["input_tokens"]) + int(t["output_tokens"]) for t in window[1:])
        win_cost = sum(float(t["cost_usd"]) for t in window[1:])
        tokens_per_min = round(win_toks / elapsed_min, 1)
        cost_per_hour = round((win_cost / elapsed_min) * 60.0, 3)
        cached_costs = [float(t["cost_usd"]) for t in recent_turns if float(t["cache_hit_pct"]) >= 50.0]
        if cached_costs:
            avg_cached_cost = sum(cached_costs) / len(cached_costs)
            if avg_cached_cost > 0:
                anomaly_multiplier = round(latest_turn_cost / avg_cached_cost, 2)
    return tokens_per_min, cost_per_hour, anomaly_multiplier


class _ContextRot(NamedTuple):
    context_rot_pct: float
    repeated_reads_files: int
    tool_output_tokens: int
    tool_output_ratio_pct: float
    effective_window_pct: float
    signal_ratio_pct: float
    ruler_risk: str
    bloat_alerted: bool


def _assess_context_rot(
    alerts: list[str],
    *,
    large_tool_chars: int,
    large_tool_dumps: int,
    read_file_counts: dict[str, int],
    context_breakdown: dict[str, int],
    total_context: int,
    compaction_ceiling: int,
    compaction_pending_turn: bool,
    warn_tokens: int,
    urgent_tokens: int,
) -> _ContextRot:
    """Context-rot / tool-output-bloat ratios and RULER risk level; appends bloat alerts."""
    repeated_reads_files = sum(1 for c in read_file_counts.values() if c >= 3)
    rot_tokens_est = (large_tool_chars // 4) + repeated_reads_files * 1500
    context_rot_pct = round(min(100.0, (rot_tokens_est / max(1, total_context)) * 100.0), 1) if total_context > 0 else 0.0
    tool_output_tokens = int(context_breakdown.get("tool_results", 0))
    tool_output_ratio_pct = (
        round(min(100.0, (tool_output_tokens / max(1, total_context)) * 100.0), 1)
        if total_context > 0
        else 0.0
    )
    effective_window_pct = (
        round(min(100.0, (total_context / max(1, compaction_ceiling)) * 100.0), 1)
        if total_context > 0
        else 0.0
    )
    rot_or_bloat_pct = max(context_rot_pct, tool_output_ratio_pct if tool_output_ratio_pct >= 55.0 else 0.0)
    signal_ratio_pct = round(max(0.0, 100.0 - rot_or_bloat_pct), 1) if total_context > 0 else 100.0
    if (
        context_rot_pct >= 25.0
        or (total_context >= 60000 and tool_output_ratio_pct >= 55.0)
        or total_context >= urgent_tokens
    ):
        ruler_risk = "high"
    elif (
        context_rot_pct >= 12.0
        or (total_context >= 40000 and tool_output_ratio_pct >= 40.0)
        or total_context >= warn_tokens
    ):
        ruler_risk = "moderate"
    else:
        ruler_risk = "low"

    bloat_alerted = False
    if not compaction_pending_turn and total_context >= 60000 and context_rot_pct >= 25.0:
        bloat_alerted = True
        tool_share_note = f", tool outputs ~{tool_output_ratio_pct:.0f}%" if tool_output_ratio_pct > 0 else ""
        alerts.append(
            f"Context rot risk: ~{context_rot_pct:.0f}% of active window is large tool dumps ({large_tool_dumps}) "
            f"or repeated file reads ({repeated_reads_files} file(s) read 3+ times{tool_share_note}). Consider /compact to preserve reasoning quality."
        )
    elif not compaction_pending_turn and total_context >= 40000 and tool_output_ratio_pct >= 55.0:
        bloat_alerted = True
        alerts.append(
            f"Tool-output bloat: tool outputs occupy ~{tool_output_ratio_pct:.0f}% ({tool_output_tokens:,} tokens) "
            f"of active window ({total_context:,} tokens). Filter command output (rg/head/tail), use /btw for side lookups, or /compact <focus> to avoid RULER attention dilution."
        )
    return _ContextRot(
        context_rot_pct,
        repeated_reads_files,
        tool_output_tokens,
        tool_output_ratio_pct,
        effective_window_pct,
        signal_ratio_pct,
        ruler_risk,
        bloat_alerted,
    )


def _attach_quota(result: dict[str, Any], alerts: list[str], degraded: list[str]) -> None:
    """Add QA quota pools and calibration to the result; appends a low-quota alert."""
    try:
        import quota_collector as _qc  # noqa: PLC0415
    except Exception:
        _qc = None
        degraded.append("quota_collector")

    qa_snapshot = read_qa_quota_snapshot()
    if qa_snapshot is not None:
        result["quota_pools"] = qa_snapshot["quota_pools"]
        if qa_snapshot.get("weekly_remaining_pools"):
            result["weekly_remaining_pools"] = qa_snapshot["weekly_remaining_pools"]
        active_model = str(result.get("model") or "")
        active_pool = _qc.classify_quota_pool(active_model) if _qc is not None else "Other"
        low_pools = []
        runway_notes = []
        for p in qa_snapshot["quota_pools"]:
            rem_val = p.get("remaining_pct") if p.get("remaining_pct") is not None else p.get("remainingPct")
            p_name = str(p.get("label") or p.get("pool_id") or p.get("name") or "pool")
            if active_pool != "Other" and _qc is not None:
                p_pool = _qc.classify_quota_pool(p_name)
                if p_pool != "Other" and p_pool != active_pool:
                    continue
            if isinstance(rem_val, (int, float)) and _qc is not None and hasattr(_qc, "estimate_pool_runway"):
                rw = _qc.estimate_pool_runway(p_pool if active_pool != "Other" else p_name, float(rem_val), active_model)
                if rw is not None:
                    result["calibrated_runway"] = rw
                    if rem_val <= 20:
                        runway_notes.append(f"~{rw['remainingModelFreshEq'] / 1_000_000:.1f}M {active_model or p_name} fresh-eq left")
            if isinstance(rem_val, (int, float)) and rem_val <= 20:
                low_pools.append(f"{p_name} ({rem_val:.0f}%)")
        if low_pools:
            rw_suffix = f" ({'; '.join(runway_notes)})" if runway_notes else ""
            alerts.append(
                f"Low quota threshold (<=20%): {', '.join(low_pools)}{rw_suffix}. "
                "Consider switching routine steps to Hydrogen/Flash or wrapping up."
            )
        if _qc is not None and _qc.get_model_quota_multiplier(active_model) >= 8.0 and int(result.get("total_context_tokens") or 0) >= 100_000:
            alerts.append(
                f"Carbon 8x guardrail: {active_model} burns 8x Hydrogen (~50M effective pool) at {int(result.get('total_context_tokens') or 0):,} context; "
                "use Hydrogen/Neon for routine steps."
            )
    if _qc is not None:
        try:
            weekly_pools = _qc.compute_weekly_quota_summary(
                _qc.load_quota_snapshots(limit=4000),
                days=7,
            )
            if weekly_pools:
                result["weekly_quota_pools"] = weekly_pools
        except Exception:
            pass
        try:
            cal_rows = _qc.compute_quota_calibration(
                _qc.load_quota_snapshots(limit=500),
                tl.query_recent_turns_for_calibration(since_hours=24),
            )
            if cal_rows:
                result["quota_calibration"] = cal_rows
        except Exception:
            degraded.append("quota_calibration")


def _health_status(
    *,
    total_context: int,
    urgent_tokens: int,
    bloat_threshold: int,
    alerts: list[str],
    anomalies: list[str],
    ruler_risk: str,
) -> str:
    if (
        total_context >= urgent_tokens
        or total_context >= bloat_threshold
        or any(a in anomalies for a in ("react_cascade", "swarm_pingpong", "tool_thrashing", "prefix_mutation"))
    ):
        return "critical"
    if alerts or anomalies or ruler_risk == "high":
        return "degraded"
    return "healthy"


def _summarize_prefix_sharing(subagents: list[dict[str, Any]], parent_model: str) -> dict[str, int]:
    """Summarize cross-agent KV prefix reuse vs. cold-start fragmentation across subagents/swarm workers."""
    parent_base = pc.split_effort_suffix((parent_model or "").strip().lower())[0]
    warm = 0
    cold = 0
    same_model = 0
    for s in subagents:
        if not isinstance(s, dict):
            continue
        hit = float(s.get("cache_hit_pct") or 0.0)
        ctx = _safe_int(s.get("total_context"))
        s_model = str(s.get("model") or "").strip().lower()
        if parent_base and s_model and pc.split_effort_suffix(s_model)[0] == parent_base:
            same_model += 1
        if hit >= 50.0:
            warm += 1
        elif ctx >= 15_000 and hit < 20.0:
            cold += 1
    return {
        "workers": len(subagents),
        "warm_prefix_workers": warm,
        "cold_prefix_workers": cold,
        "same_model_workers": same_model,
    }


def _recommend_best_fork_point(
    recent_turns: list[dict[str, Any]],
    *,
    compaction_ceiling: int,
    context_pct: float,
    repeated_streak: int,
    zero_cache_streak: int,
) -> dict[str, Any] | None:
    """Return the most recent healthy turn before bloat/degradation, or None if session is healthy."""
    if len(recent_turns) < 2:
        return None
    latest = recent_turns[0]
    latest_degraded = (
        str(latest.get("status") or "Healthy") != "Healthy"
        or context_pct >= 65.0
        or repeated_streak >= 3
        or zero_cache_streak >= 2
    )
    if not latest_degraded:
        return None
    lean_limit = int(max(1, compaction_ceiling) * 0.65)
    for t in recent_turns[1:]:
        if str(t.get("status") or "") == "Healthy" and _safe_int(t.get("total_context_tokens")) <= lean_limit:
            return {
                "turn": _safe_int(t.get("turn")),
                "created_at": str(t.get("created_at") or ""),
                "total_context_tokens": _safe_int(t.get("total_context_tokens")),
                "cache_hit_pct": float(t.get("cache_hit_pct") or 0.0),
                "reason": "Most recent healthy turn before context bloat or cache/loop degradation",
            }
    return None


def analyze_transcript(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_nodes: int = 120,
    use_cooldowns: bool = False,
    include_live_idle_gap: bool = False,
    db_path: Path | None = None,
    auto_discover: bool = False,
    include_subagents: bool = True,
    include_quota: bool = True,
    hook_mode: bool = False,
) -> dict[str, Any]:
    """Compute live context, cache, gap, and loop metrics from transcript.jsonl."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
        auto_discover=auto_discover,
    )
    if path is None:
        return {"found": False}

    # Single bounded backward pass over the transcript tail, classifying nodes and accumulating raw signals.
    _scan = _scan_recent_nodes(
        max_nodes=max_nodes,
        path=path,
    )
    compaction_count = _scan.compaction_count
    compaction_seen = _scan.compaction_seen
    dynamic_prefix_suspected = _scan.dynamic_prefix_suspected
    idle_30m_wakeup_detected = _scan.idle_30m_wakeup_detected
    image_attachment_count = _scan.image_attachment_count
    interrupted_subagent_resume_detected = _scan.interrupted_subagent_resume_detected
    invoke_subagent_in_window = _scan.invoke_subagent_in_window
    large_tool_chars = _scan.large_tool_chars
    large_tool_dumps = _scan.large_tool_dumps
    mcp_server_tokens = _scan.mcp_server_tokens
    planner_nodes = _scan.planner_nodes
    post_compaction_planner_nodes = _scan.post_compaction_planner_nodes
    pre_compaction_node = _scan.pre_compaction_node
    raw_chars = _scan.raw_chars
    react_error_streak = _scan.react_error_streak
    read_file_counts = _scan.read_file_counts
    saw_invoke_subagent = _scan.saw_invoke_subagent
    saw_swarm_tool = _scan.saw_swarm_tool
    steps_since_user = _scan.steps_since_user
    subagent_msg_count = _scan.subagent_msg_count
    tool_result_count = _scan.tool_result_count
    tool_result_error_count = _scan.tool_result_error_count
    truncated_scan = _scan.truncated_scan
    ui_models_rev = _scan.ui_models_rev
    if not planner_nodes:
        early_res: dict[str, Any] = {"found": True, "path": str(path), "has_planner_data": False}
        early_fork = _extract_forked_from(path, conversation_id=conversation_id)
        if early_fork:
            early_res["forked_from"] = early_fork
        return early_res

    latest = planner_nodes[0]
    compaction_pending_turn = bool(compaction_seen and not post_compaction_planner_nodes)
    inp = _safe_int(latest.get("input_tokens"))
    cached = _safe_int(latest.get("cache_read_tokens"))
    out = _safe_int(latest.get("output_tokens"))
    pre_turn_context = inp + cached
    total_context = max(1, sum(raw_chars.values()) // 4) if compaction_pending_turn else pre_turn_context
    cache_hit_pct = round((cached / pre_turn_context) * 100.0, 1) if pre_turn_context > 0 else 0.0

    # Inter-turn gap between the latest two planner responses
    gap_seconds: float | None = None
    if len(planner_nodes) >= 2:
        t_latest = _parse_iso_ts(_node_created_at(latest))
        t_prev = _parse_iso_ts(_node_created_at(planner_nodes[1]))
        if t_latest is not None and t_prev is not None and t_latest >= t_prev:
            gap_seconds = round(t_latest - t_prev, 1)

    # Consecutive zero-cache turns where context meets model's implicit-cache minimum floor
    model_name = str(latest.get("model") or "")
    zero_cache_streak = 0
    for pn in planner_nodes:
        p_inp = _safe_int(pn.get("input_tokens"))
        p_cached = _safe_int(pn.get("cache_read_tokens"))
        pn_floor = _cache_min_floor(str(pn.get("model") or model_name))
        if p_cached == 0 and (p_inp + p_cached) >= pn_floor:
            zero_cache_streak += 1
        else:
            break

    # Repeated identical tool-call streak
    repeated_streak = 0
    first_sig = _tool_signature(latest)
    if first_sig:
        for pn in planner_nodes:
            if _tool_signature(pn) == first_sig:
                repeated_streak += 1
            else:
                break

    gap_threshold = tl.learned_gap_threshold(model_name, db_path=db_path)
    default_ceiling, native_context_limit = _compaction_ceiling_for_model(model_name)
    compaction_ceiling = tl.learned_compaction_ceiling(model_name, default_ceiling, db_path=db_path)
    observed_peak_context = max(
        (
            _safe_int(pn.get("input_tokens")) + _safe_int(pn.get("cache_read_tokens"))
            for pn in planner_nodes
            if str(pn.get("model") or model_name) == model_name
        ),
        default=0,
    )
    compaction_ceiling, native_context_limit, context_window_inferred = _reconcile_context_window(
        compaction_ceiling, native_context_limit, observed_peak_context
    )
    compaction_guides = tl.get_compaction_guides(model_name, compaction_ceiling, db_path=db_path)

    idle_since_last_turn_s: float | None = None
    t_latest_only = _parse_iso_ts(_node_created_at(latest))
    if t_latest_only is not None:
        diff_s = time.time() - t_latest_only
        if 0.0 <= diff_s <= 3600.0:
            idle_since_last_turn_s = round(diff_s, 1)

    warn_tokens, eof_tokens, urgent_tokens, _ = thresholds_for_ceiling(compaction_ceiling)

    # Per-turn cost, cache savings, cold-cache penalty, model switches, TPS, and recent turn history
    _tw = _walk_planner_turns(
        planner_nodes,
        model_name=model_name,
        gap_threshold=gap_threshold,
        compaction_seen=compaction_seen,
        post_compaction_planner_nodes=post_compaction_planner_nodes,
        dynamic_prefix_suspected=dynamic_prefix_suspected,
        window_starts_session=not truncated_scan,
    )
    cache_miss_attribution = _tw.cache_miss_attribution
    chrono_nodes = _tw.chrono_nodes
    consec_sig = _tw.consec_sig
    idx = _tw.idx
    latest_model_switch = _tw.latest_model_switch
    latest_tps = _tw.latest_tps
    latest_ttft_s = _tw.latest_ttft_s
    latest_turn_duration_s = _tw.latest_turn_duration_s
    model_switches = _tw.model_switches
    prefix_invalidation_detail = _tw.prefix_invalidation_detail
    prefix_invalidation_detected = _tw.prefix_invalidation_detected
    pricing_tier = _tw.pricing_tier
    recent_sigs = _tw.recent_sigs
    recent_turns = _tw.recent_turns
    roi_edit_turns = _tw.roi_edit_turns
    roi_error_turns = _tw.roi_error_turns
    roi_tool_turns = _tw.roi_tool_turns
    server_cache_reset_suspected = _tw.server_cache_reset_suspected
    session_cold_penalty = _tw.session_cold_penalty
    session_cost = _tw.session_cost
    session_savings = _tw.session_savings
    total_actual_in_cost = _tw.total_actual_in_cost
    total_session_cached = _tw.total_session_cached
    total_session_inp = _tw.total_session_inp
    total_uncached_in_cost = _tw.total_uncached_in_cost
    tps_samples = _tw.tps_samples
    ttft_samples = _tw.ttft_samples

    latest_turn_cost = recent_turns[-1]["cost_usd"] if recent_turns else 0.0
    latest_turn_penalty = recent_turns[-1]["cold_cache_penalty_usd"] if recent_turns else 0.0
    resolved_conv_id = conversation_id
    if not resolved_conv_id:
        try:
            # .../brain/<conv_id>/.system_generated/logs/transcript.jsonl
            resolved_conv_id = path.parents[2].name
        except IndexError:
            resolved_conv_id = ""

    degraded: list[str] = []
    # One bad line at EOF is a normal mid-write partial; several means the transcript format drifted.
    if _scan.malformed_lines >= 2:
        degraded.append("malformed_lines")
    cached_tot_applied = False
    session_turn_count = len(planner_nodes)
    if truncated_scan and resolved_conv_id and not hook_mode:
        cached_tot = _load_session_totals(path, resolved_conv_id, model_name, db_path, degraded)
        if cached_tot is not None:
            cached_tot_applied = True
            session_cost = cached_tot["session_cost_usd"]
            session_savings = cached_tot["session_savings_usd"]
            session_cold_penalty = cached_tot["session_cold_penalty_usd"]
            total_session_inp = cached_tot["total_inp"]
            total_session_cached = cached_tot["total_cached"]
            total_actual_in_cost = float(cached_tot.get("input_cost_usd") or 0.0)
            total_uncached_in_cost = float(cached_tot.get("uncached_input_cost_usd") or 0.0)
            session_turn_count = max(session_turn_count, int(cached_tot.get("turn_count") or 0))
            compaction_count = max(compaction_count, cached_tot["compaction_count"])

    if use_cooldowns and compaction_seen and compaction_count > 0 and resolved_conv_id:
        tl.reset_milestones_on_compaction(resolved_conv_id, compaction_count, db_path=db_path)

    # Threshold, cache, gap, loop, model-switch, and idle-wakeup alert rules (with cooldown side effects).
    _r = _build_core_alerts(
        _scan,
        _tw,
        # An observation-widened window means the table entry is stale, not that compaction failed, so the
        # silent-bloat guard uses the reconciled window (real claude-sonnet-5-5 sessions run at 744K).
        bloat_ceiling=compaction_ceiling,
        cached=cached,
        compaction_ceiling=compaction_ceiling,
        compaction_pending_turn=compaction_pending_turn,
        db_path=db_path,
        eof_tokens=eof_tokens,
        gap_seconds=gap_seconds,
        gap_threshold=gap_threshold,
        idle_since_last_turn_s=idle_since_last_turn_s,
        include_live_idle_gap=include_live_idle_gap,
        model_name=model_name,
        repeated_streak=repeated_streak,
        resolved_conv_id=resolved_conv_id,
        total_context=total_context,
        urgent_tokens=urgent_tokens,
        use_cooldowns=use_cooldowns,
        warn_tokens=warn_tokens,
        zero_cache_streak=zero_cache_streak,
    )
    alerts = _r.alerts
    bloat_threshold = _r.bloat_threshold
    model_mismatch_detected = _r.model_mismatch_detected
    prefix_invalidation_alerted = _r.prefix_invalidation_alerted
    selected_model_ui = _r.selected_model_ui
    t_level = _r.t_level
    post_compaction_tokens, pre_compaction_tokens, compaction_delta_tokens = _compaction_metrics(
        alerts,
        compaction_seen=compaction_seen,
        post_compaction_planner_nodes=post_compaction_planner_nodes,
        pre_compaction_node=pre_compaction_node,
        image_attachment_count=image_attachment_count,
    )

    latest_turn_delta_tokens = 0
    if len(recent_turns) >= 2 and (not compaction_seen or len(post_compaction_planner_nodes) >= 2):
        latest_turn_delta_tokens = recent_turns[-1]["total_context_tokens"] - recent_turns[-2]["total_context_tokens"]
        if latest_turn_delta_tokens >= 10000:
            prev_sig_str = _tool_signature(planner_nodes[1]) if len(planner_nodes) >= 2 else ""
            spike_tool = prev_sig_str.split(":", 1)[0] if prev_sig_str else ""
            via = f" (via {spike_tool})" if spike_tool else ""
            alerts.append(
                f"Context spike: +{latest_turn_delta_tokens:,} tokens in the last turn{via}. "
                "Slice large file reads (StartLine/EndLine) or filter command output (rg/head) to prevent bloat."
            )

    subagent_rollup = (
        summarize_subagents_rollup(
            transcript_path=path,
            conversation_id=resolved_conv_id,
        )
        if include_subagents
        else summarize_swarm_roster_lightweight(
            transcript_path=path,
            conversation_id=resolved_conv_id,
        )
    )

    latest_created_at = str(_node_created_at(latest))
    latest_turn_ts = _parse_iso_ts(latest_created_at)
    total_session_ctx = total_session_inp + total_session_cached
    session_cache_hit_pct = round((total_session_cached / total_session_ctx) * 100.0, 1) if total_session_ctx > 0 else 0.0
    # One formula for the tail window and for cached whole-session totals (input-side cost only).
    effective_cache_hit_pct = _effective_cache_hit_pct(total_actual_in_cost, total_uncached_in_cost, session_cache_hit_pct)
    if (
        not compaction_pending_turn
        and total_session_ctx >= 50_000
        and session_cache_hit_pct >= 80.0
        and effective_cache_hit_pct < 50.0
    ):
        alerts.append(
            f"Effective cache efficiency is {effective_cache_hit_pct}% (vs {session_cache_hit_pct}% raw token hit) "
            "due to high-cost uncached input turns."
        )
    avg_tps = round(sum(tps_samples) / len(tps_samples), 1) if tps_samples else None
    avg_ttft_s = round(sum(ttft_samples) / len(ttft_samples), 3) if ttft_samples else None

    is_gemini_4 = any(k in model_name.lower() for k in ("hydrogen", "carbon", "argon", "neon", "gemini-4"))
    small_delta_rebill = bool(
        is_gemini_4
        and 0 < latest_turn_delta_tokens < 2050
        and total_context >= _cache_min_floor(model_name)
        and (cache_hit_pct < 90.0 or cached == 0)
    )
    small_delta_advisory = (
        f"Small turn delta (+{latest_turn_delta_tokens:,} tokens < 2,050) on Gemini 4; implicit cache may rebill uncached input."
        if small_delta_rebill
        else ""
    )

    char_sum = sum(raw_chars.values())
    if char_sum > 0 and total_context > 0:
        context_breakdown = {
            k: round((v / char_sum) * total_context)
            for k, v in raw_chars.items()
        }
    else:
        context_breakdown = {
            "system_rules": 0,
            "mcp_tools": 0,
            "skills": 0,
            "user_messages": total_context,
            "model_replies": 0,
            "tool_results": 0,
            "compaction_summary": 0,
            "subagents": 0,
        }
    context_breakdown["user_system"] = (
        context_breakdown["system_rules"]
        + context_breakdown["mcp_tools"]
        + context_breakdown["skills"]
        + context_breakdown["user_messages"]
    )

    burn_tokens_per_min, burn_cost_per_hour, burn_anomaly_multiplier = _burn_rate(recent_turns, latest_turn_cost)

    combined_session_cost = round(session_cost + float(subagent_rollup["subagent_cost_usd"]), 6)
    ann_title = ""
    ann_root: Path | None = None
    if resolved_conv_id and len(path.parents) >= 4:
        ann_title, _ = _read_annotation_pbtxt(path.parents[3], resolved_conv_id)
        ann_root = path.parents[4] if len(path.parents) >= 5 and path.parents[3].name == "brain" else path.parents[3]
    forked_from = _extract_forked_from(path, root=ann_root, conversation_id=resolved_conv_id)

    _rot = _assess_context_rot(
        alerts,
        large_tool_chars=large_tool_chars,
        large_tool_dumps=large_tool_dumps,
        read_file_counts=read_file_counts,
        context_breakdown=context_breakdown,
        total_context=total_context,
        compaction_ceiling=compaction_ceiling,
        compaction_pending_turn=compaction_pending_turn,
        warn_tokens=warn_tokens,
        urgent_tokens=urgent_tokens,
    )
    context_rot_pct = _rot.context_rot_pct
    repeated_reads_files = _rot.repeated_reads_files
    tool_output_tokens = _rot.tool_output_tokens
    tool_output_ratio_pct = _rot.tool_output_ratio_pct
    effective_window_pct = _rot.effective_window_pct
    signal_ratio_pct = _rot.signal_ratio_pct
    ruler_risk = _rot.ruler_risk
    context_rot_alerted = _rot.bloat_alerted

    mcp_server_breakdown = [
        {"name": srv, "tokens": tok}
        for srv, tok in sorted(mcp_server_tokens.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
    ]

    # Tool ROI & thrashing summary
    effective_error_turns = max(roi_error_turns, tool_result_error_count)
    roi_denom = roi_tool_turns if roi_tool_turns > 0 else tool_result_count
    roi_error_rate = round(min(1.0, effective_error_turns / max(1, roi_denom)), 3) if roi_denom > 0 else 0.0
    roi_edit_ratio = round(roi_edit_turns / max(1, roi_tool_turns), 3) if roi_tool_turns > 0 else 0.0
    sig_counts = {s: recent_sigs.count(s) for s in set(recent_sigs)}
    thrashing_detected = consec_sig >= 4 or any(cnt >= 3 for cnt in sig_counts.values())
    repeated_tool = ""
    if sig_counts:
        top_sig, top_cnt = max(sig_counts.items(), key=lambda kv: kv[1])
        if top_cnt >= 3:
            repeated_tool = top_sig.split(":", 1)[0]

    # Agentic pattern classification and guardrails: anomalies, orchestration pattern, tiering advisory.
    _r = _classify_agentic_patterns(
        _scan,
        _tw,
        alerts=alerts,
        compaction_pending_turn=compaction_pending_turn,
        context_breakdown=context_breakdown,
        context_rot_alerted=context_rot_alerted,
        effective_error_turns=effective_error_turns,
        mcp_server_breakdown=mcp_server_breakdown,
        model_name=model_name,
        prefix_invalidation_alerted=prefix_invalidation_alerted,
        repeated_streak=repeated_streak,
        repeated_tool=repeated_tool,
        session_cost=session_cost,
        subagent_rollup=subagent_rollup,
        t_level=t_level,
        thrashing_detected=thrashing_detected,
        total_context=total_context,
        gap_threshold=gap_threshold,
    )
    anomalies = _r.anomalies
    concurrent_subagents = _r.concurrent_subagents
    model_tiering_advisory = _r.model_tiering_advisory
    orchestration_pattern = _r.orchestration_pattern
    swarm_pingpong = _r.swarm_pingpong
    raw_obs_compact = compaction_guides.get("observed_compaction_tokens")
    if raw_obs_compact and total_context <= int(raw_obs_compact):
        effective_compact_mark = int(raw_obs_compact)
        getting_heavy_tokens = int(compaction_guides.get("getting_heavy_tokens") or int(effective_compact_mark * 0.62))
    else:
        effective_compact_mark = compaction_ceiling
        getting_heavy_tokens = int(compaction_ceiling * 0.62)
    headroom_tokens = max(0, effective_compact_mark - total_context)
    fullness_tier = _fullness_tier(total_context, effective_compact_mark, getting_heavy_tokens)
    estimated_replies_left = _estimate_replies_left(recent_turns, headroom_tokens)
    why_changed = _compute_why_changed(
        recent_turns,
        latest_model_switch=latest_model_switch,
        gap_threshold=gap_threshold,
    )

    quota_reach_multiplier = (
        round((session_cost + session_savings) / session_cost, 2)
        if session_cost > 0
        else 1.0
    )

    result: dict[str, Any] = {
        "found": True,
        "conversation_id": resolved_conv_id,
        "title": ann_title or _extract_conversation_title(path),
        "path": str(path),
        "has_planner_data": True,
        "turn_count": session_turn_count,
        "model": model_name,
        "pricing_tier": pricing_tier,
        "thinking_level": _extract_thinking_level(model_name),
        "compaction_ceiling": compaction_ceiling,
        "native_context_limit": native_context_limit,
        "context_window_inferred": context_window_inferred,
        "total_context_tokens": total_context,
        "input_tokens": inp,
        "cache_read_tokens": cached,
        "output_tokens": out,
        "cache_hit_pct": cache_hit_pct,
        "session_cache_hit_pct": session_cache_hit_pct,
        "effective_cache_hit_pct": effective_cache_hit_pct,
        "server_cache_reset_suspected": server_cache_reset_suspected,
        "latest_turn_duration_s": latest_turn_duration_s,
        "latest_tps": latest_tps,
        "avg_tps": avg_tps,
        "latest_ttft_s": latest_ttft_s,
        "avg_ttft_s": avg_ttft_s,
        "context_breakdown": context_breakdown,
        "mcp_server_breakdown": mcp_server_breakdown,
        "context_rot": {
            "pct": context_rot_pct,
            "large_dumps": large_tool_dumps,
            "repeated_reads": repeated_reads_files,
            "tool_output_tokens": tool_output_tokens,
            "tool_output_ratio_pct": tool_output_ratio_pct,
            "effective_window_pct": effective_window_pct,
            "signal_ratio_pct": signal_ratio_pct,
            "ruler_risk": ruler_risk,
            "bloat_detected": context_rot_alerted,
        },
        "latest_turn_cost_usd": round(latest_turn_cost, 6),
        "latest_turn_penalty_usd": round(latest_turn_penalty, 6),
        "latest_turn_delta_tokens": latest_turn_delta_tokens,
        "blocked_planner_attempts": _scan.unbilled_planner_attempts,
        "small_delta_rebill": small_delta_rebill,
        "small_delta_advisory": small_delta_advisory,
        "session_cost_usd": round(session_cost, 6),
        "combined_session_cost_usd": combined_session_cost,
        "session_cache_savings_usd": round(session_savings, 6),
        "session_cache_write_surcharge_usd": round(_tw.session_write_surcharge, 6),
        "session_net_cache_savings_usd": round(session_savings - _tw.session_write_surcharge, 6),
        "projected_2027_write_surcharge_usd": round(_tw.session_projected_2027_write_surcharge, 6),
        "cache_discard_count": _tw.cache_discard_count,
        "rebilled_uncached_tokens": _tw.rebilled_uncached_tokens,
        "latest_cache_discard": _tw.latest_cache_discard,
        "quota_reach_multiplier": quota_reach_multiplier,
        "session_cold_cache_penalty_usd": round(session_cold_penalty, 6),
        "burn_tokens_per_min": burn_tokens_per_min,
        "burn_cost_per_hour": burn_cost_per_hour,
        "burn_anomaly_multiplier": burn_anomaly_multiplier,
        "subagent_count": subagent_rollup["subagent_count"],
        "subagent_turns": subagent_rollup["subagent_turns"],
        "subagent_total_tokens": subagent_rollup.get("subagent_total_tokens", 0),
        "subagent_cost_usd": subagent_rollup["subagent_cost_usd"],
        "subagents": subagent_rollup["subagents"],
        "swarm_title": subagent_rollup.get("swarm_title", ""),
        "swarm_member_count": subagent_rollup.get("swarm_member_count", 0),
        "swarm_active_count": subagent_rollup.get("swarm_active_count", 0),
        "swarm_waiting_count": subagent_rollup.get("swarm_waiting_count", 0),
        "swarm_killed_count": subagent_rollup.get("swarm_killed_count", 0),
        "swarm_stopped_count": subagent_rollup.get("swarm_stopped_count", 0),
        "prefix_sharing": _summarize_prefix_sharing(subagent_rollup.get("subagents") or [], model_name),
        "best_fork_point": _recommend_best_fork_point(
            _tw.recent_turns,
            compaction_ceiling=compaction_ceiling,
            context_pct=round(100.0 * total_context / max(1, compaction_ceiling), 1),
            repeated_streak=repeated_streak,
            zero_cache_streak=zero_cache_streak,
        ),
        "inter_turn_gap_seconds": gap_seconds,
        "learned_gap_threshold_s": gap_threshold,
        "cache_ttl_cliff_s": int(max(float(DEFAULT_CACHE_TTL_CLIFF_S), float(gap_threshold))),
        "durable_cache_ttl_s": DEFAULT_DURABLE_SSD_TTL_S if is_durable_ssd_model(model_name) else None,
        "durable_ssd_hit": bool(
            _tw.latest_durable_ssd_hit and _tw.latest_durable_ssd_hit.get("turn") == len(chrono_nodes)
        ),
        "durable_ssd_hits": _tw.durable_ssd_hits,
        "latest_turn_created_at": latest_created_at,
        "latest_turn_ts": latest_turn_ts,
        "zero_cache_streak": zero_cache_streak,
        "steps_since_user_turn": steps_since_user,
        "repeated_tool_streak": repeated_streak,
        "search_grounding": {
            "calls": _scan.search_web_calls,
            "errors": _scan.search_web_errors,
            "rate_limited_429": _scan.search_web_429_count,
            "consecutive_429": _scan.search_web_429_streak,
            "status": (
                "rate_limited"
                if (_scan.search_web_429_streak >= 2 or _scan.search_web_429_count >= 3)
                else "ok"
            ),
        },
        "model_switches": model_switches,
        "latest_model_switch": latest_model_switch,
        "selected_model_ui": selected_model_ui,
        "model_mismatch_detected": model_mismatch_detected,
        "prefix_invalidation_detected": prefix_invalidation_detected,
        "cache_miss_attribution": cache_miss_attribution,
        "tool_roi_summary": {
            "tool_turns": roi_tool_turns,
            "edit_turns": roi_edit_turns,
            "edit_ratio": roi_edit_ratio,
            "error_turns": effective_error_turns,
            "error_rate": roi_error_rate,
            "thrashing_detected": thrashing_detected,
            "repeated_tool": repeated_tool,
        },
        "idle_30m_wakeup_detected": idle_30m_wakeup_detected,
        "interrupted_subagent_resume_detected": interrupted_subagent_resume_detected,
        "compaction_detected": compaction_seen,
        "compaction_pending_turn": compaction_pending_turn,
        "compaction_count": compaction_count,
        "compaction_event_key": _compaction_event_key(
            _scan.compaction_node, pre_compaction_node, manual=_scan.compaction_trigger == "manual"
        ),
        "pre_compaction_tokens": pre_compaction_tokens,
        "post_compaction_tokens": post_compaction_tokens,
        "compaction_delta_tokens": compaction_delta_tokens,
        "image_attachment_count": image_attachment_count,
        "orchestration_pattern": orchestration_pattern,
        "anomalies": anomalies,
        "react_error_streak": react_error_streak,
        "concurrent_subagents": concurrent_subagents,
        "swarm_pingpong": swarm_pingpong,
        "model_tiering_advisory": model_tiering_advisory,
        "alerts": alerts,
        "degraded": degraded,
        "compaction_guides": compaction_guides,
        "fullness_tier": fullness_tier,
        "headroom_tokens": headroom_tokens,
        "estimated_replies_left": estimated_replies_left,
        "why_changed": why_changed,
        "recent_turns": list(reversed(recent_turns[-40:])),
    }
    if forked_from:
        result["forked_from"] = forked_from
    inline_media_count = int(getattr(_scan, "inline_media_count", 0) or 0)
    inline_media_bytes = int(getattr(_scan, "inline_media_bytes", 0) or 0)
    if inline_media_count > 0 or inline_media_bytes > 0:
        result["inline_media_count"] = inline_media_count
        result["inline_media_bytes"] = inline_media_bytes
    model_deprecation = pc.get_model_deprecation_info(model_name)
    if model_deprecation:
        result["model_deprecation"] = model_deprecation
        alerts.append(model_deprecation["message"])
    claude_subagents = [
        str(s.get("name") or s.get("role") or s.get("conversation_id", "")[:8])
        for s in (subagent_rollup.get("subagents") or [])
        if "claude" in str(s.get("model") or "").lower() and str(s.get("status") or "").lower() != "killed"
    ]
    if claude_subagents:
        alerts.append(
            f"Subagent/swarm on Claude ({', '.join(claude_subagents[:4])}) — Claude's 5h pool is ~15-50x smaller "
            "than Gemini 4; pin workers to Gemini 4 Hydrogen/Neon."
        )

    if include_quota:
        _attach_quota(result, alerts, degraded)

    health_status = _health_status(
        total_context=total_context,
        urgent_tokens=urgent_tokens,
        bloat_threshold=bloat_threshold,
        alerts=alerts,
        anomalies=anomalies,
        ruler_risk=ruler_risk,
    )
    result["context_health_summary"] = {
        "status": health_status,
        "cache_miss_cause": cache_miss_attribution["cause"] if cache_miss_attribution else None,
        "cache_miss_is_latest": bool(cache_miss_attribution and cache_miss_attribution.get("is_latest_turn")),
        "thrashing_detected": thrashing_detected,
        "tool_output_ratio_pct": tool_output_ratio_pct,
        "context_rot_pct": context_rot_pct,
        "ruler_risk": ruler_risk,
        "alert_count": len(alerts),
        "anomaly_count": len(anomalies),
        "degraded": bool(degraded),
    }
    return result


_USER_REQ_RE = re.compile(r"<USER_REQUEST>([\s\S]*?)</USER_REQUEST>")
_EDIT_TOOL_NAMES = {"write_file", "edit_file", "Write", "Edit", "replace_file_content", "multi_replace_file_content"}
_WAIT_TOOL_NAMES = {"manage_task", "schedule"}


def _is_non_user_header(raw_str: str) -> bool:
    stripped = raw_str.lstrip()
    low = stripped.lower()
    return (
        stripped.startswith(("[Message]", "[Notice]"))
        or low.startswith("<system_message>")
        or "resuming from a compaction" in low
        or "sender=" in low[:120]
    )


def extract_handoff_context(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_nodes: int = 160,
) -> dict[str, Any]:
    """Auto-extract latest user goal and recently edited files from transcript.jsonl."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
    )
    if path is None:
        return {"goal_summary": "", "files_touched": []}

    goal = ""
    files: list[str] = []
    seen_files: set[str] = set()
    scanned = 0

    for node in iter_jsonl_backward(path):
        scanned += 1
        ntype = node.get("type")
        if not goal and ntype in ("USER_INPUT", "USER_EXPLICIT"):
            raw = node.get("content") or node.get("text") or ""
            if isinstance(raw, list):
                raw = "\n".join(str(x.get("text") or "") for x in raw if isinstance(x, dict))
            raw_str = str(raw)
            if not _is_non_user_header(raw_str):
                m = _USER_REQ_RE.search(raw_str)
                candidate = (m.group(1).strip() if m else raw_str).strip()[:300]
                if candidate:
                    goal = redact_secrets(candidate)
        elif ntype == "PLANNER_RESPONSE":
            for tc in node.get("tool_calls") or node.get("toolCalls") or []:
                if not isinstance(tc, dict):
                    continue
                if (tc.get("name") or tc.get("toolName")) in _EDIT_TOOL_NAMES:
                    args = tc.get("arguments") or tc.get("args") or {}
                    if isinstance(args, dict):
                        fp = _tool_arg_str(args.get("Path") or args.get("path") or args.get("TargetFile") or args.get("file_path"))
                        if fp:
                            redacted_fp = redact_secrets(fp)
                            if redacted_fp not in seen_files:
                                seen_files.add(redacted_fp)
                                files.append(redacted_fp)
        if scanned >= max_nodes:
            break

    return {"goal_summary": goal, "files_touched": files[:15]}


def audit_rule_bloat(workspace_path: str | None = None) -> dict[str, Any]:
    """Measure char footprint of GEMINI.md / .agents/rules / AGENTS.md (#203208)."""
    return sb.audit_rule_bloat(workspace_path)


def audit_tool_bloat(workspace_path: str | None = None) -> dict[str, Any]:
    """Measure configured MCP server/tool schema footprint across user & workspace configs."""
    return sb.audit_tool_bloat(candidate_antigravity_homes, workspace_path)


def pattern_state_path() -> Path:
    for base in candidate_antigravity_homes():
        if base.is_dir():
            return base / "agy_scope_pattern_state.json"
    base = Path.home() / ".gemini" / "antigravity-insiders"
    base.mkdir(parents=True, exist_ok=True)
    return base / "agy_scope_pattern_state.json"


def write_pattern_state(
    metrics: dict[str, Any],
    *,
    state_file: Path | None = None,
) -> Path | None:
    """Atomically persist compact per-conversation orchestration & anomaly telemetry."""
    conv_id = str(metrics.get("conversation_id") or "").strip()
    if not conv_id or not metrics.get("found"):
        return None
    target = state_file or pattern_state_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    with sl.file_lock(str(target) + ".lock"):
        existing: dict[str, Any] = {}
        try:
            if target.is_file() and not target.is_symlink():
                loaded = json.loads(target.read_text(encoding="utf-8", errors="replace"))
                if isinstance(loaded, dict):
                    existing = loaded
        except Exception:
            existing = {}

        convs = existing.get("conversations")
        if not isinstance(convs, dict):
            convs = {}

        now_ts = round(time.time(), 3)
        cma = metrics.get("cache_miss_attribution") if isinstance(metrics.get("cache_miss_attribution"), dict) else {}
        troi = metrics.get("tool_roi_summary") if isinstance(metrics.get("tool_roi_summary"), dict) else {}
        crot = metrics.get("context_rot") if isinstance(metrics.get("context_rot"), dict) else {}
        convs[conv_id] = {
            "conversation_id": conv_id,
            "orchestration_pattern": metrics.get("orchestration_pattern", "single_agent"),
            "anomalies": list(metrics.get("anomalies") or []),
            "react_error_streak": _safe_int(metrics.get("react_error_streak")),
            "concurrent_subagents": _safe_int(metrics.get("concurrent_subagents")),
            "swarm_pingpong": bool(metrics.get("swarm_pingpong")),
            "cache_miss_cause": cma.get("cause"),
            "zero_cache_streak": _safe_int(metrics.get("zero_cache_streak")),
            "thrashing_detected": bool(troi.get("thrashing_detected")),
            "context_rot_pct": _safe_float(crot.get("pct")),
            "tool_output_ratio_pct": _safe_float(crot.get("tool_output_ratio_pct")),
            "ruler_risk": str(crot.get("ruler_risk") or "low"),
            "model": str(metrics.get("model") or ""),
            "thinking_level": str(metrics.get("thinking_level") or ""),
            "total_context_tokens": _safe_int(metrics.get("total_context_tokens")),
            "cache_hit_pct": _safe_float(metrics.get("cache_hit_pct")),
            "model_tiering_advisory": str(metrics.get("model_tiering_advisory") or ""),
            "swarm_title": str(metrics.get("swarm_title") or ""),
            "swarm_member_count": _safe_int(metrics.get("swarm_member_count")),
            "swarm_active_count": _safe_int(metrics.get("swarm_active_count")),
            "swarm_waiting_count": _safe_int(metrics.get("swarm_waiting_count")),
            "swarm_killed_count": _safe_int(metrics.get("swarm_killed_count")),
            "swarm_stopped_count": _safe_int(metrics.get("swarm_stopped_count")),
            "swarm_roster": [
                {
                    "conversation_id": str(s.get("conversation_id") or ""),
                    "name": str(s.get("name") or ""),
                    "role": str(s.get("role") or "worker"),
                    "kind": str(s.get("kind") or "subagent"),
                    "status": str(s.get("status") or ""),
                    "phase": str(s.get("phase") or ""),
                    "wake_mode": str(s.get("wake_mode") or ""),
                    "workspace_mode": str(s.get("workspace_mode") or "inherit"),
                    "model": str(s.get("model") or ""),
                    "turns": _safe_int(s.get("turns")),
                    "tokens": _safe_int(s.get("tokens")),
                    "cost_usd": _safe_float(s.get("cost_usd")),
                    "killed": bool(s.get("killed")),
                    "waiting": bool(s.get("waiting")),
                }
                for s in (metrics.get("subagents") or [])
                if isinstance(s, dict)
            ],
            "updated_at": now_ts,
        }
        if len(convs) > 20:
            sorted_items = sorted(
                convs.items(),
                key=lambda kv: _safe_float(kv[1].get("updated_at")) if isinstance(kv[1], dict) else 0.0,
                reverse=True,
            )[:20]
            convs = dict(sorted_items)

        payload = {
            "updated_at": now_ts,
            "latest_conversation_id": conv_id,
            "conversations": convs,
        }
        if not _atomic_write_json(target, payload, prefix=".cg_pattern_", indent=2):
            return None
        return target


_LEDGER_TTL_S = sl._LEDGER_TTL_S


def _ledger_path() -> Path:
    """Killed-subagent ledger location; resolving it never creates directories (writers mkdir themselves)."""
    return sl._ledger_path(candidate_antigravity_homes, create=False)


def _load_ledger(target: Path) -> dict[str, float]:
    """Return {id: recorded_ts}. Accepts the legacy list format; drops expired entries."""
    return sl._load_ledger(target)


def record_killed_subagents(ids: list[str], ledger_file: Path | None = None) -> None:
    """Persist killed subagent IDs (with timestamp, 7-day TTL) under an exclusive file lock."""
    target = ledger_file or _ledger_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    sl.record_killed_subagents(
        ids,
        candidate_antigravity_homes,
        _atomic_write_json,
        ledger_file=target,
    )


def is_killed_subagent(conversation_id: str | None, ledger_file: Path | None = None) -> bool:
    # Read path: _ledger_path() resolves with create=False, so a lookup never makes directories.
    return sl.is_killed_subagent(
        conversation_id,
        candidate_antigravity_homes,
        ledger_file=ledger_file or _ledger_path(),
    )


_SUBAGENT_ID_RE = re.compile(r'\\?"(?:conversationId|conversation_id)\\?"\s*:\s*\\?"([a-zA-Z0-9_-]{6,})\\?"')
_SUBAGENT_SENDER_RE = re.compile(
    r"\bsender=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?![/\w-])",
    re.IGNORECASE,
)


def has_swarm_members_file(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
) -> bool:
    """Fast check whether a sibling .system_generated/swarm/members.json exists."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
        auto_discover=False,
    )
    if path is None or len(path.parents) < 2:
        return False
    swarm_dir = path.parents[1] / "swarm"
    members_file = swarm_dir / "members.json"
    if swarm_dir.is_symlink() or members_file.is_symlink() or not members_file.is_file():
        return False
    try:
        return members_file.resolve().is_relative_to(path.parents[1].resolve())
    except OSError:
        return False


def _classify_member_status(
    s_info: dict[str, Any] | None,
    *,
    is_killed: bool,
    is_finished: bool = False,
) -> tuple[str, bool]:
    """Return normalized (status, is_waiting) where status is working|waiting|killed|stopped|finished."""
    if is_killed:
        return "killed", False
    if not s_info:
        if is_finished:
            return "finished", False
        return "working", False
    phase = str(s_info.get("phase") or "").strip().upper()
    desired = str(s_info.get("desired_state") or "").strip().upper()
    wake_mode = str(s_info.get("wake_mode") or "").strip().lower()
    if s_info.get("killed") or phase == "KILLED" or desired == "KILLED":
        return "killed", False
    if phase in ("STOPPED", "EXITED", "DISCONNECTED", "INACTIVE") or (not phase and desired == "STOPPED"):
        return "stopped", False
    if wake_mode in ("mentions", "anything", "all", "waiting"):
        return "waiting", True
    return "working", False


def _is_colliding_subagent(s: dict[str, Any]) -> bool:
    """Return True when a subagent/worker is actively working in shared 'inherit' workspace mode."""
    if s.get("killed"):
        return False
    if s.get("kind") == "swarm":
        return (
            str(s.get("phase") or "").strip().upper() == "RUNNING"
            and str(s.get("wake_mode") or "").strip().lower() == "working"
            and str(s.get("workspace_mode") or "inherit").strip().lower() == "inherit"
        )
    return (
        str(s.get("status") or "working").strip().lower() == "working"
        and str(s.get("phase") or "RUNNING").strip().upper() != "DONE"
        and str(s.get("workspace_mode") or "inherit").strip().lower() == "inherit"
    )


def _swarm_status_counts(subagents: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "swarm_active_count": 0,
        "swarm_waiting_count": 0,
        "swarm_killed_count": 0,
        "swarm_stopped_count": 0,
    }
    for s in subagents:
        st = str(s.get("status") or "").lower()
        if st == "working":
            counts["swarm_active_count"] += 1
        elif st == "waiting":
            counts["swarm_waiting_count"] += 1
        elif st == "killed":
            counts["swarm_killed_count"] += 1
        elif st == "stopped":
            counts["swarm_stopped_count"] += 1
    return counts


def extract_swarm_members_from_transcript(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
) -> tuple[str, dict[str, dict[str, Any]]]:
    """Read sibling .system_generated/swarm/members.json for swarm worker conversation IDs and roster names."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
    )
    if path is None or len(path.parents) < 2:
        return "", {}

    resolved_cid = conversation_id
    if not resolved_cid and len(path.parents) >= 3 and path.parents[1].name == ".system_generated":
        resolved_cid = path.parents[2].name

    swarm_dir = path.parents[1] / "swarm"
    members_file = swarm_dir / "members.json"
    if swarm_dir.is_symlink() or members_file.is_symlink() or not members_file.is_file():
        return "", {}
    try:
        resolved_parent = path.parents[1].resolve()
        resolved_members = members_file.resolve()
        if not resolved_members.is_relative_to(resolved_parent):
            return "", {}
        data = json.loads(resolved_members.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return "", {}

    if not isinstance(data, dict):
        return "", {}

    swarm_title = str(data.get("title") or "").strip()
    raw_members = data.get("members")
    if not isinstance(raw_members, dict):
        return swarm_title, {}

    by_cid: dict[str, dict[str, Any]] = {}
    for member_name, info in raw_members.items():
        if not isinstance(info, dict):
            continue
        cid = str(info.get("conversation_id") or info.get("conversationId") or "").strip()
        if not cid or not _VALID_CONV_ID_RE.match(cid) or (resolved_cid and cid == resolved_cid):
            continue
        by_cid[cid] = {
            "name": str(member_name),
            "role": str(info.get("role") or "worker"),
            "killed": bool(info.get("killed", False)),
            "desired_state": str(info.get("desired_state") or ""),
            "phase": str(info.get("phase") or ""),
            "wake_mode": str(info.get("wake_mode") or ""),
            "workspace_mode": str(info.get("workspace_mode") or "inherit"),
            "model": str(info.get("applied_model") or info.get("model") or info.get("desired_model") or ""),
            "wait_since": _safe_int(info.get("wait_since")),
        }
    return swarm_title, by_cid


def extract_swarm_board_stats(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Read sibling .system_generated/swarm/board.jsonl for message count and latest activity timestamp."""
    empty = {
        "board_message_count": 0,
        "board_last_ts": "",
        "board_agents": [],
        "board_agent_counts": {},
        "board_events": [],
    }
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
    )
    if path is None or len(path.parents) < 2:
        return empty
    swarm_dir = path.parents[1] / "swarm"
    board_file = swarm_dir / "board.jsonl"
    if swarm_dir.is_symlink() or board_file.is_symlink() or not board_file.is_file():
        return empty
    try:
        resolved_parent = path.parents[1].resolve()
        resolved_board = board_file.resolve()
        if not resolved_board.is_relative_to(resolved_parent):
            return empty
    except OSError:
        return empty

    msg_count = 0
    last_ts = ""
    agents: list[str] = []
    seen_agents: set[str] = set()
    agent_counts: dict[str, int] = {}
    board_events: list[tuple[float, str]] = []
    try:
        with resolved_board.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx >= 5000:
                    break
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    continue
                if not isinstance(rec, dict):
                    continue
                msg_count += 1
                ts = str(rec.get("time") or rec.get("timestamp") or "")
                if ts:
                    last_ts = ts
                ag = str(rec.get("agent") or "").strip()
                if ag:
                    agent_counts[ag] = agent_counts.get(ag, 0) + 1
                    if ag not in seen_agents:
                        seen_agents.add(ag)
                        agents.append(ag)
                    if ts:
                        ts_epoch = _parse_iso_ts(ts) or 0.0
                        if ts_epoch > 0:
                            board_events.append((ts_epoch, ag))
    except OSError:
        return empty
    return {
        "board_message_count": msg_count,
        "board_last_ts": last_ts,
        "board_agents": agents,
        "board_agent_counts": agent_counts,
        "board_events": board_events,
    }


def summarize_swarm_roster_lightweight(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Read only sibling .system_generated/swarm/members.json without scanning child transcripts."""
    swarm_title, swarm_members = extract_swarm_members_from_transcript(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
    )
    board_stats = extract_swarm_board_stats(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
    )
    if not swarm_members:
        return {
            "subagent_count": 0,
            "subagent_turns": 0,
            "subagent_total_tokens": 0,
            "subagent_cost_usd": 0.0,
            "subagents": [],
            "swarm_title": swarm_title,
            "swarm_member_count": 0,
            "swarm_active_count": 0,
            "swarm_waiting_count": 0,
            "swarm_killed_count": 0,
            "swarm_stopped_count": 0,
            "swarm_board_messages": board_stats["board_message_count"],
            "swarm_board_last_ts": board_stats["board_last_ts"],
        }

    subagents: list[dict[str, Any]] = []
    for cid, s_info in swarm_members.items():
        is_killed = is_killed_subagent(cid) or bool(
            s_info.get("killed")
            or str(s_info.get("phase") or "").upper() == "KILLED"
            or str(s_info.get("desired_state") or "").upper() == "KILLED"
        )
        status, is_waiting = _classify_member_status(s_info, is_killed=is_killed)
        subagents.append(
            {
                "conversation_id": cid,
                "name": s_info["name"],
                "role": s_info["role"],
                "kind": "swarm",
                "status": status,
                "phase": s_info.get("phase", ""),
                "wake_mode": s_info.get("wake_mode", ""),
                "workspace_mode": s_info.get("workspace_mode", "inherit"),
                "turns": 0,
                "tokens": 0,
                "latest_context_tokens": 0,
                "cache_hit_pct": 0.0,
                "cost_usd": 0.0,
                "killed": is_killed,
                "waiting": is_waiting,
                "thrashing": False,
                "error_turns": 0,
                "model": s_info.get("model", ""),
            }
        )
    counts = _swarm_status_counts(subagents)
    return {
        "subagent_count": len(subagents),
        "subagent_turns": 0,
        "subagent_total_tokens": 0,
        "subagent_cost_usd": 0.0,
        "subagents": subagents,
        "swarm_title": swarm_title,
        "swarm_member_count": len(swarm_members),
        **counts,
    }


def is_subagent_session(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> bool:
    """Detect whether a hook invocation belongs to a spawned subagent or swarm worker."""
    p = payload or {}
    if p.get("isSubagent") or (p.get("agentId") and p.get("agentType")):
        return True
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
        auto_discover=False,
    )
    if path is None or not path.is_file():
        return False
    try:
        with path.open("rb") as fh:
            head = fh.read(16384).decode("utf-8", errors="replace")
        saw_any = False
        saw_system_only = True
        # JSONL records end at "\n"; splitlines() would also cut lines at raw U+0085/U+2028.
        for raw_line in head.split("\n"):
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            saw_any = True
            ntype = obj.get("type")
            nsrc = obj.get("source")
            content_str = str(obj.get("content") or "")
            if "[Message]" in content_str and "sender=" in content_str:
                return True
            if nsrc == "SYSTEM" and "[Message]" in content_str:
                return True
            if ntype in ("USER_INPUT", "USER_EXPLICIT") or nsrc == "USER_EXPLICIT":
                return False
            if ntype == "PLANNER_RESPONSE":
                return True
            if nsrc != "SYSTEM_SDK":
                saw_system_only = False
        if saw_any and saw_system_only and not str(p.get("lastUserInput") or "").strip():
            return True
    except OSError:
        pass
    return False


def _conv_id_from_transcript_path(path: Path) -> str:
    """<conv_id> from .../brain/<conv_id>/.system_generated/logs/transcript.jsonl ("" otherwise)."""
    try:
        if path.parent.name == "logs" and path.parents[1].name == ".system_generated":
            name = path.parents[2].name
            return name if _VALID_CONV_ID_RE.match(name) else ""
    except IndexError:
        pass
    return ""


def _is_parent_of(child_transcript: Path, candidate_id: str, child_id: str) -> bool:
    """True when ``candidate_id`` spawned ``child_id`` (brain/<candidate>/.system_generated/subagents/<child>.json)."""
    if not child_id or not candidate_id or not _VALID_CONV_ID_RE.match(candidate_id):
        return False
    try:
        brain_root = child_transcript.parents[3]
        return (brain_root / candidate_id / ".system_generated" / "subagents" / f"{child_id}.json").is_file()
    except (IndexError, OSError):
        return False


def extract_subagent_ids_from_transcript(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_nodes: int = 4000,
    swarm_members: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Scan parent transcript.jsonl and .system_generated/swarm/members.json for child conversation IDs."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
    )
    if path is None:
        return []

    found: list[str] = []
    self_id = conversation_id or _conv_id_from_transcript_path(path)
    seen: set[str] = {self_id} if self_id else set()
    if swarm_members is None:
        _, swarm_members = extract_swarm_members_from_transcript(
            transcript_path=path,
            conversation_id=conversation_id,
        )
    for cid in swarm_members:
        if cid != conversation_id and cid not in seen:
            seen.add(cid)
            found.append(cid)

    scanned = 0
    for node in iter_jsonl_backward(path):
        scanned += 1
        ntype = str(node.get("type") or "")
        if ntype in ("SYSTEM_MESSAGE", "USER_INPUT"):
            content = node.get("content") or node.get("text") or ""
            raw_txt = content if isinstance(content, str) else json.dumps(content, ensure_ascii=True)
            if "sender=" in raw_txt:
                for match in _SUBAGENT_SENDER_RE.findall(raw_txt):
                    if match != conversation_id and match not in seen:
                        seen.add(match)
                        # A subagent receives "[Message] sender=<parent>" from the agent that spawned
                        # it; that sender is our parent, not a child.
                        if not _is_parent_of(path, match, self_id):
                            found.append(match)
        elif ntype != "USER_EXPLICIT":
            raw_str = json.dumps(node, ensure_ascii=True)
            if (
                "invoke_subagent" in raw_str
                or "manage_subagents" in raw_str
                or "run_workflow" in raw_str
                or "Created the following subagent" in raw_str
            ):
                for match in _SUBAGENT_ID_RE.findall(raw_str):
                    if match != conversation_id and match not in seen:
                        seen.add(match)
                        found.append(match)
        if scanned >= max_nodes:
            break
    return found


def extract_subagent_roles_from_transcript(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_nodes: int = 4000,
) -> dict[str, dict[str, str]]:
    """Pair invoke_subagent toolCalls (Role, TypeName) with Created-subagent conversationIds."""
    path = find_transcript_path(
        conversation_id=conversation_id,
        transcript_path=str(transcript_path) if transcript_path else None,
    )
    if path is None:
        return {}
    tail_rev: list[dict[str, Any]] = []
    for idx, node in enumerate(iter_jsonl_backward(path)):
        if idx >= max_nodes:
            break
        tail_rev.append(node)
    roles: dict[str, dict[str, str]] = {}
    pending: list[dict[str, str]] = []
    for node in reversed(tail_rev):
        ntype = str(node.get("type") or "")
        if ntype == "PLANNER_RESPONSE":
            raw_tcs = node.get("toolCalls") or node.get("tool_calls") or []
            for tc in raw_tcs if isinstance(raw_tcs, list) else []:
                if not isinstance(tc, dict):
                    continue
                if str(tc.get("name") or "") == "invoke_subagent":
                    args = tc.get("arguments") or tc.get("args") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    if isinstance(args, dict):
                        pending.append(
                            {
                                "role": _tool_arg_str(args.get("Role") or args.get("role")),
                                "type_name": _tool_arg_str(args.get("TypeName") or args.get("type_name")),
                            }
                        )
        elif ntype in ("GENERIC", "TOOL_RESULT", "TOOL_RESPONSE"):
            raw_txt = node.get("text") or node.get("content") or ""
            txt = raw_txt if isinstance(raw_txt, str) else json.dumps(raw_txt, ensure_ascii=True)
            if "Created the following subagent" in txt or "conversationId" in txt:
                for match in _SUBAGENT_ID_RE.findall(txt):
                    if match != conversation_id and match not in roles:
                        meta = pending.pop(0) if pending else {"role": "", "type_name": ""}
                        if meta.get("role") or meta.get("type_name"):
                            roles[match] = meta
    return roles


def summarize_subagents_rollup(
    transcript_path: str | Path | None = None,
    conversation_id: str | None = None,
    *,
    max_subagents: int = 24,
) -> dict[str, Any]:
    """Aggregate turn count and estimated USD cost across child subagent and swarm worker transcripts."""
    try:
        import worker_health as _wh
    except Exception:
        _wh = None

    swarm_title, swarm_members = extract_swarm_members_from_transcript(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
    )
    board_stats = extract_swarm_board_stats(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
    )
    child_ids = extract_subagent_ids_from_transcript(
        transcript_path=transcript_path,
        conversation_id=conversation_id,
        swarm_members=swarm_members,
    )[:max_subagents]
    if not child_ids:
        return {
            "subagent_count": 0,
            "subagent_turns": 0,
            "subagent_total_tokens": 0,
            "subagent_cost_usd": 0.0,
            "subagents": [],
            "swarm_title": swarm_title,
            "swarm_member_count": len(swarm_members),
            "swarm_active_count": 0,
            "swarm_waiting_count": 0,
            "swarm_killed_count": 0,
            "swarm_stopped_count": 0,
            "swarm_board_messages": board_stats["board_message_count"],
            "swarm_board_last_ts": board_stats["board_last_ts"],
        }

    subagent_roles = (
        extract_subagent_roles_from_transcript(
            transcript_path=transcript_path,
            conversation_id=conversation_id,
        )
        if any(cid not in swarm_members for cid in child_ids)
        else {}
    )
    board_agent_counts = board_stats.get("board_agent_counts") or {}
    now_ts = time.time()

    count = 0
    turns = 0
    total_tokens = 0
    cost = 0.0
    subagents: list[dict[str, Any]] = []
    for cid in child_ids:
        s_info = swarm_members.get(cid)
        r_info = subagent_roles.get(cid) or {}
        cpath = find_transcript_path(conversation_id=cid, auto_discover=False)
        c_turns = 0
        c_tokens = 0
        c_cost = 0.0
        latest_ctx = 0
        latest_hit = 0.0
        latest_model = ""
        c_sigs: list[str] = []
        c_errors = 0
        c_nodes_rev: list[dict[str, Any]] = []
        if cpath is not None:
            for n_idx, node in enumerate(iter_jsonl_backward(cpath)):
                if n_idx >= 2000:
                    break
                c_nodes_rev.append(node)
                ntype = str(node.get("type") or "")
                if ntype == "PLANNER_RESPONSE" and not _is_unbilled_planner_node(node):
                    c_turns += 1
                    p_model = str(node.get("model") or "")
                    p_inp = _safe_int(node.get("input_tokens"))
                    p_cached = _safe_int(node.get("cache_read_tokens"))
                    p_out = _safe_int(node.get("output_tokens"))
                    c_tokens += p_inp + p_out
                    if c_turns == 1:
                        latest_ctx = p_inp + p_cached
                        latest_hit = round((p_cached / latest_ctx) * 100.0, 1) if latest_ctx > 0 else 0.0
                        latest_model = p_model
                    if c_turns <= 8:
                        sig = _tool_signature(node)
                        if sig:
                            c_sigs.append(sig)
                    t_cost, _, _ = estimate_turn_cost(p_model, p_inp, p_cached, p_out)
                    c_cost += t_cost
                elif ntype in ("TOOL_RESULT", "TOOL_RESPONSE", "GENERIC", "ERROR_MESSAGE"):
                    raw_txt = node.get("text") or node.get("content") or node.get("error") or ""
                    ntxt = raw_txt if isinstance(raw_txt, str) else json.dumps(raw_txt, ensure_ascii=True)
                    if ntype == "ERROR_MESSAGE" or _is_tool_failure_node(node, ntxt):
                        c_errors += 1
        if c_turns > 0 or s_info is not None:
            count += 1
            turns += c_turns
            total_tokens += c_tokens
            cost += c_cost
            is_killed = is_killed_subagent(cid) or bool(
                s_info
                and (
                    s_info.get("killed")
                    or str(s_info.get("phase") or "").upper() == "KILLED"
                    or str(s_info.get("desired_state") or "").upper() == "KILLED"
                )
            )
            is_finished = (
                s_info is None
                and not is_killed
                and _wh is not None
                and bool(c_nodes_rev)
                and _wh.worker_finished(list(reversed(c_nodes_rev)))
            )
            status, is_waiting = _classify_member_status(s_info, is_killed=is_killed, is_finished=is_finished)
            member_model = (s_info.get("model") if s_info else "") or latest_model
            last_active_age_s: int | None = None
            if c_nodes_rev:
                last_node_ts = _parse_iso_ts(c_nodes_rev[0].get("created_at") or c_nodes_rev[0].get("createdAt")) or 0.0
                if last_node_ts > 0:
                    last_active_age_s = max(0, int(now_ts - last_node_ts))
            if last_active_age_s is None and cpath is not None:
                try:
                    last_active_age_s = max(0, int(now_ts - cpath.stat().st_mtime))
                except OSError:
                    pass
            member_name = s_info["name"] if s_info else (r_info.get("role") or "")
            member_role = s_info["role"] if s_info else (r_info.get("type_name") or "subagent")
            subagents.append(
                {
                    "conversation_id": cid,
                    "name": member_name,
                    "role": member_role,
                    "kind": "swarm" if s_info else "subagent",
                    "status": status,
                    "phase": (
                        s_info.get("phase", "")
                        if s_info
                        else ("KILLED" if is_killed else ("DONE" if is_finished else "RUNNING"))
                    ),
                    "wake_mode": (
                        s_info.get("wake_mode", "")
                        if s_info
                        else ("working" if (not is_killed and not is_finished) else "")
                    ),
                    "workspace_mode": s_info.get("workspace_mode", "inherit") if s_info else "inherit",
                    "turns": c_turns,
                    "tokens": c_tokens,
                    "latest_context_tokens": latest_ctx,
                    "cache_hit_pct": latest_hit,
                    "cost_usd": round(c_cost, 6),
                    "killed": is_killed,
                    "waiting": is_waiting,
                    "thrashing": any(c_sigs.count(s) >= 3 for s in set(c_sigs)),
                    "error_turns": c_errors,
                    "model": member_model,
                    "last_active_age_s": last_active_age_s,
                    "board_post_count": _safe_int(board_agent_counts.get(member_name)) if s_info else 0,
                }
            )

    counts = _swarm_status_counts(subagents)
    return {
        "subagent_count": count,
        "subagent_turns": turns,
        "subagent_total_tokens": total_tokens,
        "subagent_cost_usd": round(cost, 6),
        "subagents": subagents,
        "swarm_title": swarm_title,
        "swarm_member_count": len(swarm_members),
        "swarm_board_messages": board_stats["board_message_count"],
        "swarm_board_last_ts": board_stats["board_last_ts"],
        **counts,
    }


def _dir_size_and_count(root: Path, max_entries: int = 2000) -> tuple[int, int, list[dict[str, Any]]]:
    """Return (total_bytes, item_count, top_children) safely bounded for fast local inspection."""
    return sb._dir_size_and_count(root, max_entries=max_entries)


def inspect_storage_bloat() -> dict[str, Any]:
    """Inspect disk footprint of Antigravity brain, browser_recordings, and conversations (read-only)."""
    return sb.inspect_storage_bloat(candidate_antigravity_homes)


def _normalize_qa_pool_list(raw_pools: Any) -> list[dict[str, Any]]:
    pools: list[dict[str, Any]] = []
    if not isinstance(raw_pools, list):
        return pools
    for item in raw_pools:
        if not isinstance(item, dict):
            continue
        name = str(
            item.get("poolName")
            or item.get("name")
            or item.get("pool")
            or item.get("label")
            or item.get("model")
            or item.get("id")
            or ""
        ).strip()
        rem = item.get("remainingPct")
        if rem is None:
            rem = item.get("remaining_pct")
        if rem is None:
            rem = item.get("pct")
        if rem is None:
            rem = item.get("remaining")
        if rem is None:
            frac = item.get("remainingFraction")
            if frac is None:
                frac = item.get("remaining_fraction")
            if frac is not None:
                try:
                    rem = float(frac) * 100.0
                except (TypeError, ValueError):
                    rem = 0.0
        if rem is None:
            rem = 0.0
        try:
            rem_pct = float(rem)
        except (TypeError, ValueError):
            rem_pct = 0.0
        reset_iso = str(item.get("resetTimeIso") or item.get("reset_time_iso") or item.get("resetTime") or "")
        pools.append({"name": name, "remainingPct": rem_pct, "resetTimeIso": reset_iso})
    return pools


def read_qa_quota_snapshot() -> dict[str, Any] | None:
    """Read the latest QA quota snapshot from qa_quota_snapshots.jsonl if present."""
    snap_path: Path | None = None
    for root in candidate_antigravity_homes():
        cand = root / "qa_quota_snapshots.jsonl"
        if cand.is_file():
            snap_path = cand
            break
    if snap_path is None:
        return None
    try:
        latest = next(iter_jsonl_backward(snap_path, initial_bytes=16384, max_bytes=65536), None)
    except OSError:
        return None
    if not isinstance(latest, dict):
        return None

    raw_pools = latest.get("quota_pools") or latest.get("quotaPools") or latest.get("pools") or []
    raw_weekly = latest.get("weekly_remaining_pools") or latest.get("weeklyPools") or latest.get("weekly_pools") or []
    pools = _normalize_qa_pool_list(raw_pools)
    weekly_pools = _normalize_qa_pool_list(raw_weekly)
    out: dict[str, Any] = {"quota_pools": pools, "raw": latest}
    if weekly_pools:
        out["weekly_remaining_pools"] = weekly_pools
    return out


def compute_top_context_eaters(
    transcript_path: str | Path | None,
    *,
    limit: int = 5,
    max_nodes: int = 160,
) -> list[dict[str, Any]]:
    """Attribute recent tool-output token bloat to exact files, commands, or tools."""
    if not transcript_path:
        return []
    path = Path(transcript_path)
    if not path.is_file():
        return []
    nodes: list[dict[str, Any]] = []
    for node in iter_jsonl_backward(path):
        nodes.append(node)
        if len(nodes) >= max_nodes:
            break
    nodes.reverse()

    by_label: dict[str, dict[str, Any]] = {}
    pending_calls: list[tuple[str, str]] = []
    for node in nodes:
        ntype = str(node.get("type") or "")
        if ntype == "PLANNER_RESPONSE":
            pending_calls = []
            for tc in node.get("toolCalls") or node.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                tname = str(tc.get("name") or tc.get("toolName") or "tool")
                targs = tc.get("args") or tc.get("arguments") or {}
                target = ""
                if isinstance(targs, dict):
                    raw_path = targs.get("Path") or targs.get("AbsolutePath") or targs.get("file_path") or targs.get("TargetFile")
                    raw_cmd = targs.get("CommandLine") or targs.get("command")
                    if raw_path:
                        cleaned_path = str(raw_path).strip().strip("\"'")
                        target = Path(cleaned_path).name if cleaned_path else ""
                    elif raw_cmd:
                        cmd_s = " ".join(str(raw_cmd).replace("\\n", " ").replace("\\t", " ").split())
                        target = cmd_s[:42] + ("…" if len(cmd_s) > 42 else "")
                label = f"{tname}: {target}" if target else tname
                pending_calls.append((tname, label))
        elif ntype in ("TOOL_RESPONSE", "TOOL_RESULT", "GENERIC") or "tool" in ntype.lower():
            raw_content = node.get("content") or node.get("text") or node.get("output") or ""
            ntext = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)
            est_tok = max(0, (len(ntext) + 3) // 4)
            if est_tok < 200:
                if pending_calls:
                    pending_calls.pop(0)
                continue
            if pending_calls:
                tname, label = pending_calls.pop(0)
            else:
                tname = str(node.get("tool_name") or node.get("toolName") or "tool_output")
                label = tname
            rec = by_label.setdefault(label, {"label": label, "tool": tname, "tokens": 0, "calls": 0})
            rec["tokens"] += est_tok
            rec["calls"] += 1

    ranked = sorted(by_label.values(), key=lambda r: (-int(r["tokens"]), r["label"]))
    return ranked[:limit]


def compute_personal_roi(days: int = 7, max_sessions: int = 25) -> dict[str, Any]:
    """Compute personal ROI (cache hit %, savings, cold penalty, heaviest sessions) over recent history."""
    cutoff_ts = time.time() - max(1, days) * 86400.0
    convs = list_recent_conversations(limit=max_sessions)
    total_turns = 0
    total_cost = 0.0
    total_savings = 0.0
    total_cold_penalty = 0.0
    weighted_hit_sum = 0.0
    weighted_hit_turns = 0
    heaviest: list[dict[str, Any]] = []
    sessions_analyzed = 0

    for c in convs:
        tpath = c.get("transcript_path")
        if not tpath:
            continue
        p = Path(tpath)
        try:
            if p.stat().st_mtime < cutoff_ts:
                continue
        except OSError:
            continue
        m = analyze_transcript(transcript_path=p, include_subagents=False, use_cooldowns=False, hook_mode=True)
        if not m.get("has_planner_data"):
            continue
        sessions_analyzed += 1
        s_turns = int(m.get("turn_count") or len(m.get("recent_turns") or []) or 1)
        total_turns += s_turns
        total_cost += float(m.get("session_cost_usd") or 0.0)
        total_savings += float(m.get("session_cache_savings_usd") or 0.0)
        s_cold = float(m.get("session_cold_cache_penalty_usd") or 0.0)
        total_cold_penalty += s_cold
        s_hit = float(m.get("session_cache_hit_pct") if m.get("session_cache_hit_pct") is not None else (m.get("cache_hit_pct") or 0.0))
        weighted_hit_sum += s_hit * s_turns
        weighted_hit_turns += s_turns
        heaviest.append({
            "conversation_id": m.get("conversation_id") or c.get("conversation_id") or "",
            "title": (m.get("title") or c.get("title") or "")[:60],
            "model": m.get("model") or "unknown",
            "total_context_tokens": int(m.get("total_context_tokens") or 0),
            "cache_hit_pct": round(s_hit, 1),
            "session_cost_usd": round(float(m.get("session_cost_usd") or 0.0), 4),
            "cold_penalty_usd": round(s_cold, 4),
        })

    avg_cache_hit = round(weighted_hit_sum / weighted_hit_turns, 1) if weighted_hit_turns > 0 else 0.0
    heaviest.sort(key=lambda r: (-r["session_cost_usd"], -r["total_context_tokens"]))
    return {
        "days": days,
        "sessions_analyzed": sessions_analyzed,
        "total_turns": total_turns,
        "avg_cache_hit_pct": avg_cache_hit,
        "total_cost_usd": round(total_cost, 4),
        "total_cache_savings_usd": round(total_savings, 4),
        "total_cold_penalty_usd": round(total_cold_penalty, 4),
        "heaviest_sessions": heaviest[:5],
    }


def format_statusline(metrics: dict[str, Any], style: str = "pill") -> str:
    """Render a compact 1-line statusline for Antigravity CLI / tmux / shells."""
    if not metrics.get("found") or not metrics.get("has_planner_data"):
        return "[AGY AGY Scope: no active transcript]"
    ctx = int(metrics.get("total_context_tokens") or 0)
    ceil = max(1, int(metrics.get("compaction_ceiling") or 200_000))
    pct = min(100, round((ctx / ceil) * 100))
    hit = float(metrics.get("cache_hit_pct") or 0.0)
    cost = float(metrics.get("session_cost_usd") or 0.0)
    tps = metrics.get("latest_tps")
    tps_str = f" | {tps} tok/s" if tps is not None else ""
    partial = " | partial" if metrics.get("degraded") else ""
    if style == "compact":
        return f"AGY {ctx // 1000}K/{ceil // 1000}K ({pct}%) | Cache {hit:.0f}% | ${cost:.3f}{partial}"
    if style == "bar":
        filled = round((pct / 100) * 10)
        bar = "#" * filled + "-" * (10 - filled)
        return f"[{bar}] {pct}% ({ctx:,}/{ceil:,}) | Cache {hit:.1f}%{tps_str} | ${cost:.3f}{partial}"
    return f"[AGY: {ctx:,}/{ceil:,} ({pct}%) | Cache {hit:.1f}%{tps_str} | ${cost:.4f}{partial}]"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="AGY Scope CLI telemetry")
    parser.add_argument("--conversation-id", default=None)
    parser.add_argument("--transcript-path", default=None)
    parser.add_argument("--statusline", action="store_true", help="Print 1-line statusline")
    parser.add_argument("--style", choices=("pill", "bar", "compact"), default="pill")
    parser.add_argument("--storage", action="store_true", help="Inspect Antigravity disk bloat")
    parser.add_argument("--roi", action="store_true", help="Print personal 7-day cache & cost ROI report")
    parser.add_argument("--days", type=int, default=7, help="Lookback window for --roi (default: 7)")
    parser.add_argument("--json", action="store_true", help="Output raw JSON")
    cli_args = parser.parse_args()

    if cli_args.storage:
        print(json.dumps(inspect_storage_bloat(), indent=2))
    elif cli_args.roi:
        roi = compute_personal_roi(days=cli_args.days)
        if cli_args.json:
            print(json.dumps(roi, indent=2))
        else:
            print(
                f"AGY Scope Personal ROI (last {roi['days']}d | {roi['sessions_analyzed']} sessions, {roi['total_turns']} turns)\n"
                f"  Avg Cache Hit:      {roi['avg_cache_hit_pct']}%\n"
                f"  Estimated Spend:    ${roi['total_cost_usd']:.4f}\n"
                f"  Saved via KV Cache: ${roi['total_cache_savings_usd']:.4f}\n"
                f"  Cold-Cache Penalty: ${roi['total_cold_penalty_usd']:.4f}"
            )
            if roi["heaviest_sessions"]:
                print("  Heaviest sessions:")
                for s in roi["heaviest_sessions"]:
                    label = s["title"] or s["conversation_id"][:10]
                    print(
                        f"    - {label}: ${s['session_cost_usd']:.4f} "
                        f"({s['total_context_tokens']:,}t, cache {s['cache_hit_pct']}%, cold ${s['cold_penalty_usd']:.4f})"
                    )
    else:
        res = analyze_transcript(
            transcript_path=cli_args.transcript_path,
            conversation_id=cli_args.conversation_id,
            auto_discover=True,
        )
        if cli_args.statusline:
            print(format_statusline(res, style=cli_args.style))
        else:
            print(json.dumps(res, indent=2))
