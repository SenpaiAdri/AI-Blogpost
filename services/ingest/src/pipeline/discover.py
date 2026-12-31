"""Stage 1 (discover): fetch RSS feeds, filter, dedupe, and enqueue without LLM spend."""

from datetime import timezone
from typing import Any, Dict, List, Optional, Set

from infra.database import enqueue_ingest_items
from infra.logger import get_logger
from pipeline.run_stats import bump_run_stat
from safety.url_validation import validate_url
from selection.dedupe import normalize_feed_url
from selection.feeds import fetch_all_news
from selection.relevance import filter_tech_news
from selection.topics import prioritize_news_items_by_topics

logger = get_logger("discover")


def _to_utc_iso(dt) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def run_discover(
    client: Any,
    active_topics: Optional[List[Dict[str, Any]]],
    active_rss_sources: Optional[List[Dict[str, Any]]],
    existing_urls: Set[str],
    run_stats: Optional[Dict[str, int]] = None,
) -> int:
    """Discover new RSS candidates and enqueue them into public.ingest_items."""
    all_news = fetch_all_news(active_rss_sources)
    tech_news = filter_tech_news(all_news)
    prioritized = prioritize_news_items_by_topics(tech_news, active_topics)

    rows: List[Dict[str, Any]] = []
    seen_canonical: Set[str] = set()

    for item in prioritized:
        link = (item.link or "").strip()
        if not validate_url(link):
            bump_run_stat(run_stats, "skipped_invalid_url")
            continue

        canonical_url = normalize_feed_url(link) or link
        if canonical_url in existing_urls or link in existing_urls:
            bump_run_stat(run_stats, "skipped_duplicate_url")
            continue
        if canonical_url in seen_canonical:
            continue
        seen_canonical.add(canonical_url)

        rows.append({
            "canonical_url": canonical_url,
            "url": link,
            "source_name": (item.source or "Unknown").strip()[:120] or "Unknown",
            "title": (item.title or "").strip()[:500] or "Untitled",
            "snippet": (item.snippet or "").strip()[:1000] or None,
            "published_at": _to_utc_iso(item.pub_date),
            "status": "NEW",
        })

    if not rows:
        logger.info("No new RSS candidates to enqueue")
        if run_stats is not None:
            run_stats["discovered"] = run_stats.get("discovered", 0)
        return 0

    inserted_count = int(enqueue_ingest_items(client, rows) or 0)
    if run_stats is not None:
        run_stats["discovered"] = run_stats.get("discovered", 0) + inserted_count
    logger.info("Enqueued %d new candidate(s) out of %d filtered item(s)", inserted_count, len(rows))
    return inserted_count
