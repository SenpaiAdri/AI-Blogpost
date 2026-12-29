"""Top-level pipeline run: preflight -> load DB state -> select unseen -> process & save per item."""

import os
import sys
import time
from datetime import datetime
from typing import Dict

from dotenv import load_dotenv

env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")
load_dotenv(env_path)

from config import MAX_CANDIDATES
from generation.llm_client import generation_failure_reason
from infra.ai_audit import log_ai_generation_result  # noqa: F401 (public pipeline API)
from infra.database import (
    get_active_rss_sources,
    get_active_topic_guidance,
    get_all_existing_urls,
    get_supabase_client,
)
from infra.logger import get_logger
from infra.metrics import cost_tracker
from infra.openrouter_credits import CreditCheckError, check_available_credits
from pipeline.persistence import batch_save_posts, save_post  # noqa: F401
from pipeline.processor import process_news_item, process_news_item_for_batch  # noqa: F401
from pipeline.run_stats import build_summary, bump_run_stat, log_summary, run_failed
from selection.feeds import get_latest_news

logger = get_logger("ingest")


def validate_environment() -> bool:
    """Validate all required environment variables at startup."""
    if not os.getenv("SUPABASE_URL"):
        logger.error("Missing required environment variables: SUPABASE_URL")
        return False

    has_supabase_key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not has_supabase_key:
        logger.error("Missing required environment variables: SUPABASE_SERVICE_KEY or SUPABASE_SERVICE_ROLE_KEY")
        return False

    if not os.getenv("OPEN_ROUTER_API_KEY"):
        logger.error("Missing required environment variables: OPEN_ROUTER_API_KEY")
        return False

    return True


def main():
    """Main ingestion pipeline."""
    if not validate_environment():
        logger.error("Environment validation failed. Exiting.")
        sys.exit(1)

    started_at = datetime.now().isoformat()
    run_stats: Dict[str, int] = {}

    logger.info("=" * 60)
    logger.info("AI Blog Post Ingestion Pipeline")
    logger.info(f"Started at: {started_at}")
    logger.info("=" * 60)

    logger.info("[1/4] Checking OpenRouter credits...")
    try:
        available = check_available_credits()
        logger.info("    OpenRouter usable credits: $%.4f", available)
    except CreditCheckError as error:
        if error.reason == "credit_check_failed":
            run_stats["credit_check_errors"] = 1
        logger.warning("OpenRouter preflight stopped ingestion: %s", error.reason)
        log_summary(build_summary(
            started_at=started_at,
            finished_at=datetime.now().isoformat(),
            candidates=0,
            active_topic_ids=[],
            new_posts_saved=0,
            run_stats=run_stats,
            budget_stopped_early=True,
            note=error.reason,
        ))
        if run_failed(0, run_stats, None):
            sys.exit(1)
        return

    logger.info("[2/4] Connecting to Supabase and loading existing URLs...")
    client = get_supabase_client()
    logger.info("    Connected")

    active_topics = get_active_topic_guidance(client)
    active_topic_ids = [str(topic.get("id")) for topic in active_topics if topic.get("id")]
    if active_topics:
        logger.info(f"    Active topic guidance: {len(active_topics)} topic(s)")
    else:
        logger.info("    Active topic guidance: none")

    active_rss_sources = get_active_rss_sources(client)
    if active_rss_sources:
        logger.info(f"    Active RSS sources: {len(active_rss_sources)} feed(s) from DB")
    else:
        logger.info("    Active RSS sources: using hardcoded defaults")

    existing_urls = get_all_existing_urls(client)
    logger.info(f"    Found {len(existing_urls)} existing URLs in database")

    logger.info(f"[3/4] Fetching, filtering, and selecting up to {MAX_CANDIDATES} unseen items...")
    news_items = get_latest_news(
        limit=MAX_CANDIDATES,
        active_topics=active_topics,
        rss_feeds=active_rss_sources,
        existing_urls=existing_urls,
        run_stats=run_stats,
    )
    logger.info(f"    Selected {len(news_items)} unseen candidate items")

    if not news_items:
        logger.warning("    No new unseen news found. Exiting.")
        log_summary(build_summary(
            started_at=started_at,
            finished_at=datetime.now().isoformat(),
            candidates=0,
            active_topic_ids=active_topic_ids,
            new_posts_saved=0,
            run_stats=run_stats,
            note="no_new_candidates",
        ))
        return

    for i, item in enumerate(news_items, 1):
        logger.info(f"    {i}. [{item.source}] {item.title[:40]}...")

    logger.info("[4/4] Processing and saving news items one by one...")
    success_count = 0
    budget_stopped_early = False
    credit_stop_reason = None

    for item in news_items:
        if not cost_tracker.should_continue():
            logger.warning("Budget exhausted, stopping early")
            budget_stopped_early = True
            break

        try:
            saved = process_news_item(
                client, item, existing_urls, run_stats=run_stats, active_topics=active_topics
            )
            if saved:
                success_count += 1
                time.sleep(2)
            elif generation_failure_reason() == "insufficient_credits":
                credit_stop_reason = "insufficient_credits"
                budget_stopped_early = True
                break
        except Exception as e:
            logger.error(f"    Error processing {item.title}: {e}")
            bump_run_stat(run_stats, "processing_errors")
            continue

    finished_at = datetime.now().isoformat()
    summary = build_summary(
        started_at=started_at,
        finished_at=finished_at,
        candidates=len(news_items),
        active_topic_ids=active_topic_ids,
        new_posts_saved=success_count,
        run_stats=run_stats,
        budget_stopped_early=budget_stopped_early,
        batch_insert_ok=None,
        selected_items=news_items,
        note=credit_stop_reason,
    )
    log_summary(summary)

    logger.info("=" * 60)
    logger.info("Pipeline Complete!")
    logger.info(f"  Candidates: {len(news_items)} items")
    logger.info(f"  New posts: {success_count}")
    logger.info("  Skipped (see pipeline_summary): duplicates / invalid URL / AI / validation")
    logger.info(f"Finished at: {finished_at}")
    logger.info("=" * 60)

    cost_tracker.log_summary()
    if run_failed(success_count, run_stats, None):
        logger.error("Pipeline failed: see pipeline_summary and earlier errors")
        sys.exit(1)
    if any(run_stats.get(key, 0) for key in ("failed_ai", "failed_validation", "processing_errors")):
        logger.warning("Pipeline partially succeeded; see pipeline_summary for failure counts")


if __name__ == "__main__":
    main()
