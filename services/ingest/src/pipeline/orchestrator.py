"""Top-level pipeline run: preflight -> load DB state -> discover -> process durable queue."""

import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from dotenv import load_dotenv

env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")
load_dotenv(env_path)

from config import (
    INGEST_STAGE,
    MAX_CANDIDATES,
    build_ingest_config_snapshot,
    get_trigger_source,
)
from infra.ai_audit import log_ai_generation_result  # noqa: F401 (public pipeline API)
from infra.database import (
    finish_ingest_run,
    get_active_rss_sources,
    get_active_topic_guidance,
    get_all_existing_urls,
    get_daily_spend_usd,
    get_supabase_client,
    start_ingest_run,
)
from infra.logger import get_logger
from infra.metrics import cost_tracker
from infra.openrouter_credits import CreditCheckError, check_available_credits
from pipeline.discover import run_discover
from pipeline.persistence import batch_save_posts, save_post, save_post_returning_id  # noqa: F401
from pipeline.process_queue import run_process_queue
from pipeline.processor import process_news_item, process_news_item_for_batch  # noqa: F401
from pipeline.run_stats import build_summary, log_summary, run_failed

logger = get_logger("ingest")

VALID_STAGES = ("all", "discover", "process")


def validate_environment(require_openrouter: bool = True) -> bool:
    """Validate all required environment variables at startup."""
    if not os.getenv("SUPABASE_URL"):
        logger.error("Missing required environment variables: SUPABASE_URL")
        return False

    has_supabase_key = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not has_supabase_key:
        logger.error("Missing required environment variables: SUPABASE_SERVICE_KEY or SUPABASE_SERVICE_ROLE_KEY")
        return False

    if require_openrouter and not os.getenv("OPEN_ROUTER_API_KEY"):
        logger.error("Missing required environment variables: OPEN_ROUTER_API_KEY")
        return False

    return True


def main(stage: Optional[str] = None):
    """Main ingestion pipeline supporting --stage all|discover|process."""
    selected_stage = (stage or INGEST_STAGE or "all").strip().lower()
    if selected_stage not in VALID_STAGES:
        logger.error("Invalid ingest stage '%s'. Expected one of: %s", selected_stage, ", ".join(VALID_STAGES))
        sys.exit(1)

    needs_openrouter = selected_stage in ("all", "process")
    if not validate_environment(require_openrouter=needs_openrouter):
        logger.error("Environment validation failed. Exiting.")
        sys.exit(1)

    started_at = datetime.now(timezone.utc).isoformat()
    run_stats: Dict[str, int] = {}
    openrouter_credits_usd: Optional[float] = None

    logger.info("=" * 60)
    logger.info("AI Blog Post Ingestion Pipeline (stage=%s)", selected_stage)
    logger.info(f"Started at: {started_at}")
    logger.info("=" * 60)

    if needs_openrouter:
        logger.info("[1/4] Checking OpenRouter credits...")
        try:
            available = check_available_credits()
            openrouter_credits_usd = float(available)
            logger.info("    OpenRouter usable credits: $%.4f", openrouter_credits_usd)
        except CreditCheckError as error:
            if error.reason == "credit_check_failed":
                run_stats["credit_check_errors"] = 1
            logger.warning("OpenRouter preflight stopped ingestion: %s", error.reason)
            log_summary(build_summary(
                started_at=started_at,
                finished_at=datetime.now(timezone.utc).isoformat(),
                candidates=0,
                active_topic_ids=[],
                new_posts_saved=0,
                run_stats=run_stats,
                budget_stopped_early=True,
                note=error.reason,
                stage=selected_stage,
            ))
            if run_failed(0, run_stats, None):
                sys.exit(1)
            return
    else:
        logger.info("[1/4] Skipping OpenRouter credit check for discover-only stage")

    logger.info("[2/4] Connecting to Supabase and loading existing URLs...")
    client = get_supabase_client()
    logger.info("    Connected")

    tracker_stats = getattr(cost_tracker, "run_stats", {}) or {}
    start_input_tokens = int(tracker_stats.get("total_input_tokens", 0))
    start_output_tokens = int(tracker_stats.get("total_output_tokens", 0))
    start_cost_usd = float(tracker_stats.get("total_cost", 0.0))

    run_id = start_ingest_run(
        client,
        pipeline="ingest",
        trigger_source=get_trigger_source(),
        stage=selected_stage,
        openrouter_credits_usd=openrouter_credits_usd,
        config_snapshot=build_ingest_config_snapshot(),
        started_at=started_at,
    )

    active_topic_ids: list[str] = []
    discovered = 0
    existing_urls = set()
    new_posts_saved = 0
    published_count = 0
    drafted_count = 0
    budget_stopped_early = False
    note: Optional[str] = None
    candidates_count = 0
    queue_result: Dict[str, Any] = {}
    unhandled_error: Optional[Exception] = None
    finished_at = started_at

    try:
        active_topics = get_active_topic_guidance(client)
        active_topic_ids = [str(topic.get("id")) for topic in active_topics if topic.get("id")]
        if active_topics:
            logger.info(f"    Active topic guidance: {len(active_topics)} topic(s)")
        else:
            logger.info("    Active topic guidance: none")

        if selected_stage in ("all", "discover"):
            active_rss_sources = get_active_rss_sources(client)
            if active_rss_sources:
                logger.info(f"    Active RSS sources: {len(active_rss_sources)} feed(s) from DB")
            else:
                logger.info("    Active RSS sources: using hardcoded defaults")

            existing_urls = get_all_existing_urls(client)
            logger.info(f"    Found {len(existing_urls)} existing URLs in database")

            logger.info("[3/4] Discovering RSS candidates and enqueueing into ingest_items...")
            discovered = run_discover(client, active_topics, active_rss_sources, existing_urls, run_stats)
            logger.info("    Discovered and enqueued %d new item(s)", discovered)
        else:
            logger.info("[3/4] Skipping RSS discovery for process-only stage")

        candidates_count = discovered

        if needs_openrouter:
            baseline_spend = float(get_daily_spend_usd(client) or 0.0)
            cost_tracker.set_baseline_spend(baseline_spend)
            logger.info(
                "[4/4] Processing durable queue (max_items=%d, baseline_daily_spend=$%.4f)...",
                MAX_CANDIDATES,
                baseline_spend,
            )
            queue_result = run_process_queue(
                client,
                active_topics,
                existing_urls,
                run_stats=run_stats,
                max_items=MAX_CANDIDATES,
                run_id=run_id,
            )
            candidates_count = int(queue_result.get("claimed", 0))
            drafted_count = int(queue_result.get("drafted", 0))
            published_count = int(queue_result.get("published", 0))
            new_posts_saved = drafted_count + published_count
            budget_stopped_early = bool(queue_result.get("budget_stopped_early", False))
            note = queue_result.get("note")
            if candidates_count == 0 and not note:
                note = "no_queued_candidates"
        else:
            logger.info("[4/4] Skipping queue processing for discover-only stage")
            note = "discover_only" if discovered else "no_new_candidates"
    except Exception as exc:
        unhandled_error = exc
        if not note:
            note = f"unhandled_error: {str(exc)[:200]}"
        raise
    finally:
        finished_at = datetime.now(timezone.utc).isoformat()
        end_stats = getattr(cost_tracker, "run_stats", {}) or {}
        run_input_tokens = max(int(end_stats.get("total_input_tokens", 0)) - start_input_tokens, 0)
        run_output_tokens = max(int(end_stats.get("total_output_tokens", 0)) - start_output_tokens, 0)
        run_cost_usd = max(float(end_stats.get("total_cost", 0.0)) - start_cost_usd, 0.0)

        discovered_count = max(int(run_stats.get("discovered", 0)), int(discovered))
        processed_count = max(int(run_stats.get("claimed", 0)), int(candidates_count if needs_openrouter else 0))
        posts_published_count = max(int(run_stats.get("published", 0)), int(published_count))
        posts_drafted_count = max(int(run_stats.get("drafted", 0)), int(drafted_count))
        skipped_count = (
            max(int(run_stats.get("scored_skipped", 0)), int(queue_result.get("scored_skipped", 0)))
            + max(int(run_stats.get("clustered_skipped", 0)), int(queue_result.get("clustered_skipped", 0)))
            + int(run_stats.get("skipped_invalid_url", 0))
            + int(run_stats.get("skipped_duplicate_url", 0))
        )
        raw_errors = sum(
            int(run_stats.get(key, 0))
            for key in ("failed_ai", "failed_validation", "processing_errors", "credit_check_errors")
        )
        error_count = max(raw_errors, int(queue_result.get("retried_failed", 0)))
        if unhandled_error is not None and error_count == 0:
            error_count = 1

        if unhandled_error is not None:
            run_status = "failed"
        elif budget_stopped_early:
            run_status = "budget_stopped"
        elif needs_openrouter and (
            run_failed(new_posts_saved, run_stats, None)
            or (new_posts_saved == 0 and error_count > 0)
        ):
            run_status = "failed"
        elif error_count > 0:
            run_status = "partial_failure"
        else:
            run_status = "completed"

        finish_ingest_run(
            client,
            run_id,
            status=run_status,
            discovered_count=discovered_count,
            processed_count=processed_count,
            posts_published_count=posts_published_count,
            posts_drafted_count=posts_drafted_count,
            comments_created_count=0,
            skipped_count=skipped_count,
            error_count=error_count,
            total_input_tokens=run_input_tokens,
            total_output_tokens=run_output_tokens,
            total_cost_usd=run_cost_usd,
            openrouter_credits_usd=openrouter_credits_usd,
            note=note,
            finished_at=finished_at,
        )

    daily_spend = cost_tracker.get_effective_daily_spend()
    summary = build_summary(
        started_at=started_at,
        finished_at=finished_at,
        candidates=candidates_count,
        active_topic_ids=active_topic_ids,
        new_posts_saved=new_posts_saved,
        run_stats=run_stats,
        budget_stopped_early=budget_stopped_early,
        batch_insert_ok=None,
        note=note,
        stage=selected_stage,
        daily_spend_usd=daily_spend,
    )
    log_summary(summary)

    logger.info("=" * 60)
    logger.info("Pipeline Complete!")
    logger.info(f"  Stage: {selected_stage}")
    logger.info(f"  Discovered: {run_stats.get('discovered', 0)}")
    logger.info(f"  Claimed: {run_stats.get('claimed', 0)}")
    logger.info(f"  Drafted: {run_stats.get('drafted', 0)}")
    logger.info(f"  Published: {run_stats.get('published', 0)}")
    logger.info(f"  Daily spend: ${daily_spend:.4f}")
    logger.info(f"Finished at: {finished_at}")
    logger.info("=" * 60)

    cost_tracker.log_summary()
    if needs_openrouter and run_failed(new_posts_saved, run_stats, None):
        logger.error("Pipeline failed: see pipeline_summary and earlier errors")
        sys.exit(1)
    if any(run_stats.get(key, 0) for key in ("failed_ai", "failed_validation", "processing_errors")):
        logger.warning("Pipeline partially succeeded; see pipeline_summary for failure counts")


if __name__ == "__main__":
    main()
