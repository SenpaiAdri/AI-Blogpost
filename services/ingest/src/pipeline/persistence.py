"""Supabase persistence: tag upsert + post insert + post_tags linking."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from infra.database import get_post_id_by_ingest_item
from infra.logger import get_logger
from safety.slugs import slugify_tag

logger = get_logger("ingest")


def save_post_returning_id(client, post_data: dict) -> Optional[str]:
    """Save generated post to database and return its post ID (idempotent on ingest_item_id)."""
    ingest_item_id = post_data.get("ingest_item_id")
    try:
        tag_ids = []

        if post_data.get("tags"):
            for tag_name in post_data["tags"]:
                slug = slugify_tag(tag_name)

                tag_response = client.from_("tags").upsert(
                    {"name": tag_name, "slug": slug},
                    on_conflict="slug"
                ).execute()

                if tag_response.data:
                    tag_ids.append(tag_response.data[0]["id"])
                else:
                    existing = client.from_("tags").select("id").eq("slug", slug).execute()
                    if existing.data:
                        tag_ids.append(existing.data[0]["id"])

        post_data_clean = post_data.copy()
        post_data_clean.pop("tags", None)
        post_data_clean.pop("usage_metadata", None)
        if post_data_clean.get("origin") is None:
            post_data_clean.pop("origin", None)

        post_response = client.from_("posts").insert(post_data_clean).execute()

        if not post_response.data:
            if ingest_item_id:
                existing_post_id = get_post_id_by_ingest_item(client, str(ingest_item_id))
                if existing_post_id:
                    return str(existing_post_id)
            logger.error("Failed to insert post")
            return None

        post_id = str(post_response.data[0]["id"])

        if tag_ids:
            post_tags = [{"post_id": post_id, "tag_id": tid} for tid in tag_ids]
            client.from_("post_tags").insert(post_tags).execute()

        return post_id

    except Exception as e:
        if ingest_item_id:
            try:
                existing_post_id = get_post_id_by_ingest_item(client, str(ingest_item_id))
                if existing_post_id:
                    logger.info("Post already exists for ingest_item_id=%s; reusing %s", ingest_item_id, existing_post_id)
                    return str(existing_post_id)
            except Exception as lookup_err:
                logger.warning("Failed idempotency lookup for ingest_item_id=%s: %s", ingest_item_id, lookup_err)
        logger.error(f"Error saving post: {e}")
        return None


def save_post(client, post_data: dict) -> bool:
    """Save generated post to database."""
    return save_post_returning_id(client, post_data) is not None


@dataclass
class BatchSaveResult:
    ok: bool
    saved_post_ids: List[str] = field(default_factory=list)

    def __bool__(self):
        return self.ok


def batch_save_posts(client, posts_data: List[Dict]) -> BatchSaveResult:
    """Save posts and report IDs even if a later tag-link request fails."""
    saved_post_ids = []
    try:
        tag_map = {}
        all_tags = set()

        for post_data in posts_data:
            if post_data.get("tags"):
                for tag_name in post_data["tags"]:
                    slug = slugify_tag(tag_name)
                    all_tags.add((tag_name, slug))

        if all_tags:
            for tag_name, slug in all_tags:
                tag_response = client.from_("tags").upsert(
                    {"name": tag_name, "slug": slug},
                    on_conflict="slug"
                ).execute()
                if tag_response.data:
                    tag_map[slug] = tag_response.data[0]["id"]

            for tag_name, slug in all_tags:
                if slug not in tag_map:
                    existing = client.from_("tags").select("id").eq("slug", slug).execute()
                    if existing.data:
                        tag_map[slug] = existing.data[0]["id"]

        posts_to_insert = []
        post_tags_list = []
        for post_data in posts_data:
            post_tags = []
            if post_data.get("tags"):
                for tag_name in post_data["tags"]:
                    slug = slugify_tag(tag_name)
                    if slug in tag_map:
                        post_tags.append(tag_map[slug])

            post_data_clean = post_data.copy()
            post_data_clean.pop("tags", None)
            post_data_clean.pop("usage_metadata", None)
            if post_data_clean.get("origin") is None:
                post_data_clean.pop("origin", None)
            posts_to_insert.append(post_data_clean)
            post_tags_list.append(post_tags)

        response = client.from_("posts").insert(posts_to_insert).execute()

        if not response.data:
            logger.error("Batch insert failed - no data returned")
            return BatchSaveResult(False, saved_post_ids)

        saved_post_ids = [str(post["id"]) for post in response.data]
        post_tags_to_insert = []
        for i, post in enumerate(response.data):
            post_id = post["id"]
            tag_ids = post_tags_list[i] if i < len(post_tags_list) else []
            for tag_id in tag_ids:
                post_tags_to_insert.append({"post_id": post_id, "tag_id": tag_id})

        if post_tags_to_insert:
            client.from_("post_tags").insert(post_tags_to_insert).execute()

        return BatchSaveResult(True, saved_post_ids)

    except Exception as e:
        logger.error(f"Batch save error: {e}")
        return BatchSaveResult(False, saved_post_ids)
