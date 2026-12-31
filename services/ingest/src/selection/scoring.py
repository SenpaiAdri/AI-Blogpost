"""LLM relevance scoring, story clustering keys, and URL grounding checks."""

import math
import os
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from openai import OpenAI

from config import (
    INGEST_SCORING_MAX_TOKENS,
    OPENROUTER_BASE_URL,
    OPENROUTER_SCORING_MODEL,
    SOURCE_CHAR_LIMIT,
)
from generation.json_recovery import recover_json
from generation.llm_client import (
    classify_provider_error,
    record_generation_usage,
    reset_generation_usage,
    set_generation_failure_reason,
)
from generation.prompts import build_topic_guidance_prompt_section
from infra.logger import get_logger
from infra.metrics import calculate_cost_usd, cost_tracker, estimate_tokens
from safety.sanitization import sanitize_text
from selection.dedupe import normalize_feed_url

logger = get_logger("scoring")

OPENROUTER_API_KEY = os.getenv("OPEN_ROUTER_API_KEY")
SCORING_TEMPERATURE = 0.1
MAX_CLUSTER_TOKENS = 8
MAX_CLUSTER_KEY_LENGTH = 80

_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "as", "is", "was", "are", "were", "be", "been", "being",
    "it", "its", "this", "that", "these", "those", "new", "now", "says", "said",
    "report", "reports", "reported", "how", "why", "what", "when", "where", "who",
    "into", "over", "after", "about", "up", "out", "will", "can", "could", "would",
    "should", "has", "have", "had", "not", "no", "more", "than", "all", "just",
    "also", "their", "his", "her", "our", "your", "they", "we", "you", "via",
    "get", "gets", "got",
    "announces", "announced", "reveals", "revealed", "launches", "launched",
})

_URL_PATTERN = re.compile(r"https?://[^\s<>()\[\]\"']+")

_SCORING_SYSTEM_PROMPT = (
    "You are an editorial triage assistant for an AI and software engineering news blog. "
    "Evaluate whether the candidate story is substantive, timely, and relevant to software "
    "engineers and AI practitioners. Score from 0 to 10 (0=spam/off-topic/pr fluff, "
    "5=decent news, 8+=major release, deep technical finding, or high-impact industry news). "
    "Respond strictly as a JSON object with keys: "
    '"score" (number 0-10), "reason" (concise single sentence), '
    '"story_signature" (3-7 canonical lowercase keywords naming the core event/entity so '
    "duplicate coverage from other outlets shares a signature)."
)


def _normalize_host(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _strip_trailing_url_punctuation(url: str) -> str:
    return url.rstrip(".,;:'\">])")


def build_cluster_key(signature: str, fallback_title: str = "") -> str:
    """Build a deterministic normalized token key for cross-source clustering."""
    fallback_raw: List[str] = []
    for candidate in (signature, fallback_title):
        cleaned = re.sub(r"'s\b", "", (candidate or "").lower())
        raw_tokens = re.findall(r"[a-z0-9]+", cleaned)
        filtered = [
            tok for tok in raw_tokens
            if tok not in _STOPWORDS and (len(tok) > 1 or tok.isdigit())
        ]
        if filtered:
            unique_sorted = sorted(set(filtered))[:MAX_CLUSTER_TOKENS]
            key = "-".join(unique_sorted)[:MAX_CLUSTER_KEY_LENGTH].strip("-")
            if key:
                return key
        if not fallback_raw and raw_tokens:
            fallback_raw = raw_tokens
    if fallback_raw:
        unique_sorted = sorted(set(fallback_raw))[:MAX_CLUSTER_TOKENS]
        return "-".join(unique_sorted)[:MAX_CLUSTER_KEY_LENGTH].strip("-")
    return ""


def _build_scoring_prompt(
    title: str,
    source_name: str,
    snippet: str,
    scraped_content: str,
    active_topics: Optional[List[Dict[str, Any]]] = None,
) -> str:
    safe_title = sanitize_text(title, 300)
    safe_source = sanitize_text(source_name, 100)
    safe_snippet = sanitize_text(snippet, 1000)
    excerpt_limit = min(SOURCE_CHAR_LIMIT, 2500)
    safe_content = sanitize_text(scraped_content, excerpt_limit)

    topic_section = ""
    if active_topics:
        topic_section = build_topic_guidance_prompt_section(active_topics) + "\n\n"

    body = safe_content if safe_content else safe_snippet
    return (
        f"{topic_section}"
        f"Source: {safe_source}\n"
        f"Title: {safe_title}\n"
        f"Snippet: {safe_snippet}\n"
        f"Excerpt:\n{body}\n\n"
        "Return JSON with keys: score, reason, story_signature."
    )


def score_candidate(
    title: str,
    source_name: str,
    snippet: str,
    scraped_content: str,
    active_topics: Optional[List[Dict[str, Any]]] = None,
    model: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Score a candidate story using OpenRouter and compute its cluster key."""
    reset_generation_usage()
    api_key = OPENROUTER_API_KEY or os.getenv("OPEN_ROUTER_API_KEY")
    if not api_key:
        set_generation_failure_reason("provider_authentication_failed")
        logger.warning("Missing OPEN_ROUTER_API_KEY for scoring")
        return None

    if not cost_tracker.should_continue():
        set_generation_failure_reason("budget_exhausted")
        logger.warning("Budget exhausted, skipping scoring")
        return None

    selected_model = model or OPENROUTER_SCORING_MODEL
    user_prompt = _build_scoring_prompt(
        title=title,
        source_name=source_name,
        snippet=snippet,
        scraped_content=scraped_content,
        active_topics=active_topics,
    )

    try:
        client = OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL)
        response = client.chat.completions.create(
            model=selected_model,
            messages=[
                {"role": "system", "content": _SCORING_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=SCORING_TEMPERATURE,
            max_tokens=INGEST_SCORING_MAX_TOKENS,
            response_format={"type": "json_object"},
        )

        text = (getattr(response.choices[0].message, "content", None) or "")
        if not text:
            set_generation_failure_reason("invalid_ai_output")
            logger.warning("Empty scoring response from model %s", selected_model)
            return None

        usage = getattr(response, "usage", None)
        input_tokens = getattr(usage, "prompt_tokens", None)
        output_tokens = getattr(usage, "completion_tokens", None)
        if input_tokens is None:
            input_tokens = estimate_tokens(user_prompt)
        if output_tokens is None:
            output_tokens = estimate_tokens(text)

        input_tokens = int(input_tokens)
        output_tokens = int(output_tokens)
        cost_tracker.track_request(selected_model, input_tokens, output_tokens)
        cost_usd = calculate_cost_usd(selected_model, input_tokens, output_tokens)
        record_generation_usage(input_tokens, output_tokens, cost_usd)

        parsed = recover_json(text)
        if not isinstance(parsed, dict):
            set_generation_failure_reason("invalid_ai_output")
            logger.warning("Failed to parse scoring JSON response")
            return None

        raw_score = parsed.get("score")
        if isinstance(raw_score, bool):
            set_generation_failure_reason("invalid_ai_output")
            return None
        try:
            score = float(raw_score)
        except (TypeError, ValueError):
            set_generation_failure_reason("invalid_ai_output")
            logger.warning("Invalid score value in scoring response")
            return None

        if not math.isfinite(score):
            set_generation_failure_reason("invalid_ai_output")
            return None

        score = round(max(0.0, min(10.0, score)), 2)
        reason = sanitize_text(str(parsed.get("reason") or ""), 500)
        story_signature = sanitize_text(str(parsed.get("story_signature") or ""), 200)
        cluster_key = build_cluster_key(story_signature, fallback_title=title)

        return {
            "score": score,
            "reason": reason,
            "story_signature": story_signature,
            "cluster_key": cluster_key,
            "model": selected_model,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": cost_usd,
        }

    except Exception as error:
        category = classify_provider_error(error)
        set_generation_failure_reason(category)
        logger.warning("OpenRouter scoring error category: %s", category)
        return None


def _extract_urls(text: str) -> List[str]:
    if not text:
        return []
    return [_strip_trailing_url_punctuation(match) for match in _URL_PATTERN.findall(text)]


def find_ungrounded_urls(
    content: str,
    allowed_urls: Set[str],
    source_text: str = "",
) -> List[str]:
    """Return external http(s) URLs in content not grounded in allowed URLs/domains or source text."""
    if not content:
        return []

    allowed_normalized: Set[str] = set()
    allowed_domains: Set[str] = set()

    for raw_url in allowed_urls or set():
        if not raw_url:
            continue
        cleaned = _strip_trailing_url_punctuation(str(raw_url).strip())
        normalized = normalize_feed_url(cleaned) or cleaned.lower()
        if normalized:
            allowed_normalized.add(normalized)
        host = _normalize_host(cleaned)
        if host:
            allowed_domains.add(host)

    for raw_url in _extract_urls(source_text):
        normalized = normalize_feed_url(raw_url) or raw_url.lower()
        if normalized:
            allowed_normalized.add(normalized)

    ungrounded: List[str] = []
    seen: Set[str] = set()

    for raw_url in _extract_urls(content):
        normalized = normalize_feed_url(raw_url) or raw_url.lower()
        if normalized in allowed_normalized or normalized in seen:
            continue
        host = _normalize_host(raw_url)
        if host and any(host == domain or host.endswith(f".{domain}") for domain in allowed_domains):
            continue
        seen.add(normalized)
        ungrounded.append(raw_url)

    return ungrounded
