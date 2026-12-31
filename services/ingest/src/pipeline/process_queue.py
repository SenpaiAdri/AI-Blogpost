"""Stage 2 (process): claim durable queue items, scrape, score, cluster, draft/publish."""

import os
import re
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from pydantic import ValidationError

from config import (
    INGEST_AUTO_PUBLISH_MIN_SCORE,
    INGEST_CLUSTER_LOOKBACK_HOURS,
    INGEST_LOCK_LEASE_SECONDS,
    INGEST_MAX_ATTEMPTS,
    INGEST_MIN_SCORE,
    INGEST_RETRY_BASE_SECONDS,
    MAX_CANDIDATES,
)
from generation.llm_client import (
    generate_blog_post,
    generation_failure_reason,
    set_generation_failure_reason,
)
from infra.ai_audit import log_ai_generation_result
from infra.database import (
    append_secondary_source,
    claim_ingest_items,
    find_cluster_primary,
    get_post_id_by_ingest_item,
    update_ingest_item,
)
from infra.logger import get_logger
from infra.metrics import cost_tracker
from models import PostInsertModel
from pipeline.formatting import format_context_for_ai
from pipeline.persistence import save_post_returning_id
from pipeline.run_stats import bump_run_stat
from pipeline.sources import resolve_display_source_name
from safety.url_validation import validate_url
from selection.dedupe import normalize_feed_url
from selection.models import NewsItem
from selection.scraper import scrape_article
from selection.scoring import find_ungrounded_urls, score_candidate

logger = get_logger("process_queue")

_SECRET_PATTERN = re.compile(r"(Bearer\s+\S+|sk-[A-Za-z0-9_-]{8,}|api[_-]?key=\S+)", re.IGNORECASE)


def _sanitize_error(error: Any, max_length: int = 500) -> str:
    text = str(error or "unknown_error").strip()
    text = _SECRET_PATTERN.sub("[redacted]", text)
    return text[:max_length]


def _default_worker_id() -> str:
    return f"ingest-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _parse_published_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            pass
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _release_lock(client: Any, item_id: str) -> None:
    update_ingest_item(client, item_id, {"locked_by": None, "locked_at": None})


def _release_remaining_locks(client: Any, items: List[Dict[str, Any]], start_index: int) -> None:
    for pending in items[start_index:]:
        pending_id = pending.get("id")
        if pending_id:
            try:
                _release_lock(client, str(pending_id))
            except Exception as err:
                logger.warning("Failed to release lock for item %s: %s", pending_id, err)


def _mark_retryable_failure(client: Any, item_id: str, current_attempts: int, error_reason: str) -> None:
    new_attempts = max(0, int(current_attempts)) + 1
    delay_seconds = INGEST_RETRY_BASE_SECONDS * (2 ** (new_attempts - 1))
    next_retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat()
    update_ingest_item(
        client,
        item_id,
        {
            "status": "FAILED",
            "attempts": new_attempts,
            "next_retry_at": next_retry_at,
            "last_error": _sanitize_error(error_reason),
            "locked_by": None,
            "locked_at": None,
        },
    )


def _resolved_existing_status(current_status: str, relevance_score: Any) -> str:
    if current_status in ("PUBLISHED", "DRAFTED"):
        return current_status
    if relevance_score is not None and float(relevance_score) >= INGEST_AUTO_PUBLISH_MIN_SCORE:
        return "PUBLISHED"
    return "DRAFTED"


def run_process_queue(
    client: Any,
    active_topics: Optional[List[Dict[str, Any]]],
    existing_urls: Set[str],
    run_stats: Optional[Dict[str, int]] = None,
    worker_id: Optional[str] = None,
    max_items: int = MAX_CANDIDATES,
) -> Dict[str, Any]:
    """Claim queued items and process them durably through scrape -> score -> cluster -> generate."""
    active_worker_id = worker_id or _default_worker_id()
    claimed_items = claim_ingest_items(
        client,
        worker_id=active_worker_id,
        batch_size=max_items,
        max_attempts=INGEST_MAX_ATTEMPTS,
        lease_seconds=INGEST_LOCK_LEASE_SECONDS,
    ) or []

    outcome: Dict[str, Any] = {
        "claimed": len(claimed_items),
        "scored_skipped": 0,
        "clustered_skipped": 0,
        "drafted": 0,
        "published": 0,
        "retried_failed": 0,
        "budget_stopped_early": False,
        "note": None,
    }
    if run_stats is not None:
        run_stats["claimed"] = run_stats.get("claimed", 0) + len(claimed_items)

    for idx, item in enumerate(claimed_items):
        item_id = str(item["id"])
        url = str(item.get("url") or "").strip()
        canonical_url = str(item.get("canonical_url") or normalize_feed_url(url) or url)
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        feed_source = str(item.get("source_name") or "Unknown").strip()
        display_source_name = resolve_display_source_name(feed_source, url)
        scraped_content = item.get("scraped_content")
        relevance_score = item.get("relevance_score")
        secondary_sources = list(item.get("secondary_sources") or [])
        attempts = int(item.get("attempts") or 0)
        current_status = str(item.get("status") or "NEW")

        try:
            # 1. Idempotency check: if a post already exists for this queue row, finalize cleanly.
            existing_post_id = get_post_id_by_ingest_item(client, item_id)
            if existing_post_id:
                final_status = _resolved_existing_status(current_status, relevance_score)
                update_ingest_item(
                    client,
                    item_id,
                    {
                        "post_id": str(existing_post_id),
                        "status": final_status,
                        "last_error": None,
                        "next_retry_at": None,
                        "locked_by": None,
                        "locked_at": None,
                    },
                )
                existing_urls.add(canonical_url)
                logger.info("Item %s already linked to post %s (%s)", item_id, existing_post_id, final_status)
                continue

            if not validate_url(url):
                bump_run_stat(run_stats, "skipped_invalid_url")
                update_ingest_item(
                    client,
                    item_id,
                    {
                        "status": "SKIPPED",
                        "score_reason": "invalid_url",
                        "locked_by": None,
                        "locked_at": None,
                    },
                )
                continue

            if not cost_tracker.should_continue():
                logger.warning("Budget exhausted, releasing remaining claimed locks")
                _release_remaining_locks(client, claimed_items, idx)
                outcome["budget_stopped_early"] = True
                break

            # 2. Scrape and cache article content immediately when missing.
            if not scraped_content:
                scraped_content = scrape_article(url) or ""
                if scraped_content:
                    update_ingest_item(
                        client,
                        item_id,
                        {"scraped_content": scraped_content, "status": "SCRAPED"},
                    )

            # 3. Cheap scoring & cross-source clustering when not already scored.
            if relevance_score is None:
                set_generation_failure_reason("ai_generation_failed")
                score_result = score_candidate(
                    title=title,
                    source_name=display_source_name,
                    snippet=snippet,
                    scraped_content=scraped_content or "",
                    active_topics=active_topics,
                )
                if not score_result:
                    failure_reason = generation_failure_reason()
                    if failure_reason == "insufficient_credits":
                        _release_remaining_locks(client, claimed_items, idx)
                        outcome["budget_stopped_early"] = True
                        outcome["note"] = "insufficient_credits"
                        break
                    log_ai_generation_result(
                        client=client,
                        topic=title,
                        source_name=display_source_name,
                        source_url=url,
                        status="failed",
                        failure_reason=failure_reason,
                        validated=False,
                        stage="score",
                    )
                    _mark_retryable_failure(client, item_id, attempts, failure_reason)
                    bump_run_stat(run_stats, "failed_ai")
                    bump_run_stat(run_stats, "retried_failed")
                    outcome["retried_failed"] += 1
                    continue

                score = float(score_result["score"])
                reason = str(score_result.get("reason") or "")
                cluster_key = str(score_result.get("cluster_key") or "")
                score_audit_payload = {
                    **score_result,
                    "ai_model": score_result.get("model"),
                }
                log_ai_generation_result(
                    client=client,
                    topic=title,
                    source_name=display_source_name,
                    source_url=url,
                    status="scored",
                    output_json=score_audit_payload,
                    validated=True,
                    input_tokens=score_result.get("input_tokens"),
                    output_tokens=score_result.get("output_tokens"),
                    cost_usd=score_result.get("cost_usd"),
                    stage="score",
                )

                score_fields = {
                    "relevance_score": score,
                    "score_reason": reason,
                    "cluster_key": cluster_key or None,
                }

                if score < INGEST_MIN_SCORE:
                    update_ingest_item(
                        client,
                        item_id,
                        {**score_fields, "status": "SKIPPED", "locked_by": None, "locked_at": None},
                    )
                    bump_run_stat(run_stats, "scored_skipped")
                    outcome["scored_skipped"] += 1
                    continue

                if cluster_key:
                    primary = find_cluster_primary(
                        client,
                        cluster_key=cluster_key,
                        exclude_id=item_id,
                        lookback_hours=INGEST_CLUSTER_LOOKBACK_HOURS,
                    )
                    if primary:
                        append_secondary_source(
                            client,
                            primary,
                            {"name": display_source_name, "url": url, "title": title},
                        )
                        update_ingest_item(
                            client,
                            item_id,
                            {
                                **score_fields,
                                "status": "SKIPPED",
                                "score_reason": f"clustered_duplicate:{primary.get('id')}",
                                "locked_by": None,
                                "locked_at": None,
                            },
                        )
                        bump_run_stat(run_stats, "clustered_skipped")
                        outcome["clustered_skipped"] += 1
                        continue

                update_ingest_item(client, item_id, {**score_fields, "status": "SCORED"})
                relevance_score = score

            # 4. Budget gate before full article generation.
            if not cost_tracker.should_continue():
                logger.warning("Budget exhausted before generation, releasing remaining locks")
                _release_remaining_locks(client, claimed_items, idx)
                outcome["budget_stopped_early"] = True
                break

            news_item = NewsItem(
                title=title,
                link=url,
                snippet=snippet,
                source=feed_source,
                pub_date=_parse_published_at(item.get("published_at")),
            )
            context = format_context_for_ai(
                news_item,
                scraped_content or "",
                source_name=display_source_name,
                secondary_sources=secondary_sources,
            )

            set_generation_failure_reason("ai_generation_failed")
            post_data = generate_blog_post(
                topic=title,
                article_content=context,
                source_name=display_source_name,
                source_url=url,
                active_topics=active_topics,
            )
            if not post_data:
                failure_reason = generation_failure_reason()
                if failure_reason == "insufficient_credits":
                    _release_remaining_locks(client, claimed_items, idx)
                    outcome["budget_stopped_early"] = True
                    outcome["note"] = "insufficient_credits"
                    break
                log_ai_generation_result(
                    client=client,
                    topic=title,
                    source_name=display_source_name,
                    source_url=url,
                    status="failed",
                    failure_reason=failure_reason,
                    validated=False,
                    stage="generate",
                )
                _mark_retryable_failure(client, item_id, attempts, failure_reason)
                bump_run_stat(run_stats, "failed_ai")
                bump_run_stat(run_stats, "retried_failed")
                outcome["retried_failed"] += 1
                continue

            usage = post_data.get("usage_metadata") or {}
            input_tokens = usage.get("input_tokens")
            output_tokens = usage.get("output_tokens")
            cost_usd = usage.get("cost_usd")

            # 5. Lightweight URL grounding check across content and source_url.
            allowed_urls: Set[str] = {url}
            for src in secondary_sources:
                if isinstance(src, dict) and src.get("url"):
                    allowed_urls.add(str(src["url"]))

            ungrounded = find_ungrounded_urls(
                post_data.get("content") or "",
                allowed_urls,
                source_text=scraped_content or "",
            )
            for src in post_data.get("source_url") or []:
                if isinstance(src, dict) and src.get("url"):
                    ungrounded.extend(
                        find_ungrounded_urls(str(src["url"]), allowed_urls, source_text=scraped_content or "")
                    )
            if ungrounded:
                log_ai_generation_result(
                    client=client,
                    topic=title,
                    source_name=display_source_name,
                    source_url=url,
                    status="failed",
                    failure_reason="ungrounded_urls",
                    validated=False,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    stage="generate",
                )
                _mark_retryable_failure(client, item_id, attempts, f"ungrounded_urls:{len(set(ungrounded))}")
                bump_run_stat(run_stats, "failed_validation")
                bump_run_stat(run_stats, "retried_failed")
                outcome["retried_failed"] += 1
                continue

            # 6. Validate and route draft vs auto-publish.
            auto_publish = float(relevance_score) >= INGEST_AUTO_PUBLISH_MIN_SCORE
            now_iso = datetime.now(timezone.utc).isoformat()
            model_payload = dict(post_data)
            if isinstance(model_payload.get("usage_metadata"), dict):
                model_payload["usage_metadata"] = {
                    k: int(v)
                    for k, v in model_payload["usage_metadata"].items()
                    if k in ("input_tokens", "output_tokens") and isinstance(v, (int, float))
                }
            model_payload["ingest_item_id"] = item_id
            model_payload["is_published"] = auto_publish
            model_payload["published_at"] = now_iso if auto_publish else None

            try:
                validated_post = PostInsertModel(**model_payload)
                validated_data = validated_post.model_dump(mode="json")
            except ValidationError:
                log_ai_generation_result(
                    client=client,
                    topic=title,
                    source_name=display_source_name,
                    source_url=url,
                    status="failed",
                    failure_reason="invalid_ai_output",
                    validated=False,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd,
                    stage="generate",
                )
                _mark_retryable_failure(client, item_id, attempts, "invalid_ai_output")
                bump_run_stat(run_stats, "failed_validation")
                bump_run_stat(run_stats, "retried_failed")
                outcome["retried_failed"] += 1
                continue

            post_id = save_post_returning_id(client, validated_data)
            if not post_id:
                _mark_retryable_failure(client, item_id, attempts, "save_post_failed")
                bump_run_stat(run_stats, "processing_errors")
                bump_run_stat(run_stats, "retried_failed")
                outcome["retried_failed"] += 1
                continue

            log_ai_generation_result(
                client=client,
                topic=title,
                source_name=display_source_name,
                source_url=url,
                status="generated",
                output_json=validated_data,
                validated=True,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost_usd,
                stage="generate",
            )

            target_status = "PUBLISHED" if auto_publish else "DRAFTED"
            update_ingest_item(
                client,
                item_id,
                {
                    "post_id": post_id,
                    "status": target_status,
                    "last_error": None,
                    "next_retry_at": None,
                    "locked_by": None,
                    "locked_at": None,
                },
            )
            existing_urls.add(canonical_url)
            bump_run_stat(run_stats, "generated_ok")
            if auto_publish:
                bump_run_stat(run_stats, "published")
                outcome["published"] += 1
            else:
                bump_run_stat(run_stats, "drafted")
                outcome["drafted"] += 1

        except Exception as error:
            logger.error("Error processing queued item %s: %s", item_id, _sanitize_error(error))
            _mark_retryable_failure(client, item_id, attempts, _sanitize_error(error))
            bump_run_stat(run_stats, "processing_errors")
            bump_run_stat(run_stats, "retried_failed")
            outcome["retried_failed"] += 1

    return outcome
