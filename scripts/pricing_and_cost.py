"""Model pricing, compaction ceilings, and turn-cost estimation for AGY Scope."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

# Estimated API-equivalent USD per 1M tokens: (input, cached_read, output, tier_label)
# Aligned with Google Gemini Developer API pricing (Dec 2026; 95% implicit cache discount on Gemini 4)
_MODEL_PRICING: list[tuple[tuple[str, ...], tuple[float, float, float, str]]] = [
    (("3.5-flash-lite", "3.5_flash_lite"), (0.30, 0.03, 2.50, "Gemini 3.5 Flash-Lite")),
    (("flash-lite", "flash_lite"), (0.10, 0.025, 0.40, "Flash Lite")),
    (("3.8-flash", "gemini-3.8-flash", "3.6-flash", "gemini-3.6-flash"), (0.75, 0.075, 3.75, "Gemini 3.8 Flash")),
    (("omni-1.2-flash", "gemini-omni-1.2-flash", "omni-flash"), (1.50, 0.15, 9.00, "Gemini Omni 1.2 Flash")),
    (("flash",), (0.30, 0.075, 2.50, "Flash")),
    (("4-live-translate", "gemini-4-live-translate"), (3.50, 0.35, 21.00, "Gemini 4 Live Translate")),
    (("4-live", "gemini-4-live"), (0.75, 0.075, 4.50, "Gemini 4 Live")),
    (("transcribe-live-1", "gemini-transcribe-live-1"), (2.50, 0.25, 15.00, "Gemini Transcribe Live 1")),
    (("transcribe-1", "gemini-transcribe-1"), (1.25, 0.125, 7.50, "Gemini Transcribe 1")),
    (("nano-banana-3", "gemini-nano-banana-3"), (1.50, 0.15, 7.50, "Gemini Nano Banana 3")),
    (("genie-4",), (1.50, 0.15, 9.00, "Genie 4")),
    (("carbon", "argon"), (4.00, 0.20, 20.00, "Gemini 4 Carbon/Argon")),
    (("neon",), (3.00, 0.15, 15.00, "Gemini 4 Neon")),
    (("hydrogen",), (1.50, 0.075, 7.50, "Gemini 4 Hydrogen")),
    (("gpt", "o1", "o3", "o4"), (2.50, 1.25, 10.00, "GPT / Reasoning")),
    (("pro", "gemini-4", "gemini-3", "gemini-2.5"), (1.25, 0.3125, 10.00, "Gemini Pro")),
]
_DEFAULT_PRICING = (1.50, 0.075, 7.50, "Gemini 4 Hydrogen")
_LOCAL_PRICING = (0.0, 0.0, 0.0, "Local / Self-Hosted ($0)")
_LOCAL_ENGINE_RE = re.compile(
    r"(?:^|/)(?:vllm|sglang|litert(?:-lm)?|ollama|llamacpp|llama\.cpp|local)\b|"
    r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?\b",
    re.IGNORECASE,
)


def is_local_model(model: str) -> bool:
    """Return True when the model/endpoint identifier refers to a local or self-hosted engine."""
    return bool(_LOCAL_ENGINE_RE.search(model or ""))

_DEPRECATED_MODELS: tuple[tuple[str, tuple[str, ...], dict[str, Any]], ...] = (
    (
        "gemini-4-argon",
        (),
        {
            "model": "gemini-4-argon",
            "status": "deprecated",
            "shutdown_date": "2026-12-15",
            "replacement": "gemini-4-carbon",
            "auto_routes": True,
            "message": (
                "gemini-4-argon is deprecated and shutting down on 2026-12-15 "
                "(auto-routes to gemini-4-carbon; consider gemini-4-neon for faster responses)."
            ),
        },
    ),
    (
        "gemini-2.5-pro",
        ("gemini-2.5-pro-preview-tts",),
        {
            "model": "gemini-2.5-pro",
            "status": "deprecated",
            "shutdown_date": "2026-12-01",
            "replacement": "gemini-3.8-flash",
            "auto_routes": True,
            "message": (
                "gemini-2.5-pro was deprecated on 2026-12-01 and automatically routes to gemini-3.8-flash."
            ),
        },
    ),
    (
        "gemini-2.5-flash",
        ("gemini-2.5-flash-lite", "gemini-2.5-flash-preview-tts"),
        {
            "model": "gemini-2.5-flash",
            "status": "deprecated",
            "shutdown_date": "2026-12-01",
            "replacement": "gemini-3.5-flash-lite",
            "auto_routes": True,
            "message": (
                "gemini-2.5-flash was deprecated on 2026-12-01 and automatically routes to gemini-3.5-flash-lite."
            ),
        },
    ),
    (
        "lyria-realtime-exp",
        (),
        {
            "model": "lyria-realtime-exp",
            "status": "deprecated",
            "shutdown_date": "2026-12-15",
            "replacement": "lyria-3.5",
            "auto_routes": False,
            "message": (
                "lyria-realtime-exp is deprecated and shutting down on 2026-12-15 "
                "(no auto-reroute; migrate to lyria-3.5 or lyria-3-clip-preview)."
            ),
        },
    ),
    (
        "gemini-2.5-flash-preview-tts",
        (),
        {
            "model": "gemini-2.5-flash-preview-tts",
            "status": "deprecated",
            "shutdown_date": "2026-12-18",
            "replacement": "gemini-3.8-flash-tts",
            "auto_routes": False,
            "message": (
                "gemini-2.5-flash-preview-tts is deprecated and shutting down on 2026-12-18 "
                "(no auto-reroute; migrate to gemini-3.8-flash-tts)."
            ),
        },
    ),
    (
        "gemini-2.5-pro-preview-tts",
        (),
        {
            "model": "gemini-2.5-pro-preview-tts",
            "status": "deprecated",
            "shutdown_date": "2026-12-18",
            "replacement": "gemini-3.8-flash-tts",
            "auto_routes": False,
            "message": (
                "gemini-2.5-pro-preview-tts is deprecated and shutting down on 2026-12-18 "
                "(no auto-reroute; migrate to gemini-3.8-flash-tts)."
            ),
        },
    ),
)

# Claude first-party API USD per 1M tokens, resolved by parsed (family, major, minor) version rather
# than exact model IDs. Versions not listed fall back to the family default, so a new Opus release lands
# on the current $5/$25 tier and only the explicit legacy entries keep the old $15/$75 price.
# Cache reads are 0.1x input unless listed; 5-minute cache writes are billed at 1.25x input.
_CLAUDE_FAMILY_DEFAULT: dict[str, tuple[float, float, float, str]] = {
    "opus": (5.00, 0.50, 25.00, "Claude Opus"),
    "sonnet": (3.00, 0.30, 15.00, "Claude Sonnet"),
    "haiku": (1.00, 0.10, 5.00, "Claude Haiku"),
    "fable": (10.00, 1.00, 50.00, "Claude Fable"),
    "mythos": (10.00, 1.00, 50.00, "Claude Mythos"),
}
_CLAUDE_VERSION_PRICING: dict[tuple[str, int, int], tuple[float, float, float, str]] = {
    # Legacy Opus (3, 4, 4.1): pre-4.5 pricing.
    ("opus", 3, 0): (15.00, 1.50, 75.00, "Claude Opus"),
    ("opus", 4, 0): (15.00, 1.50, 75.00, "Claude Opus"),
    ("opus", 4, 1): (15.00, 1.50, 75.00, "Claude Opus"),
    ("opus", 5, 5): (4.00, 0.20, 20.00, "Claude Opus"),
    ("sonnet", 5, 0): (2.00, 0.20, 10.00, "Claude Sonnet"),
    ("sonnet", 5, 5): (2.00, 0.20, 10.00, "Claude Sonnet"),
    ("haiku", 3, 0): (0.25, 0.025, 1.25, "Claude Haiku"),
    ("haiku", 3, 5): (0.80, 0.08, 4.00, "Claude Haiku"),
    ("haiku", 5, 5): (0.10, 0.01, 0.50, "Claude Haiku"),
    ("fable", 5, 1): (10.00, 0.25, 50.00, "Claude Fable"),
    ("mythos", 5, 1): (10.00, 0.25, 50.00, "Claude Mythos"),
}
CLAUDE_CACHE_WRITE_MULTIPLIER = 1.25
_CLAUDE_FAMILY_RE = "(opus|sonnet|haiku|fable|mythos)"
# Minor versions are 1-2 digits so dated snapshots (claude-opus-4-20250514) are not read as a minor.
_CLAUDE_NEW_STYLE_RE = re.compile(_CLAUDE_FAMILY_RE + r"[-_ ]?(\d{1,2})(?:[-_.](\d{1,2}))?(?!\d)")
_CLAUDE_OLD_STYLE_RE = re.compile(r"claude[-_ ]?(\d{1,2})(?:[-_.](\d{1,2}))?[-_ ]" + _CLAUDE_FAMILY_RE)
_CLAUDE_BARE_RE = re.compile(_CLAUDE_FAMILY_RE)


def parse_claude_version(model: str) -> tuple[str, int | None, int]:
    """Return (family, major, minor) for a Claude model id, or ("", None, 0) if not Claude.

    Handles new-style ids (claude-opus-4-5, claude-sonnet-5) and old-style ids (claude-3-5-haiku).
    """
    m = (model or "").lower()
    old = _CLAUDE_OLD_STYLE_RE.search(m)
    if old:
        return old.group(3), int(old.group(1)), int(old.group(2) or 0)
    new = _CLAUDE_NEW_STYLE_RE.search(m)
    if new:
        return new.group(1), int(new.group(2)), int(new.group(3) or 0)
    bare = _CLAUDE_BARE_RE.search(m)
    if bare:
        return bare.group(1), None, 0
    if "claude" in m:
        return "sonnet", None, 0
    return "", None, 0


def _resolve_claude_pricing(model: str) -> tuple[float, float, float, str] | None:
    family, major, minor = parse_claude_version(model)
    if not family:
        return None
    if major is not None:
        hit = _CLAUDE_VERSION_PRICING.get((family, major, minor))
        if hit is not None:
            return hit
    return _CLAUDE_FAMILY_DEFAULT[family]


def cache_write_multiplier(model: str) -> float:
    """Price multiplier (vs. uncached input) for cache-creation tokens; 1.0 where writes are not billed extra."""
    return CLAUDE_CACHE_WRITE_MULTIPLIER if parse_claude_version(model)[0] else 1.0


_EFFORT_LEVELS = ("xhigh", "minimal", "medium", "high", "low")
_EFFORT_SUFFIX_RE = re.compile(r"[-_](xhigh|minimal|medium|high|low)$", re.IGNORECASE)


def split_effort_suffix(model: str) -> tuple[str, str]:
    """Split a thinking-effort suffix off a model id: 'x-hydrogen-high' -> ('x-hydrogen', 'high').

    The single place effort suffixes are recognised ('-' or '_' separator, case-insensitive).
    """
    m = (model or "").strip()
    hit = _EFFORT_SUFFIX_RE.search(m)
    if not hit:
        return m, ""
    return m[: hit.start()], hit.group(1).lower()


def get_model_deprecation_info(model: str) -> dict[str, Any] | None:
    """Return deprecation metadata for sunsetting/deprecated Gemini models, or None if current."""
    raw = (model or "").strip().lower()
    for pfx in ("models/", "google/"):
        if raw.startswith(pfx):
            raw = raw[len(pfx):]
    raw = re.split(r"[@:]", raw, maxsplit=1)[0]
    base, _ = split_effort_suffix(raw)
    base = base.replace("_", "-")
    if not base:
        return None
    for prefix, exclusions, info in _DEPRECATED_MODELS:
        if any(base == ex or base.startswith(ex + "-") for ex in exclusions):
            continue
        if base == prefix or base.startswith(prefix + "-"):
            return dict(info)
    return None

_CUSTOM_PRICING_CACHE: dict[tuple[str, str], tuple[float, list[tuple[tuple[str, ...], tuple[float, float, float, str]]]]] = {}
_CUSTOM_PRICING_TTL_S = 30.0


def _load_custom_pricing(
    homes_fn: Callable[[], list[Path]],
) -> list[tuple[tuple[str, ...], tuple[float, float, float, str]]]:
    env_key = (os.environ.get("ANTIGRAVITY_HOME", ""), os.environ.get("GEMINI_HOME", ""))
    now = time.monotonic()
    cached_entry = _CUSTOM_PRICING_CACHE.get(env_key)
    if cached_entry is not None and (now - cached_entry[0]) < _CUSTOM_PRICING_TTL_S:
        return cached_entry[1]

    result: list[tuple[tuple[str, ...], tuple[float, float, float, str]]] = []
    for root in homes_fn():
        path = root / "agy_scope_pricing.json"
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out: list[tuple[tuple[str, ...], tuple[float, float, float, str]]] = []
                for k, v in raw.items():
                    if isinstance(v, (list, tuple)) and len(v) >= 3:
                        try:
                            rates = (float(v[0]), float(v[1]), float(v[2]))
                        except (TypeError, ValueError):
                            continue
                        label = str(v[3]) if len(v) >= 4 else f"Custom ({k})"
                        out.append(((str(k).lower(),), (*rates, label)))
                if out:
                    result = out
                    break
        except Exception:
            continue
    _CUSTOM_PRICING_CACHE[env_key] = (now, result)
    return result


def _compaction_ceiling_for_model(model: str) -> tuple[int, int]:
    """Return (effective_compaction_ceiling, native_context_limit) for a model family."""
    m = (model or "").lower()
    if is_local_model(m):
        native_limit = 1_048_576
        default_ceiling = 128_000
    elif any(k in m for k in ("flash-lite", "flash_lite", "flash")):
        native_limit = 1_048_576
        default_ceiling = 128_000
    elif any(k in m for k in ("opus", "sonnet", "claude", "gpt", "o1", "o3", "o4")):
        native_limit = 200_000
        default_ceiling = 200_000
    elif "argon" in m:
        native_limit = 1_048_576
        default_ceiling = 1_048_576
    elif any(k in m for k in ("hydrogen", "carbon", "neon", "pro", "gemini-4", "gemini-3", "gemini-2.5")):
        native_limit = 1_048_576
        default_ceiling = 512_000
    else:
        native_limit = 1_048_576
        default_ceiling = 200_000

    env_val = os.environ.get("AGY_COMPACTION_CEILING")
    if env_val is not None:
        try:
            return max(10_000, int(env_val)), native_limit
        except ValueError:
            pass
    return default_ceiling, native_limit


def _resolve_pricing(
    model: str,
    homes_fn: Callable[[], list[Path]],
) -> tuple[float, float, float, str]:
    """Return (input_rate, cached_read_rate, output_rate, tier_label) per 1M tokens."""
    m = (model or "").lower()
    for needles, rates in _load_custom_pricing(homes_fn):
        if any(n in m for n in needles):
            return rates
    if is_local_model(m):
        return _LOCAL_PRICING
    claude = _resolve_claude_pricing(m)
    if claude is not None:
        return claude
    for needles, rates in _MODEL_PRICING:
        if any(n in m for n in needles):
            return rates
    return _DEFAULT_PRICING


def _extract_thinking_level(model: str) -> str:
    """Extract thinking_level suffix (minimal/low/medium/high/xhigh) from model id."""
    return split_effort_suffix(model)[1]


def estimate_turn_cost(
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    homes_fn: Callable[[], list[Path]],
    cache_write_tokens: int = 0,
) -> tuple[float, float, str]:
    """Return (cost_usd, cache_savings_usd, pricing_tier) for a single turn.

    cache_write_tokens (cache-creation tokens, when the transcript reports them separately) are billed at
    cache_write_multiplier(model) x the input rate.
    """
    in_rate, cache_rate, out_rate, tier = _resolve_pricing(model, homes_fn)
    cost = (
        (max(0, input_tokens) * in_rate)
        + (max(0, cache_read_tokens) * cache_rate)
        + (max(0, cache_write_tokens) * in_rate * cache_write_multiplier(model))
        + (max(0, output_tokens) * out_rate)
    ) / 1_000_000.0
    savings = (max(0, cache_read_tokens) * max(0.0, in_rate - cache_rate)) / 1_000_000.0
    return round(cost, 6), round(savings, 6), tier
