"""OpenRouter LLM client: primary -> fallback chain with budget gates."""

import os
from typing import Any, Dict, List, Optional
from contextvars import ContextVar

from openai import OpenAI

from config import (
    AI_MAX_TOKENS,
    AI_TEMPERATURE,
    OPENROUTER_BASE_URL,
    OPENROUTER_FALLBACK_MODEL,
    OPENROUTER_PRIMARY_MODEL,
    SOURCE_CHAR_LIMIT,
)
from generation.json_recovery import recover_json
from generation.normalization import finalize_result
from generation.prompts import SYSTEM_PROMPT, build_user_prompt
from infra.logger import get_logger
from infra.metrics import calculate_cost_usd, cost_tracker, estimate_tokens

logger = get_logger("generator")

OPENROUTER_API_KEY = os.getenv("OPEN_ROUTER_API_KEY")

# Backward-compat alias (primary). Prefer OPENROUTER_PRIMARY_MODEL.
OPENROUTER_MODEL = OPENROUTER_PRIMARY_MODEL
_failure_reason = ContextVar("generation_failure", default="ai_generation_failed")
_last_usage: ContextVar[Optional[Dict[str, Any]]] = ContextVar("generation_last_usage", default=None)

def classify_provider_error(error: Exception) -> str:
    status = getattr(error, "status_code", None)
    return {402: "insufficient_credits", 429: "rate_limited", 401: "provider_authentication_failed", 403: "provider_authentication_failed"}.get(status, "provider_unavailable")

def generation_failure_reason() -> str:
    return _failure_reason.get()


def set_generation_failure_reason(reason: str) -> None:
    _failure_reason.set(reason)


def reset_generation_usage() -> None:
    _last_usage.set(None)


def record_generation_usage(input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    in_tokens = max(int(input_tokens or 0), 0)
    out_tokens = max(int(output_tokens or 0), 0)
    cost = max(float(cost_usd or 0.0), 0.0)
    previous = _last_usage.get()
    if previous:
        _last_usage.set({
            "input_tokens": previous["input_tokens"] + in_tokens,
            "output_tokens": previous["output_tokens"] + out_tokens,
            "cost_usd": previous["cost_usd"] + cost,
        })
    else:
        _last_usage.set({
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
            "cost_usd": cost,
        })


def last_generation_usage() -> Dict[str, Any]:
    usage = _last_usage.get()
    if not usage or (not usage.get("input_tokens") and not usage.get("output_tokens") and not usage.get("cost_usd")):
        return {}
    return dict(usage)


def generate_with_openrouter(
    topic: str,
    article_content: str,
    source_name: str,
    source_url: str,
    active_topics: Optional[List[Dict[str, Any]]] = None,
    model: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Generate blog post using OpenRouter with the given model (default: primary)."""
    if not OPENROUTER_API_KEY:
        return None

    model = model or OPENROUTER_PRIMARY_MODEL

    try:
        client = OpenAI(
            api_key=OPENROUTER_API_KEY,
            base_url=OPENROUTER_BASE_URL
        )

        user_prompt = build_user_prompt(
            topic, article_content, source_name, source_url,
            source_char_limit=SOURCE_CHAR_LIMIT, active_topics=active_topics,
        )

        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt}
            ],
            temperature=AI_TEMPERATURE,
            max_tokens=AI_MAX_TOKENS,
            response_format={"type": "json_object"},
        )

        text = (getattr(response.choices[0].message, "content", None) or "")
        finish_reason = getattr(response.choices[0], "finish_reason", None)
        logger.debug(f"    Raw response length: {len(text)}")
        if not text:
            # Provider returned no content: content-filter refusal, empty
            # completion, or upstream hiccup. Never len()/parse None — say
            # what happened so CI logs stay diagnosable.
            refusal = getattr(response.choices[0].message, "refusal", None)
            refusal_note = f", refusal={str(refusal)[:300]!r}" if refusal else ""
            logger.warning(
                "    Empty model response (finish_reason=%s%s); "
                "possible content filter or provider hiccup",
                finish_reason,
                refusal_note,
            )
            return None

        usage = getattr(response, "usage", None)
        input_tokens = getattr(usage, "prompt_tokens", None)
        output_tokens = getattr(usage, "completion_tokens", None)
        if input_tokens is None:
            input_tokens = estimate_tokens(article_content[:SOURCE_CHAR_LIMIT])
        if output_tokens is None:
            output_tokens = estimate_tokens(text)
        cost_tracker.track_request(model, input_tokens, output_tokens)
        cost_usd = calculate_cost_usd(model, input_tokens, output_tokens)
        record_generation_usage(input_tokens, output_tokens, cost_usd)

        result = recover_json(text)
        if not result:
            _failure_reason.set("invalid_ai_output")
            logger.warning("    Failed to parse JSON response")
            return None

        finalized = finalize_result(result, model, topic, source_name, source_url, input_tokens, output_tokens)
        if finalized and isinstance(finalized.get("usage_metadata"), dict):
            finalized["usage_metadata"]["cost_usd"] = cost_usd
        return finalized

    except Exception as e:
        _failure_reason.set(classify_provider_error(e))
        logger.warning("    OpenRouter error category: %s", _failure_reason.get())
        return None


def generate_blog_post(
    topic: str,
    article_content: str,
    source_name: str,
    source_url: str,
    active_topics: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Generate blog post via OpenRouter-only chain: primary, then fallback model."""
    _failure_reason.set("ai_generation_failed")
    reset_generation_usage()
    logger.info(f"    Trying OpenRouter primary ({OPENROUTER_PRIMARY_MODEL})...")

    if not cost_tracker.should_continue():
        _failure_reason.set("budget_exhausted")
        logger.warning("    Budget exhausted, skipping AI generation")
        return None

    result = generate_with_openrouter(
        topic, article_content, source_name, source_url,
        active_topics=active_topics, model=OPENROUTER_PRIMARY_MODEL,
    )
    if result:
        logger.info("    ✓ OpenRouter primary succeeded")
        return result

    if generation_failure_reason() == "insufficient_credits":
        return None

    logger.info(f"    Trying OpenRouter fallback ({OPENROUTER_FALLBACK_MODEL})...")

    if not cost_tracker.should_continue():
        _failure_reason.set("budget_exhausted")
        logger.warning("    Budget exhausted, skipping fallback")
        return None

    result = generate_with_openrouter(
        topic, article_content, source_name, source_url,
        active_topics=active_topics, model=OPENROUTER_FALLBACK_MODEL,
    )
    if result:
        logger.info("    ✓ OpenRouter fallback succeeded")
        return result

    logger.warning("    AI generation failed, no more providers to try")
    return None
