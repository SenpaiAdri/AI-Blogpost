"""Build the LLM context block from a NewsItem + scraped article."""

from typing import Dict, List, Optional

from config import MAX_TITLE_LENGTH, SOURCE_CHAR_LIMIT
from safety.sanitization import sanitize_text
from safety.url_validation import validate_url
from selection.models import NewsItem


MAX_SECONDARY_SOURCES = 5
MAX_SECONDARY_CHARS = 1500
_SECONDARY_HEADER = "\n\nAdditional Coverage:\n"


def _build_secondary_block(secondary_sources: Optional[List[Dict]]) -> str:
    if not secondary_sources:
        return ""
    lines: List[str] = []
    for src in secondary_sources:
        if len(lines) >= MAX_SECONDARY_SOURCES:
            break
        if not isinstance(src, dict):
            continue
        src_name = sanitize_text(str(src.get("name") or "Secondary source"), 50)
        src_title = sanitize_text(str(src.get("title") or ""), MAX_TITLE_LENGTH)
        src_url = str(src.get("url") or "").strip()
        safe_url = src_url if validate_url(src_url) else ""
        if src_title and safe_url:
            line = f"- {src_name}: {src_title} ({safe_url})"
        elif src_title:
            line = f"- {src_name}: {src_title}"
        elif safe_url:
            line = f"- {src_name}: {safe_url}"
        else:
            continue
        candidate_block = _SECONDARY_HEADER + "\n".join(lines + [line])
        if len(candidate_block) > MAX_SECONDARY_CHARS:
            break
        lines.append(line)
    if not lines:
        return ""
    return _SECONDARY_HEADER + "\n".join(lines)


def format_context_for_ai(
    item: NewsItem,
    article_content: str = "",
    source_name: Optional[str] = None,
    secondary_sources: Optional[List[Dict]] = None,
) -> str:
    """Format news item, article content, and optional clustered sources for AI context."""
    sanitized_title = sanitize_text(item.title, MAX_TITLE_LENGTH)
    sanitized_link = item.link if validate_url(item.link) else ""
    sanitized_source = sanitize_text(source_name or item.source, 50)

    header = f"""Source: {sanitized_source}
Title: {sanitized_title}
Link: {sanitized_link}
Date: {item.pub_date.isoformat()}
"""
    secondary_block = _build_secondary_block(secondary_sources)
    section_label = "\nArticle Content:\n" if article_content else "\nSnippet: "
    fixed_len = len(header) + len(section_label) + len(secondary_block)
    body_budget = max(0, SOURCE_CHAR_LIMIT - fixed_len)

    if article_content:
        raw_body = article_content
        target_budget = body_budget
    else:
        raw_body = item.snippet
        target_budget = min(1000, body_budget)

    sanitized_body = sanitize_text(raw_body, target_budget)
    if len(sanitized_body) > target_budget:
        # sanitize_text appends "..." (3 chars) when truncating past max_length
        ellipsis_budget = max(0, target_budget - 3)
        sanitized_body = sanitize_text(raw_body, ellipsis_budget) if ellipsis_budget > 0 else ""
        if len(sanitized_body) > target_budget:
            sanitized_body = sanitized_body[:target_budget]

    return f"{header}{section_label}{sanitized_body}{secondary_block}"
