from pydantic import BaseModel, Field, field_validator, model_validator
from typing import List, Optional, Any, Dict, Literal
import re
import html

from config import (
    MAX_CONTENT_LENGTH, MAX_EXCERPT_LENGTH, MAX_TITLE_LENGTH, MIN_BLOG_CONTENT_CHARS,
)
from safety.sanitization import sanitize_text
from safety.slugs import generate_safe_slug
from safety.url_validation import validate_url

from datetime import datetime

class SourceModel(BaseModel):
    name: str
    url: str

    @field_validator('url')
    @classmethod
    def check_url(cls, v: str) -> str:
        if not validate_url(v):
            raise ValueError(f"Invalid or disallowed URL: {v}")
        return v

class PostInsertModel(BaseModel):
    """Worker write contract; production updated_at is database-owned and log sources remain required."""
    title: str = Field(..., max_length=MAX_TITLE_LENGTH)
    slug: str = Field(default="")
    content: str = Field(..., max_length=MAX_CONTENT_LENGTH)
    excerpt: str = Field(default="")
    tldr: List[str] = Field(..., min_length=1, max_length=5)
    source_url: List[SourceModel] = Field(..., min_length=1)
    tags: List[str] = Field(..., min_length=1, max_length=5)
    ai_model: Optional[str] = None
    ingest_item_id: Optional[str] = None
    origin: Optional[Literal['automated']] = None
    usage_metadata: Optional[Dict[str, Any]] = None
    is_published: bool = True
    published_at: Optional[str] = Field(default_factory=lambda: datetime.now().isoformat())
    # No cover images: avoids unlicensed hotlinking. Column stays nullable for
    # existing rows; new posts are written with cover_image=None.
    cover_image: Optional[str] = None

    @field_validator('title', mode='before')
    @classmethod
    def clean_title(cls, v: Any) -> str:
        if not isinstance(v, str):
            v = str(v)
        return re.sub(r"\s+", " ", html.unescape(v).strip())

    @field_validator('content', mode='before')
    @classmethod
    def check_content_length(cls, v: Any) -> str:
        if not isinstance(v, str):
            v = str(v)
        if len(v) > MAX_CONTENT_LENGTH:
            v = v[:MAX_CONTENT_LENGTH]
        if len(v.strip()) < MIN_BLOG_CONTENT_CHARS:
            raise ValueError(f"Content must be at least {MIN_BLOG_CONTENT_CHARS} characters")
        return v

    @field_validator('tldr', mode='before')
    @classmethod
    def clean_tldr(cls, v: Any) -> List[str]:
        if not isinstance(v, list):
            raise ValueError("tldr must be a list")
        cleaned = [sanitize_text(str(item), 200) for item in v if str(item).strip()]
        if not cleaned:
            raise ValueError("tldr must have at least 1 non-empty item")
        return cleaned[:5]

    @field_validator('tags', mode='before')
    @classmethod
    def clean_tags(cls, v: Any) -> List[str]:
        if not isinstance(v, list):
            raise ValueError("tags must be a list")
        cleaned = [sanitize_text(str(item), 50)[:30] for item in v if str(item).strip()]
        if not cleaned:
            raise ValueError("tags must have at least 1 non-empty item")
        return cleaned[:5]

    @model_validator(mode='after')
    def generate_slug_and_excerpt(self) -> 'PostInsertModel':
        if not self.slug:
            self.slug = generate_safe_slug(self.title)
        else:
            self.slug = generate_safe_slug(self.slug)

        if self.excerpt:
            self.excerpt = sanitize_text(str(self.excerpt), MAX_EXCERPT_LENGTH)
        else:
            # Generate excerpt from content if missing
            self.excerpt = sanitize_text(self.content, MAX_EXCERPT_LENGTH)
            if len(self.content) > MAX_EXCERPT_LENGTH:
                self.excerpt = self.excerpt[:MAX_EXCERPT_LENGTH - 3] + "..."

        return self


class CommentInsertModel(BaseModel):
    """Validation gate for AI comment inserts (mirrors public.comments)."""

    post_id: str = Field(..., min_length=1)
    parent_id: Optional[str] = None
    author_type: Literal['human', 'ai', 'anonymous'] = 'ai'
    author_name: Optional[str] = None
    author_user_id: Optional[str] = None
    body: str = Field(..., min_length=20, max_length=5000)
    ai_model: Optional[str] = None
    status: Literal['pending', 'approved', 'rejected', 'spam'] = 'approved'
    moderated_by: Optional[str] = None
    moderated_at: Optional[str] = None

    @field_validator('body', mode='before')
    @classmethod
    def clean_body(cls, v: Any) -> str:
        if not isinstance(v, str):
            v = str(v)
        # Collapse whitespace / decode entities, cap at SQL limit (5000).
        cleaned = sanitize_text(v, 5000)
        if len(cleaned.strip()) < 20:
            raise ValueError("Comment body must be at least 20 characters")
        if '![image]' in cleaned or '![' in cleaned:
            raise ValueError("Comment body must not contain markdown images")
        return cleaned

    @field_validator('author_name', mode='before')
    @classmethod
    def clean_author_name(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        cleaned = sanitize_text(str(v), 120)
        return cleaned or None

    @model_validator(mode='after')
    def check_moderation_consistent(self) -> 'CommentInsertModel':
        # Mirrors comments_moderation_consistent CHECK: pending rows carry no moderator.
        if self.status == 'pending' and (self.moderated_by or self.moderated_at):
            raise ValueError("Pending comments must not have moderated_by/moderated_at")
        return self
