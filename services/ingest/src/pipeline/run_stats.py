"""Run-level observability: counters, source distribution, summary payload."""

import json
import os
from typing import Dict, List, Optional

from infra.metrics import cost_tracker
from selection.models import NewsItem


def bump_run_stat(run_stats: Optional[Dict[str, int]], key: str) -> None:
    if run_stats is not None:
        run_stats[key] = run_stats.get(key, 0) + 1


# Backward-compat alias (old private name used across the pipeline).
_bump_run_stat = bump_run_stat


def source_distribution(items: List[NewsItem]) -> Dict[str, int]:
    """Count selected candidates by source for run-level observability."""
    counts: Dict[str, int] = {}
    for item in items:
        source = (item.source or "unknown").strip() or "unknown"
        counts[source] = counts.get(source, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower())))


# Backward-compat alias.
_source_distribution = source_distribution


def build_summary(
    *,
    started_at: str,
    finished_at: str,
    candidates: int,
    active_topic_ids: List[str],
    new_posts_saved: int,
    run_stats: Dict[str, int],
    budget_stopped_early: bool = False,
    batch_insert_ok: Optional[bool] = None,
    selected_items: Optional[List[NewsItem]] = None,
    note: Optional[str] = None,
    stage: Optional[str] = None,
    daily_spend_usd: Optional[float] = None,
) -> Dict:
    """Build the JSON-serializable pipeline_summary payload."""
    if daily_spend_usd is None:
        if hasattr(cost_tracker, "get_effective_daily_spend"):
            daily_spend_usd = cost_tracker.get_effective_daily_spend()
        else:
            daily_spend_usd = cost_tracker.get_current_cost()

    summary: Dict = {
        "schema_version": 2,
        "started_at": started_at,
        "finished_at": finished_at,
        "candidates": candidates,
        "active_topic_ids": active_topic_ids,
        "new_posts_saved": new_posts_saved,
        "budget_stopped_early": budget_stopped_early,
        "batch_insert_ok": batch_insert_ok,
        "estimated_cost_usd": round(cost_tracker.get_current_cost(), 6),
        "daily_spend_usd": round(float(daily_spend_usd), 6),
        "discovered": run_stats.get("discovered", 0),
        "claimed": run_stats.get("claimed", 0),
        "scored_skipped": run_stats.get("scored_skipped", 0),
        "clustered_skipped": run_stats.get("clustered_skipped", 0),
        "drafted": run_stats.get("drafted", 0),
        "published": run_stats.get("published", 0),
        "retried_failed": run_stats.get("retried_failed", 0),
        "skipped_invalid_url": run_stats.get("skipped_invalid_url", 0),
        "skipped_duplicate_url": run_stats.get("skipped_duplicate_url", 0),
        "generated_ok": run_stats.get("generated_ok", 0),
        "failed_ai": run_stats.get("failed_ai", 0),
        "failed_validation": run_stats.get("failed_validation", 0),
        "processing_errors": run_stats.get("processing_errors", 0),
        "credit_check_errors": run_stats.get("credit_check_errors", 0),
    }
    if stage is not None:
        summary["stage"] = stage
    if selected_items is not None:
        summary["selected_by_source"] = source_distribution(selected_items)
    if note is not None:
        summary["note"] = note
    return summary


def log_summary(summary: Dict) -> None:
    """Emit the pipeline summary as a single JSON log line."""
    from infra.logger import get_logger

    get_logger("ingest").info("pipeline_summary %s", json.dumps(summary))
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        lines = [
            "## Ingestion summary",
            f"- Saved posts: {summary.get('new_posts_saved', 0)}",
            f"- Discovered: {summary.get('discovered', 0)}",
            f"- Claimed: {summary.get('claimed', 0)}",
            f"- Drafted: {summary.get('drafted', 0)}",
            f"- Published: {summary.get('published', 0)}",
            f"- Skipped (low score): {summary.get('scored_skipped', 0)}",
            f"- Skipped (clustered): {summary.get('clustered_skipped', 0)}",
            f"- Retried/failed: {summary.get('retried_failed', 0)}",
            f"- Daily spend (USD): {summary.get('daily_spend_usd', 0)}",
            f"- AI failures: {summary.get('failed_ai', 0)}",
            f"- Validation failures: {summary.get('failed_validation', 0)}",
            f"- Processing errors: {summary.get('processing_errors', 0)}",
        ]
        if summary.get("batch_insert_ok") is not None:
            lines.append(f"- Batch save succeeded: {summary['batch_insert_ok']}")
        if summary.get("note"):
            lines.append("- Stop reason: " + summary["note"])
        if summary.get("saved_post_ids"):
            lines.append("- Posts known to be inserted: " + ", ".join(summary["saved_post_ids"]))
        try:
            with open(path, "a", encoding="utf-8") as output:
                output.write("\n".join(lines) + "\n")
        except OSError:
            get_logger("ingest").warning("Could not write GitHub step summary")


def run_failed(saved_count: int, stats: Dict[str, int], batch_insert_ok: Optional[bool]) -> bool:
    """Fail complete processing outages and any batch save failure."""
    errors = sum(stats.get(key, 0) for key in ("failed_ai", "failed_validation", "processing_errors", "credit_check_errors"))
    return batch_insert_ok is False or (saved_count == 0 and errors > 0)
