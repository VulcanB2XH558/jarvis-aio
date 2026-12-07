"""Local, persistent request guard for the subscription provider.

These are JARVIS safety ceilings, not OpenAI's actual plan limits.
All provider instances share one ledger. Never reserve on a failed write.
"""
from __future__ import annotations

import contextvars
from contextlib import contextmanager
import time

from .chatgpt_subscription import SubscriptionError, _locked, _private_read, _private_write

VALIDATED_VISION = frozenset({
    "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6.1-sol",
    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-luna",
})
PROVIDER = "chatgpt_subscription"
# Measured two-turn conversation latency, fastest first (7 Dec 2026).
CONVERSATION_ORDER = ("gpt-6-luna", "gpt-6.1-terra", "gpt-5.6-luna",
                      "gpt-6-sol", "gpt-6-astra", "gpt-6.2-astra",
                      "gpt-6.1-sol", "gpt-6.2-sol")


def conversation_models(models):
    """Prefer live benchmarked slugs without adding unavailable models."""
    available = list(dict.fromkeys(models))
    return [m for m in CONVERSATION_ORDER if m in available] + [
        m for m in available if m not in CONVERSATION_ORDER]


def conversation_default(models, current=None):
    """Preserve an explicit eligible selection; otherwise choose fastest tested."""
    if current in models:
        return current
    ordered = conversation_models(models)
    return ordered[0] if ordered else None

PRESET = {
    "llm_provider": PROVIDER, "model": "gpt-6.1-terra",
    "fast_provider": PROVIDER, "fast_model": "gpt-6-luna",
    "classifier_provider": PROVIDER, "classifier_model": "gpt-6-luna",
    "reasoning_provider": PROVIDER, "reasoning_model": "gpt-6.1-terra",
    "vision_provider": PROVIDER, "vision_model": "gpt-6-luna",
    "camera_reasoning_provider": PROVIDER, "camera_reasoning_model": "gpt-6.1-terra",
    "review_provider": PROVIDER, "review_model": "gpt-6.1-terra",
    "review_enabled": False,
}
DEFAULT_TOTAL = 100
DEFAULT_BACKGROUND = 20
DEFAULT_BACKGROUND_ENABLED = False
_INTERACTIVE = contextvars.ContextVar("jarvis_subscription_interactive", default=False)


@contextmanager
def interactive():
    token = _INTERACTIVE.set(True)
    try:
        yield
    finally:
        _INTERACTIVE.reset(token)


def is_interactive():
    return _INTERACTIVE.get()


async def async_inference_job(hass, target, *args):
    """Preserve the calling task's context across HA's executor boundary.

    A fresh context for every invocation keeps user-initiated inference distinct
    from background jobs. This does not grant interactive status to callers that
    do not already have it, and preserves correlation IDs for telemetry.
    """
    context = contextvars.copy_context()
    return await hass.async_add_executor_job(context.run, target, *args)


def _limit(config, key, default, maximum):
    try:
        value = int(config.get(key, default))
        return max(0, min(maximum, value))
    except (ValueError, TypeError):
        return default


def _state(path, now):
    if not path.exists():
        return {"requests": [], "blocked_until": 0, "reason": ""}
    state = _private_read(path)
    if not isinstance(state, dict) or not isinstance(state.get("requests"), list):
        raise SubscriptionError("Invalid subscription budget ledger; contact administrator")
    requests = []
    for event in state["requests"]:
        if not isinstance(event, list) or len(event) != 2 or type(event[1]) is not bool or not isinstance(event[0], (int, float)):
            raise SubscriptionError("Invalid subscription budget ledger; contact administrator")
        if event[0] > now - 86400:
            requests.append(event)
    state["requests"] = requests
    return state


def status(path, config, now=None):
    now = time.time() if now is None else now
    with _locked(path):
        state = _state(path, now)
        return {"used": len(state["requests"]), "background_used": sum(e[1] for e in state["requests"]),
                "limit": _limit(config, "subscription_daily_limit", DEFAULT_TOTAL, 1000),
                "background_limit": _limit(config, "subscription_background_limit", DEFAULT_BACKGROUND, 500),
                "background_enabled": config.get("subscription_background_enabled", False) is True,
                "blocked_until": state.get("blocked_until", 0), "reason": state.get("reason", "")}


def reserve(path, config, *, background, now=None, recovery_probe=False):
    now = time.time() if now is None else now
    with _locked(path):
        state = _state(path, now)
        if state.get("blocked_until", 0) > now and not recovery_probe:
            raise SubscriptionError("Subscription requests paused: " + str(state.get("reason", "cooldown")))
        if background and config.get("subscription_background_enabled", False) is not True:
            raise SubscriptionError("Subscription background requests disabled")
        total = _limit(config, "subscription_daily_limit", DEFAULT_TOTAL, 1000)
        bg = min(total, _limit(config, "subscription_background_limit", DEFAULT_BACKGROUND, 500))
        if len(state["requests"]) >= total:
            raise SubscriptionError("Local subscription 24-hour request budget exhausted")
        if background and sum(e[1] for e in state["requests"]) >= bg:
            raise SubscriptionError("Local subscription background request budget exhausted")
        state["requests"].append([now, background])
        _private_write(path, state)


def pause_on_failure(path, exc, now=None):
    now = time.time() if now is None else now
    msg = str(exc).lower()
    if "allowance" in msg or "http 429" in msg:
        duration, reason = 3600, "plan limit or rate limit"
    elif any(x in msg for x in ("http 401", "http 403", "must be authorized", "permission required",
                                 "invalid token response", "http 400", "credential file missing")):
        duration, reason = 900, "authorization or request rejected; check connection"
    elif any(x in msg for x in ("interrupted", "request failed", "http 5", "without completion")):
        duration, reason = 120, "connection interrupted"
    else:
        return
    with _locked(path):
        state = _state(path, now)
        if state.get("blocked_until", 0) < now + duration:
            state.update(blocked_until=now + duration, reason=reason)
            _private_write(path, state)


def clear_pause(path):
    """Only after an explicit successful admin connection test. Never reset counts."""
    with _locked(path):
        state = _state(path, time.time())
        state.update(blocked_until=0, reason="")
        _private_write(path, state)
