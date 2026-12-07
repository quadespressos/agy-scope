"""Model pricing, compaction ceilings, and turn-cost estimation for AGY Scope."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

# Estimated API-equivalent USD per 1M tokens: (input, cached_read, output, tier_label)
# Aligned with Google Gemini Developer API pricing (Dec 2026; 95% implicit cache discount on Gemini 4)
_MODEL_PRICING: list[tuple[tuple[str, ...], tuple[float, float, float, str]]] = [
    (("flash-lite", "flash_lite"), (0.10, 0.025, 0.40, "Flash Lite")),
    (("3.8-flash", "gemini-3.8-flash"), (0.75, 0.075, 3.75, "Gemini 3.8 Flash")),
    (("flash",), (0.30, 0.075, 2.50, "Flash")),
    (("carbon", "argon"), (4.00, 0.20, 20.00, "Gemini 4 Carbon/Argon")),
    (("neon",), (3.00, 0.15, 15.00, "Gemini 4 Neon")),
    (("hydrogen",), (1.50, 0.075, 7.50, "Gemini 4 Hydrogen")),
    (("gpt", "o1", "o3", "o4"), (2.50, 1.25, 10.00, "GPT / Reasoning")),
    (("pro", "gemini-4", "gemini-3", "gemini-2.5"), (1.25, 0.3125, 10.00, "Gemini Pro")),
    (("haiku",), (0.80, 0.08, 4.00, "Claude Haiku")),
    (("opus-4.5", "opus-4-5", "opus-4.6", "opus-4-6"), (5.00, 0.50, 25.00, "Claude Opus")),
    (("opus",), (15.00, 1.50, 75.00, "Claude Opus")),
    (("sonnet", "claude"), (3.00, 0.30, 15.00, "Claude Sonnet")),
]
_DEFAULT_PRICING = (1.50, 0.075, 7.50, "Gemini 4 Hydrogen")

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
    if any(k in m for k in ("flash-lite", "flash_lite", "flash")):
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
    for needles, rates in _load_custom_pricing(homes_fn) + _MODEL_PRICING:
        if any(n in m for n in needles):
            return rates
    return _DEFAULT_PRICING


def _extract_thinking_level(model: str) -> str:
    """Extract thinking_level suffix (minimal/low/medium/high/xhigh) from model id."""
    m = (model or "").lower()
    for lvl in ("xhigh", "minimal", "medium", "high", "low"):
        if m.endswith(f"-{lvl}") or m.endswith(f"_{lvl}"):
            return lvl
    return ""


def estimate_turn_cost(
    model: str,
    input_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    homes_fn: Callable[[], list[Path]],
) -> tuple[float, float, str]:
    """Return (cost_usd, cache_savings_usd, pricing_tier) for a single turn."""
    in_rate, cache_rate, out_rate, tier = _resolve_pricing(model, homes_fn)
    cost = (
        (max(0, input_tokens) * in_rate)
        + (max(0, cache_read_tokens) * cache_rate)
        + (max(0, output_tokens) * out_rate)
    ) / 1_000_000.0
    savings = (max(0, cache_read_tokens) * max(0.0, in_rate - cache_rate)) / 1_000_000.0
    return round(cost, 6), round(savings, 6), tier
