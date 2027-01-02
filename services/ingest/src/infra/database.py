import os
import supabase
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from infra.logger import get_logger

env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), ".env")
load_dotenv(env_path)

from config import DUPLICATE_CHECK_DAYS
from selection.dedupe import normalize_feed_url

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY") or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
logger = get_logger("database")


def get_supabase_client():
    """Use the worker service role; contract reconciliation preserves current production defaults."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        raise ValueError("Missing SUPABASE_URL or SUPABASE_SERVICE_KEY")
    return supabase.create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)


def check_duplicate_url(client, url: str) -> bool:
    """Check if a URL already exists in the database using Supabase JSON containment."""
    response = client.from_("posts").select("id").contains("source_url", [{"url": url}]).execute()
    return len(response.data) > 0


def get_all_existing_urls(client, days: int | None = None, page_size: int = 1000) -> set:
    """Get normalized existing source URLs.

    days <= 0 checks all posts (paginated past Supabase's 1000-row default);
    days > 0 restricts to posts published in the last N days.
    """
    if days is None:
        days = DUPLICATE_CHECK_DAYS

    urls = set()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat() if days > 0 else None
    offset = 0

    while True:
        query = client.from_("posts").select("source_url").order("id")
        if cutoff is not None:
            query = query.gte("published_at", cutoff)
        response = query.range(offset, offset + page_size - 1).execute()
        rows = response.data or []
        for item in rows:
            for src in item.get("source_url") or []:
                if isinstance(src, dict) and src.get("url"):
                    raw_url = src["url"]
                    urls.add(normalize_feed_url(raw_url) or raw_url.strip())
        if len(rows) < page_size:
            break
        offset += page_size

    return urls


def get_active_topic_guidance(client) -> list[dict]:
    """Fetch active, non-expired editorial guidance for this ingest run."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        response = (
            client.from_("topic_guidance")
            .select("id,keyword,normalized_keyword,weight,expires_at")
            .eq("status", "ACTIVE")
            .gt("expires_at", now)
            .order("expires_at")
            .execute()
        )
        return response.data or []
    except Exception:
        logger.error("Topic guidance unavailable")
        raise

def get_active_rss_sources(client) -> list[dict]:
    """Fetch active RSS sources from the database."""
    try:
        response = (
            client.from_("rss_sources")
            .select("name,url")
            .eq("is_active", True)
            .execute()
        )
        return response.data or []
    except Exception:
        logger.error("RSS sources unavailable")
        raise


def get_recent_posts(client, lookback_hours: int = 72, limit: int = 10) -> list[dict]:
    """Fetch recently published posts for AI comment selection (Phase 0 helper)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()
    response = (
        client.from_("posts")
        .select("id,slug,title,excerpt,content,published_at")
        .eq("is_published", True)
        .gte("published_at", cutoff)
        .order("published_at", desc=True)
        .limit(limit)
        .execute()
    )
    return response.data or []


def has_approved_ai_comment(client, post_id: str) -> bool:
    """Idempotency check: True if post already has an approved AI comment."""
    response = (
        client.from_("comments")
        .select("id")
        .eq("post_id", post_id)
        .eq("author_type", "ai")
        .eq("status", "approved")
        .limit(1)
        .execute()
    )
    return len(response.data or []) > 0


def get_approved_ai_commented_post_ids(client, post_ids: list) -> set:
    """Batch idempotency check: post IDs with an approved AI comment (one query)."""
    ids = [str(pid) for pid in (post_ids or []) if pid]
    if not ids:
        return set()
    response = (
        client.from_("comments")
        .select("post_id")
        .in_("post_id", ids)
        .eq("author_type", "ai")
        .eq("status", "approved")
        .execute()
    )
    return {str(row.get("post_id")) for row in (response.data or []) if row.get("post_id")}


def enqueue_ingest_items(client, items: list[dict]) -> int:
    """Insert unseen candidates into public.ingest_items, ignoring duplicate canonical_url rows."""
    if not items:
        return 0
    response = (
        client.from_("ingest_items")
        .upsert(items, on_conflict="canonical_url", ignore_duplicates=True)
        .execute()
    )
    return len(response.data or [])


def claim_ingest_items(
    client,
    worker_id: str,
    batch_size: int,
    max_attempts: int = 3,
    lease_seconds: int = 900,
) -> list[dict]:
    """Atomically claim queued items for processing via RPC."""
    response = client.rpc(
        "claim_ingest_items",
        {
            "p_worker_id": worker_id,
            "p_batch_size": batch_size,
            "p_max_attempts": max_attempts,
            "p_lease_seconds": lease_seconds,
        },
    ).execute()
    return response.data or []


def update_ingest_item(client, item_id: str, fields: dict) -> dict | None:
    """Update a row in public.ingest_items, stamping updated_at if omitted."""
    payload = dict(fields)
    payload.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
    response = client.from_("ingest_items").update(payload).eq("id", item_id).execute()
    rows = response.data or []
    return rows[0] if rows else None


def find_cluster_primary(
    client,
    cluster_key: str,
    exclude_id: str,
    lookback_hours: int = 48,
) -> dict | None:
    """Find an existing primary ingest item for the same cluster within the lookback window."""
    if not cluster_key:
        return None
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()
    response = (
        client.from_("ingest_items")
        .select("id,title,url,source_name,status,relevance_score,secondary_sources,post_id,created_at")
        .eq("cluster_key", cluster_key)
        .neq("id", exclude_id)
        .in_("status", ["SCORED", "DRAFTED", "PUBLISHED"])
        .gte("created_at", cutoff)
        .order("relevance_score", desc=True)
        .order("created_at", desc=False)
        .limit(1)
        .execute()
    )
    rows = response.data or []
    return rows[0] if rows else None


def append_secondary_source(client, primary_row: dict, source: dict) -> None:
    """Append a secondary source entry to a primary ingest item, deduped by URL."""
    primary_id = primary_row.get("id")
    raw_url = (source.get("url") or "").strip() if isinstance(source, dict) else ""
    if not primary_id or not raw_url:
        return

    def _url_key(url: str) -> str:
        cleaned = (url or "").strip()
        return normalize_feed_url(cleaned) or cleaned

    existing = list(primary_row.get("secondary_sources") or [])
    seen_urls: set[str] = set()
    if primary_row.get("url"):
        seen_urls.add(_url_key(primary_row["url"]))
    for entry in existing:
        if isinstance(entry, dict) and entry.get("url"):
            seen_urls.add(_url_key(entry["url"]))

    if _url_key(raw_url) in seen_urls:
        return

    new_entry = dict(source)
    new_entry["url"] = raw_url
    updated = existing + [new_entry]
    update_ingest_item(client, str(primary_id), {"secondary_sources": updated})
    primary_row["secondary_sources"] = updated


def get_post_id_by_ingest_item(client, ingest_item_id: str) -> str | None:
    """Look up an existing post ID linked to a given ingest_item_id."""
    if not ingest_item_id:
        return None
    response = (
        client.from_("posts")
        .select("id")
        .eq("ingest_item_id", ingest_item_id)
        .limit(1)
        .execute()
    )
    rows = response.data or []
    if rows and rows[0].get("id"):
        return str(rows[0]["id"])
    return None


def get_daily_spend_usd(client, since_iso: str | None = None, page_size: int = 1000) -> float:
    """Sum persisted AI generation cost_usd since since_iso (default: UTC start of today)."""
    if since_iso is None:
        now_utc = datetime.now(timezone.utc)
        since_iso = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()

    total = 0.0
    offset = 0
    while True:
        response = (
            client.from_("ai_generation_logs")
            .select("cost_usd")
            .gte("created_at", since_iso)
            .order("id")
            .range(offset, offset + page_size - 1)
            .execute()
        )
        rows = response.data or []
        for row in rows:
            value = row.get("cost_usd")
            if value is None:
                continue
            try:
                total += float(value)
            except (TypeError, ValueError):
                continue
        if len(rows) < page_size:
            break
        offset += page_size

    return total


VALID_INGEST_PIPELINES = ("ingest", "ai_comments")
VALID_TRIGGER_SOURCES = ("schedule", "manual_admin", "manual_ci")
VALID_RUN_STATUSES = ("running", "completed", "partial_failure", "failed", "budget_stopped")


def start_ingest_run(
    client,
    pipeline: str,
    trigger_source: str = "schedule",
    stage: str | None = None,
    openrouter_credits_usd: float | None = None,
    config_snapshot: dict | None = None,
    started_at: str | None = None,
) -> str | None:
    """Insert a running row in public.ingest_runs; fail-safe so audit issues never abort a run."""
    if client is None:
        return None
    normalized_pipeline = pipeline if pipeline in VALID_INGEST_PIPELINES else "ingest"
    normalized_trigger = trigger_source if trigger_source in VALID_TRIGGER_SOURCES else "schedule"
    payload = {
        "pipeline": normalized_pipeline,
        "trigger_source": normalized_trigger,
        "stage": stage,
        "status": "running",
        "started_at": started_at or datetime.now(timezone.utc).isoformat(),
        "openrouter_credits_usd": (
            round(float(openrouter_credits_usd), 6)
            if openrouter_credits_usd is not None
            else None
        ),
        "config_snapshot": dict(config_snapshot) if isinstance(config_snapshot, dict) else {},
    }
    try:
        response = client.from_("ingest_runs").insert(payload).execute()
        rows = response.data or []
        if rows and isinstance(rows[0], dict) and rows[0].get("id"):
            return str(rows[0]["id"])
        return None
    except Exception as e:
        logger.warning(f"Failed to start ingest_runs row: {e}")
        return None


def finish_ingest_run(
    client,
    run_id: str | None,
    *,
    status: str,
    discovered_count: int = 0,
    processed_count: int = 0,
    posts_published_count: int = 0,
    posts_drafted_count: int = 0,
    comments_created_count: int = 0,
    skipped_count: int = 0,
    error_count: int = 0,
    total_input_tokens: int = 0,
    total_output_tokens: int = 0,
    total_cost_usd: float = 0.0,
    openrouter_credits_usd: float | None = None,
    note: str | None = None,
    finished_at: str | None = None,
) -> dict | None:
    """Finalize an existing public.ingest_runs row; fail-safe so audit issues never abort a run."""
    if client is None or not run_id:
        return None
    normalized_status = status if status in VALID_RUN_STATUSES else "failed"
    payload = {
        "status": normalized_status,
        "finished_at": finished_at or datetime.now(timezone.utc).isoformat(),
        "discovered_count": max(int(discovered_count or 0), 0),
        "processed_count": max(int(processed_count or 0), 0),
        "posts_published_count": max(int(posts_published_count or 0), 0),
        "posts_drafted_count": max(int(posts_drafted_count or 0), 0),
        "comments_created_count": max(int(comments_created_count or 0), 0),
        "skipped_count": max(int(skipped_count or 0), 0),
        "error_count": max(int(error_count or 0), 0),
        "total_input_tokens": max(int(total_input_tokens or 0), 0),
        "total_output_tokens": max(int(total_output_tokens or 0), 0),
        "total_cost_usd": round(max(float(total_cost_usd or 0.0), 0.0), 6),
        "note": (str(note)[:2000] if note else None),
    }
    if openrouter_credits_usd is not None:
        payload["openrouter_credits_usd"] = round(float(openrouter_credits_usd), 6)
    try:
        response = (
            client.from_("ingest_runs")
            .update(payload)
            .eq("id", str(run_id))
            .execute()
        )
        rows = response.data or []
        return rows[0] if rows else None
    except Exception as e:
        logger.warning(f"Failed to finish ingest_runs row {run_id}: {e}")
        return None
