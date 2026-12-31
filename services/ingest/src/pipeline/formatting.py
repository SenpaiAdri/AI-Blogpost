"""Build the LLM context block from a NewsItem + scraped article."""

from typing import Dict, List, Optional

from config import MAX_TITLE_LENGTH, SOURCE_CHAR_LIMIT
from safety.sanitization import sanitize_text
from safety.url_validation import validate_url
from selection.models import NewsItem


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

    context = f"""Source: {sanitized_source}
Title: {sanitized_title}
Link: {sanitized_link}
Date: {item.pub_date.isoformat()}
"""
    if article_content:
        sanitized_content = sanitize_text(article_content, SOURCE_CHAR_LIMIT)
        context += f"\nArticle Content:\n{sanitized_content}"
    else:
        sanitized_snippet = sanitize_text(item.snippet, 1000)
        context += f"\nSnippet: {sanitized_snippet}"

    if secondary_sources:
        lines: List[str] = []
        for src in secondary_sources:
            if not isinstance(src, dict):
                continue
            src_name = sanitize_text(str(src.get("name") or "Secondary source"), 50)
            src_title = sanitize_text(str(src.get("title") or ""), MAX_TITLE_LENGTH)
            src_url = str(src.get("url") or "").strip()
            safe_url = src_url if validate_url(src_url) else ""
            if src_title and safe_url:
                lines.append(f"- {src_name}: {src_title} ({safe_url})")
            elif src_title:
                lines.append(f"- {src_name}: {src_title}")
            elif safe_url:
                lines.append(f"- {src_name}: {safe_url}")
        if lines:
            context += "\n\nAdditional Coverage:\n" + "\n".join(lines)

    return context
