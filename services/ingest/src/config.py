"""
Centralized configuration for AI Blogpost ingestion pipeline.

Single source of truth for all tunable parameters. Values can be
overridden via environment variables.

Other modules must import limits from here instead of redefining them:
  from config import MAX_TITLE_LENGTH, MAX_TAGS, DAILY_BUDGET_LIMIT, ...
"""

import os


def _bool_env(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


def _str_env(name: str, default: str) -> str:
    # Empty counts as unset: GitHub Actions expands undefined secrets to "".
    return os.getenv(name, default) or default


def _int_env(name: str, default: str) -> int:
    return int(_str_env(name, default))


def _float_env(name: str, default: str) -> float:
    return float(_str_env(name, default))


# ============================================================================
# DEDUPLICATION SETTINGS
# ============================================================================

# 0 = check all existing posts (normalized URLs); >0 = last N days
DUPLICATE_CHECK_DAYS = int(os.getenv("DUPLICATE_CHECK_DAYS", "0"))

# Fuzzy duplicate threshold (0.0-1.0)
# Lower = more lenient, allows similar topics from multiple sources
# Higher = stricter, treats similar headlines as duplicates
FUZZY_TITLE_RATIO = float(os.getenv("FUZZY_TITLE_RATIO", "0.75"))

# Minimum characters for fuzzy comparison
FUZZY_MIN_CHARS = int(os.getenv("FUZZY_MIN_CHARS", "28"))

# Minimum words for fuzzy comparison
FUZZY_MIN_WORDS = int(os.getenv("FUZZY_MIN_WORDS", "4"))

# ============================================================================
# PIPELINE LIMITS
# ============================================================================

# Maximum unseen candidate items to select and process per ingestion run
MAX_CANDIDATES = int(os.getenv("MAX_CANDIDATES", "5"))

# Maximum items to fetch from each RSS feed
FETCH_ITEMS_PER_FEED = int(os.getenv("FETCH_ITEMS_PER_FEED", "15"))

# Maximum articles per feed source (for diversity)
MAX_PER_SOURCE = int(os.getenv("MAX_PER_SOURCE", "3"))

# ============================================================================
# RSS FEED SETTINGS
# ============================================================================

# Maximum concurrent feed fetches
MAX_FEED_WORKERS = int(os.getenv("MAX_FEED_WORKERS", "10"))

# RSS fetch timeout in seconds
RSS_TIMEOUT_SECONDS = int(os.getenv("RSS_TIMEOUT_SECONDS", "25"))

# ============================================================================
# AI GENERATION SETTINGS
# ============================================================================

# OpenRouter-only chain: DeepSeek V4 Flash primary, GLM Flash fallback.
# Override via env without code changes.
OPENROUTER_PRIMARY_MODEL = (
    os.getenv("OPENROUTER_PRIMARY_MODEL")
    or os.getenv("OPENROUTER_MODEL")
    or os.getenv("DEFAULT_AI_MODEL")
    or "deepseek/deepseek-v4-flash-0731"
)
OPENROUTER_FALLBACK_MODEL = (
    os.getenv("OPENROUTER_FALLBACK_MODEL")
    or os.getenv("FALLBACK_AI_MODEL")
    or "z-ai/glm-5.3-flash"
)
OPENROUTER_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv("OPENROUTER_FALLBACK_MODELS", "").split(",")
    if m.strip()
] or ([OPENROUTER_FALLBACK_MODEL] if OPENROUTER_FALLBACK_MODEL else [])
OPENROUTER_BASE_URL = os.getenv(
    "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
)

# Backward-compat aliases. Prefer OPENROUTER_PRIMARY_MODEL / FALLBACK above.
OPENROUTER_MODEL = OPENROUTER_PRIMARY_MODEL
DEFAULT_AI_MODEL = OPENROUTER_PRIMARY_MODEL
FALLBACK_AI_MODEL = OPENROUTER_FALLBACK_MODEL

# Token limits for content sent to AI (OpenRouter primary / fallback)
CONTENT_TOKEN_LIMIT_PRIMARY = int(os.getenv("CONTENT_TOKEN_LIMIT_PRIMARY", "8000"))
CONTENT_TOKEN_LIMIT_FALLBACK = int(os.getenv("CONTENT_TOKEN_LIMIT_FALLBACK", "8000"))

# Chars of source material passed to the model.
SOURCE_CHAR_LIMIT = int(os.getenv("SOURCE_CHAR_LIMIT", "8000"))

# Generation parameters
AI_TEMPERATURE = float(os.getenv("AI_TEMPERATURE", "0.7"))
AI_MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "4000"))

# ============================================================================
# IMAGE SETTINGS
# ============================================================================

VERIFY_INLINE_IMAGES = _bool_env("VERIFY_INLINE_IMAGES", "1")
IMAGE_URL_CHECK_TIMEOUT_SECONDS = float(os.getenv("IMAGE_URL_CHECK_TIMEOUT_SECONDS", "4"))
# Default to stripping inline markdown images: hotlinking publisher images
# without a license risks copyright infringement and hotlink blocking.
# Opt-out only: stripping stays ON unless explicitly disabled with
# STRIP_MARKDOWN_IMAGES=0 (also accepts false/no/off). An empty/unset value
# (e.g. unset GitHub secret expanding to "") still strips, so CI is safe.
STRIP_MARKDOWN_IMAGES = (
    os.getenv("STRIP_MARKDOWN_IMAGES", "1").strip().lower()
    not in ("0", "false", "no", "off")
)

# Comma-separated list of allowed domains for inline images (empty = all allowed)
ALLOW_INLINE_IMAGE_DOMAINS = {
    d.strip().lower()
    for d in os.getenv("ALLOW_INLINE_IMAGE_DOMAINS", "").split(",")
    if d.strip()
}

# ============================================================================
# RATE LIMITING
# ============================================================================

# Per-domain requests-per-second (overridable per domain via
# RATE_LIMIT_RPS_<DOMAIN>, e.g. RATE_LIMIT_RPS_OPENAI_COM=1.0).
RATE_LIMIT_RPS_DEFAULT = float(os.getenv("RATE_LIMIT_RPS_DEFAULT", "2.0"))

# Legacy knobs (kept for compat; rate_limit.py uses RPS above).
RATE_LIMIT_DELAY = float(os.getenv("RATE_LIMIT_DELAY", "0.5"))
RATE_LIMIT_REQUESTS = int(os.getenv("RATE_LIMIT_REQUESTS", "10"))
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW", "60"))

# ============================================================================
# COST TRACKING & BUDGET
# ============================================================================

# Daily budget limit in USD (0 = unlimited)
DAILY_BUDGET_LIMIT = _float_env("DAILY_BUDGET_LIMIT", "2.0")

# Live account balance checks require a management key, separate from generation.
OPENROUTER_MANAGEMENT_API_KEY = os.getenv("OPENROUTER_MANAGEMENT_API_KEY", "")
# Minimum usable USD before starting a news item (calls plus reserve).
OPENROUTER_MIN_CREDITS_USD = _float_env("OPENROUTER_MIN_CREDITS_USD", "0.05")

# Cost per 1M tokens (for estimation fallback)
COST_PER_MILLION_TOKENS = float(os.getenv("COST_PER_MILLION_TOKENS", "0.5"))

# ============================================================================
# CONTENT LIMITS (single source of truth — do not redefine elsewhere)
# ============================================================================

MAX_TITLE_LENGTH = int(os.getenv("MAX_TITLE_LENGTH", "200"))
MAX_CONTENT_LENGTH = int(os.getenv("MAX_CONTENT_LENGTH", "50000"))
MAX_SLUG_LENGTH = int(os.getenv("MAX_SLUG_LENGTH", "100"))
MAX_EXCERPT_LENGTH = int(os.getenv("MAX_EXCERPT_LENGTH", "500"))
MIN_BLOG_CONTENT_CHARS = int(os.getenv("MIN_BLOG_CONTENT_CHARS", "400"))
MIN_TLDR_ITEMS = int(os.getenv("MIN_TLDR_ITEMS", "1"))
MAX_TLDR_ITEMS = int(os.getenv("MAX_TLDR_ITEMS", "5"))
MIN_TAGS = int(os.getenv("MIN_TAGS", "1"))
MAX_TAGS = int(os.getenv("MAX_TAGS", "5"))
MAX_TAG_LENGTH = int(os.getenv("MAX_TAG_LENGTH", "30"))
MAX_TLDR_LENGTH = int(os.getenv("MAX_TLDR_LENGTH", "200"))

# ============================================================================
# FEATURE FLAGS
# ============================================================================

# Enable verbose logging
VERBOSE_LOGGING = _bool_env("VERBOSE_LOGGING", "0")

# Enable fuzzy deduplication (disable for testing)
ENABLE_FUZZY_DEDUP = _bool_env("ENABLE_FUZZY_DEDUP", "1")

# ============================================================================
# AI COMMENTS (separate selective pipeline: recent posts -> scored comments)
# ============================================================================
# Runs via src/comments/runner.py on its own schedule (see
# .github/workflows/ai-comments.yml). Frequency is the cost control, so these
# share the global DAILY_BUDGET_LIMIT / cost_tracker instead of a separate cap.

# Models: default to the same OpenRouter primary/fallback chain as posts.
COMMENTS_MODEL = _str_env("COMMENTS_MODEL", OPENROUTER_PRIMARY_MODEL)
COMMENTS_FALLBACK_MODEL = _str_env("COMMENTS_FALLBACK_MODEL", OPENROUTER_FALLBACK_MODEL)

# Generation parameters (shorter + slightly warmer than full posts).
# 1000 tokens of headroom: reasoning models can burn several hundred tokens
# on reasoning before emitting content; 600 starved them (empty, length-cut).
COMMENTS_MAX_TOKENS = _int_env("COMMENTS_MAX_TOKENS", "1000")
COMMENTS_TEMPERATURE = _float_env("COMMENTS_TEMPERATURE", "0.8")
COMMENTS_SCORE_MAX_TOKENS = _int_env("COMMENTS_SCORE_MAX_TOKENS", "300")

# Chars of post content passed to the model per call.
COMMENTS_CONTEXT_CHARS = _int_env("COMMENTS_CONTEXT_CHARS", "3000")

# Selection: scan recent posts, score 0-10, comment only above threshold.
COMMENTS_LOOKBACK_HOURS = _int_env("COMMENTS_LOOKBACK_HOURS", "72")
COMMENTS_MAX_POSTS = _int_env("COMMENTS_MAX_POSTS", "10")
COMMENTS_MAX_COMMENTS = _int_env("COMMENTS_MAX_COMMENTS", "3")
COMMENTS_THRESHOLD = _float_env("COMMENTS_THRESHOLD", "7.0")

# Circuit breaker: stop the run after this many provider/DB errors in a row
# (429 storms, persistent empties). Skips and comments reset the counter.
COMMENTS_MAX_CONSECUTIVE_ERRORS = _int_env("COMMENTS_MAX_CONSECUTIVE_ERRORS", "3")

# Display name stored on AI comment rows.
COMMENTS_AUTHOR_NAME = _str_env("COMMENTS_AUTHOR_NAME", "Critic AI")

# Dry run: score + generate but skip DB inserts (audit log still records).
COMMENTS_DRY_RUN = _bool_env("COMMENTS_DRY_RUN", "0")

# ============================================================================
# LEVEL 2 DURABLE INGESTION PIPELINE
# ============================================================================

# Optional cheaper model for relevance scoring & story signature extraction.
OPENROUTER_SCORING_MODEL = _str_env("OPENROUTER_SCORING_MODEL", OPENROUTER_PRIMARY_MODEL)
INGEST_SCORING_MAX_TOKENS = _int_env("INGEST_SCORING_MAX_TOKENS", "600")

# Score thresholds (0..10 scale).
INGEST_MIN_SCORE = _float_env("INGEST_MIN_SCORE", "5.0")
INGEST_AUTO_PUBLISH_MIN_SCORE = _float_env("INGEST_AUTO_PUBLISH_MIN_SCORE", "8.0")

# Durable queue retry & locking settings.
INGEST_MAX_ATTEMPTS = _int_env("INGEST_MAX_ATTEMPTS", "3")
INGEST_LOCK_LEASE_SECONDS = _int_env("INGEST_LOCK_LEASE_SECONDS", "900")
INGEST_RETRY_BASE_SECONDS = _int_env("INGEST_RETRY_BASE_SECONDS", "300")
INGEST_CLUSTER_LOOKBACK_HOURS = _int_env("INGEST_CLUSTER_LOOKBACK_HOURS", "48")

# Default CLI stage: all | discover | process
INGEST_STAGE = _str_env("INGEST_STAGE", "all").strip().lower()

# Run telemetry metadata (stored on public.ingest_runs).
VALID_TRIGGER_SOURCES = ("schedule", "manual_admin", "manual_ci")
INGEST_TRIGGER_SOURCE = _str_env("INGEST_TRIGGER_SOURCE", "schedule").strip().lower()
INGEST_SCHEDULE_UTC = _str_env("INGEST_SCHEDULE_UTC", "0 0,12 * * *")
COMMENTS_SCHEDULE_UTC = _str_env("COMMENTS_SCHEDULE_UTC", "30 1 * * 2,4,6")


def get_trigger_source() -> str:
    """Resolve and validate trigger_source from INGEST_TRIGGER_SOURCE env var."""
    raw = (os.getenv("INGEST_TRIGGER_SOURCE") or "schedule").strip().lower()
    return raw if raw in VALID_TRIGGER_SOURCES else "schedule"


def build_ingest_config_snapshot() -> dict:
    """Build JSON-serializable active config snapshot for ingest runs."""
    return {
        "DAILY_BUDGET_LIMIT": DAILY_BUDGET_LIMIT,
        "RELEVANCE_SCORE_THRESHOLD": INGEST_MIN_SCORE,
        "AUTO_PUBLISH_SCORE_THRESHOLD": INGEST_AUTO_PUBLISH_MIN_SCORE,
        "OPENROUTER_MIN_CREDITS_USD": OPENROUTER_MIN_CREDITS_USD,
        "OPENROUTER_PRIMARY_MODEL": OPENROUTER_PRIMARY_MODEL,
        "OPENROUTER_FALLBACK_MODELS": list(OPENROUTER_FALLBACK_MODELS),
        "OPENROUTER_SCORING_MODEL": OPENROUTER_SCORING_MODEL,
        "INGEST_SCHEDULE_UTC": INGEST_SCHEDULE_UTC,
    }


def build_comments_config_snapshot() -> dict:
    """Build JSON-serializable active config snapshot for AI comment runs."""
    return {
        "DAILY_BUDGET_LIMIT": DAILY_BUDGET_LIMIT,
        "OPENROUTER_MIN_CREDITS_USD": OPENROUTER_MIN_CREDITS_USD,
        "OPENROUTER_PRIMARY_MODEL": OPENROUTER_PRIMARY_MODEL,
        "OPENROUTER_FALLBACK_MODELS": list(OPENROUTER_FALLBACK_MODELS),
        "COMMENTS_MODEL": COMMENTS_MODEL,
        "COMMENTS_FALLBACK_MODEL": COMMENTS_FALLBACK_MODEL,
        "COMMENTS_THRESHOLD": COMMENTS_THRESHOLD,
        "COMMENTS_MAX_COMMENTS": COMMENTS_MAX_COMMENTS,
        "COMMENTS_MAX_POSTS": COMMENTS_MAX_POSTS,
        "COMMENTS_LOOKBACK_HOURS": COMMENTS_LOOKBACK_HOURS,
        "COMMENTS_DRY_RUN": COMMENTS_DRY_RUN,
        "INGEST_SCHEDULE_UTC": INGEST_SCHEDULE_UTC,
        "COMMENTS_SCHEDULE_UTC": COMMENTS_SCHEDULE_UTC,
    }
