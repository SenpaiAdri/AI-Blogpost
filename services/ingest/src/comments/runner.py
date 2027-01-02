"""Scheduled entrypoint: score recent posts, comment selectively.

Run: python services/ingest/src/comments/runner.py  (repo root)
Mirrors pipeline/orchestrator.py env validation; Supabase is the only
integration boundary (never calls the web app).
"""

import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Allow `python src/comments/runner.py`: put src/ on sys.path like main.py gets.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

env_path = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(env_path)

from comments.generator import (
    InsufficientCredits,
    generate_comment_for_post,
    score_post,
)
from comments.persistence import save_comment
from config import (
    COMMENTS_DRY_RUN,
    COMMENTS_LOOKBACK_HOURS,
    COMMENTS_MAX_COMMENTS,
    COMMENTS_MAX_CONSECUTIVE_ERRORS,
    COMMENTS_MAX_POSTS,
    COMMENTS_THRESHOLD,
    build_comments_config_snapshot,
    get_trigger_source,
)
from infra.ai_audit import log_ai_generation_result
from infra.database import (
    finish_ingest_run,
    get_approved_ai_commented_post_ids,
    get_daily_spend_usd,
    get_recent_posts,
    get_supabase_client,
    has_approved_ai_comment,
    start_ingest_run,
)
from infra.logger import get_logger
from infra.metrics import cost_tracker
from infra.openrouter_credits import CreditCheckError, check_available_credits

logger = get_logger("comments")


def _cost_snapshot() -> tuple[int, int, float]:
    stats = getattr(cost_tracker, "run_stats", {}) or {}
    return (
        int(stats.get("total_input_tokens", 0)),
        int(stats.get("total_output_tokens", 0)),
        float(stats.get("total_cost", 0.0)),
    )


def _cost_delta(before: tuple[int, int, float]) -> tuple[int, int, float]:
    after = _cost_snapshot()
    return (
        max(after[0] - before[0], 0),
        max(after[1] - before[1], 0),
        max(after[2] - before[2], 0.0),
    )


def _get_openrouter_credits_snapshot() -> Optional[float]:
    """Best-effort OpenRouter balance capture; never blocks or aborts comment runs."""
    try:
        return float(check_available_credits())
    except CreditCheckError as err:
        logger.info("Skipping OpenRouter credit snapshot for comment run: %s", err.reason)
        return None
    except Exception as err:
        logger.warning("Unexpected error fetching OpenRouter credit snapshot: %s", err)
        return None


def _audit_source(post: dict) -> tuple:
    """(topic, source_url) identifiers for ai_generation_logs rows."""
    topic = str(post.get("title") or post.get("slug") or post.get("id") or "unknown")
    return topic, f"post:{post.get('slug') or post.get('id')}"


def process_post(
    client,
    post: dict,
    commented_ids=None,
    run_id: Optional[str] = None,
) -> str:
    """Score + maybe comment on one post.

    commented_ids: pre-fetched set from get_approved_ai_commented_post_ids
    (None = unknown, fall back to a per-post check).

    Returns one of: 'commented', 'skipped_exists', 'skipped_score',
    'failed_check', 'failed_score', 'failed_generate', 'failed_save'.
    """
    post_id = str(post.get("id"))
    topic, source_url = _audit_source(post)

    if commented_ids is not None:
        if post_id in commented_ids:
            return "skipped_exists"
    else:
        try:
            if has_approved_ai_comment(client, post_id):
                return "skipped_exists"
        except Exception as e:
            logger.warning(f"Comment check failed for post {post_id}: {e}")
            return "failed_check"

    before_score = _cost_snapshot()
    score, reason, score_model = score_post(post)
    s_in, s_out, s_cost = _cost_delta(before_score)
    if score_model is None:
        log_ai_generation_result(
            client, topic, "ai-comment", source_url,
            status="comment_scoring_failed",
            output_json={"score": score, "reason": reason},
            failure_reason=reason[:2000] if reason else "scoring_failed",
            input_tokens=s_in or None,
            output_tokens=s_out or None,
            cost_usd=round(s_cost, 6) if s_cost > 0 else None,
            stage="comment",
            run_id=run_id,
        )
        return "failed_score"

    if score < COMMENTS_THRESHOLD:
        logger.info(f"    Score {score:.1f} < {COMMENTS_THRESHOLD} ({reason}); skipping")
        log_ai_generation_result(
            client, topic, "ai-comment", source_url,
            status="comment_filtered_by_threshold",
            output_json={"score": score, "reason": reason, "ai_model": score_model},
            input_tokens=s_in or None,
            output_tokens=s_out or None,
            cost_usd=round(s_cost, 6) if s_cost > 0 else None,
            stage="comment",
            run_id=run_id,
        )
        return "skipped_score"

    log_ai_generation_result(
        client, topic, "ai-comment", source_url,
        status="scored",
        output_json={"score": score, "reason": reason, "ai_model": score_model},
        validated=True,
        input_tokens=s_in or None,
        output_tokens=s_out or None,
        cost_usd=round(s_cost, 6) if s_cost > 0 else None,
        stage="comment",
        run_id=run_id,
    )

    before_gen = _cost_snapshot()
    result = generate_comment_for_post(post)
    g_in, g_out, g_cost = _cost_delta(before_gen)
    if not result:
        log_ai_generation_result(
            client, topic, "ai-comment", source_url,
            status="comment_generation_failed",
            output_json={"score": score, "reason": reason, "ai_model": score_model},
            failure_reason="comment_generation_failed",
            input_tokens=g_in or None,
            output_tokens=g_out or None,
            cost_usd=round(g_cost, 6) if g_cost > 0 else None,
            stage="comment",
            run_id=run_id,
        )
        return "failed_generate"

    gen_in = g_in or result.get("input_tokens")
    gen_out = g_out or result.get("output_tokens")
    gen_cost = round(g_cost, 6) if g_cost > 0 else None
    audit_status = "comment_dry_run" if COMMENTS_DRY_RUN else "comment_generated"
    log_ai_generation_result(
        client, topic, "ai-comment", source_url,
        status=audit_status,
        output_json={
            "comment": result["body"],
            "score": score,
            "reason": reason,
            "ai_model": result["ai_model"],
        },
        validated=True,
        input_tokens=gen_in,
        output_tokens=gen_out,
        cost_usd=gen_cost,
        stage="comment",
        run_id=run_id,
    )

    ok = save_comment(
        client, post_id, result["body"], ai_model=result["ai_model"],
        dry_run=COMMENTS_DRY_RUN,
    )
    return "commented" if ok else "failed_save"


def run_loop(client, posts: list, run_id: Optional[str] = None) -> dict:
    """Score/comment loop with a consecutive-error circuit breaker.

    Stops early on: comment cap, our budget gate, exhausted OpenRouter
    credits (402: same key funds both models, so retrying cannot help),
    or COMMENTS_MAX_CONSECUTIVE_ERRORS provider/DB failures in a row
    (429 storms, persistent empties). Returns per-outcome stats.
    """
    try:
        commented_ids: set | None = get_approved_ai_commented_post_ids(
            client, [p.get("id") for p in posts]
        )
    except Exception as e:
        logger.warning(f"Batch comment check failed, falling back per post: {e}")
        commented_ids = None

    stats: dict = {}
    commented = 0
    consec_errors = 0
    for i, post in enumerate(posts):
        if commented >= COMMENTS_MAX_COMMENTS:
            break
        if not cost_tracker.should_continue():
            logger.warning("Budget exhausted, stopping comment run")
            stats["budget_stopped"] = stats.get("budget_stopped", 0) + 1
            break
        try:
            if run_id is not None:
                outcome = process_post(client, post, commented_ids, run_id=run_id)
            else:
                outcome = process_post(client, post, commented_ids)
        except InsufficientCredits as e:
            # Print the provider's reason: key monthly limit vs empty
            # balance need opposite fixes (raise cap vs buy credits).
            logger.warning(f"OpenRouter credits/key limit hit; stopping comment run: {e}")
            stats["failed_credits"] = stats.get("failed_credits", 0) + 1
            break
        stats[outcome] = stats.get(outcome, 0) + 1
        if outcome == "commented":
            commented += 1
            consec_errors = 0
        elif outcome in ("failed_check", "failed_score", "failed_generate"):
            consec_errors += 1
            if consec_errors >= COMMENTS_MAX_CONSECUTIVE_ERRORS:
                logger.warning(
                    f"{consec_errors} consecutive errors; stopping comment run"
                )
                break
        else:
            consec_errors = 0  # skips prove the provider is answering
        if i < len(posts) - 1:
            time.sleep(2)
    return stats


def main() -> None:
    if not os.getenv("SUPABASE_URL") or not (
        os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    ):
        logger.error("Missing SUPABASE_URL or SUPABASE_SERVICE_KEY")
        sys.exit(1)
    if not os.getenv("OPEN_ROUTER_API_KEY"):
        logger.error("Missing OPEN_ROUTER_API_KEY")
        sys.exit(1)

    started_at = datetime.now(timezone.utc).isoformat()
    openrouter_credits_usd = _get_openrouter_credits_snapshot()
    client = get_supabase_client()

    try:
        baseline_spend = float(get_daily_spend_usd(client) or 0.0)
        cost_tracker.set_baseline_spend(baseline_spend)
    except Exception as err:
        logger.warning("Could not load daily spend baseline for comments run: %s", err)

    before_run = _cost_snapshot()
    run_id = start_ingest_run(
        client,
        pipeline="ai_comments",
        trigger_source=get_trigger_source(),
        stage="comment",
        openrouter_credits_usd=openrouter_credits_usd,
        config_snapshot=build_comments_config_snapshot(),
        started_at=started_at,
    )

    posts: list = []
    stats: dict = {}
    unhandled_error: Optional[Exception] = None

    try:
        posts = get_recent_posts(client, COMMENTS_LOOKBACK_HOURS, COMMENTS_MAX_POSTS)
        logger.info(f"Scoring {len(posts)} recent posts (max {COMMENTS_MAX_COMMENTS} comments)")
        stats = run_loop(client, posts, run_id=run_id)
    except Exception as exc:
        unhandled_error = exc
        raise
    finally:
        finished_at = datetime.now(timezone.utc).isoformat()
        run_in, run_out, run_cost = _cost_delta(before_run)
        processed_count = sum(
            int(stats.get(k, 0))
            for k in (
                "commented",
                "skipped_exists",
                "skipped_score",
                "failed_check",
                "failed_score",
                "failed_generate",
                "failed_save",
            )
        )
        comments_created = 0 if COMMENTS_DRY_RUN else int(stats.get("commented", 0))
        skipped_count = int(stats.get("skipped_exists", 0)) + int(stats.get("skipped_score", 0))
        error_count = sum(
            int(stats.get(k, 0))
            for k in ("failed_check", "failed_score", "failed_generate", "failed_save")
        )
        budget_stopped = bool(stats.get("budget_stopped", 0) or stats.get("failed_credits", 0))
        note: Optional[str] = None

        if unhandled_error is not None:
            run_status = "failed"
            error_count = max(error_count, 1)
            note = f"unhandled_error: {str(unhandled_error)[:200]}"
        elif budget_stopped:
            run_status = "budget_stopped"
            note = "insufficient_credits" if stats.get("failed_credits") else "budget_exhausted"
        elif error_count > 0 and comments_created == 0 and skipped_count == 0:
            run_status = "failed"
        elif error_count > 0:
            run_status = "partial_failure"
        else:
            run_status = "completed"
            if len(posts) == 0:
                note = "no_recent_posts"
            elif COMMENTS_DRY_RUN:
                note = "dry_run"

        finish_ingest_run(
            client,
            run_id,
            status=run_status,
            discovered_count=len(posts),
            processed_count=processed_count,
            posts_published_count=0,
            posts_drafted_count=0,
            comments_created_count=comments_created,
            skipped_count=skipped_count,
            error_count=error_count,
            total_input_tokens=run_in,
            total_output_tokens=run_out,
            total_cost_usd=run_cost,
            openrouter_credits_usd=openrouter_credits_usd,
            note=note,
            finished_at=finished_at,
        )

    logger.info(f"Comment run done: {stats}")
    cost_tracker.log_summary()


if __name__ == "__main__":
    main()
