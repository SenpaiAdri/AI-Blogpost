# Operations

## Supabase Database Changes & Types

When you make changes to the database schema directly on the Supabase website dashboard, you must synchronize those changes back to the codebase.

1. **Update `infra/supabase/schema.sql`** to reflect the new state of your database.
2. **Regenerate TypeScript Types:**
   - Go to your Supabase project dashboard, click "Project Settings" -> "General" and find your "Project ID" (it's the 20-character string in your project URL).
   - Generate a Personal Access Token in your Supabase account settings.
   - Run the following command from the `apps/web` directory:
     ```bash
     export SUPABASE_PROJECT_ID="your_project_id"
     export SUPABASE_ACCESS_TOKEN="your_access_token"
     npm run generate-types
     ```
   - This will update `apps/web/src/lib/database.types.ts`.

## Scheduled Ingestion

The ingestion worker is run by `.github/workflows/ingest.yml`. The workflow installs Python dependencies, checks RSS feed availability, and runs the worker entrypoint.

Required secrets (OpenRouter-only generation):

- `SUPABASE_URL`
- `SUPABASE_SERVICE_KEY`
- `OPEN_ROUTER_API_KEY`

Optional secrets configure markdown image behavior and image verification:

- `STRIP_MARKDOWN_IMAGES` — inline publisher images are stripped by default
  (replaced with a link back to the original article) to avoid copyright and
  hotlinking risk. Stripping stays ON unless explicitly set to `0`/`false`/
  `no`/`off`; an unset secret still strips. Set `STRIP_MARKDOWN_IMAGES=0`
  only when embeds are licensed or explicitly allowed.
- `ALLOW_INLINE_IMAGE_DOMAINS`
- `VERIFY_INLINE_IMAGES`
- `IMAGE_URL_CHECK_TIMEOUT_SECONDS`

Cover images are intentionally disabled: new posts are written with
`cover_image=None` (no external hotlinks, no licensing ambiguity). The
`posts.cover_image` column stays nullable so old rows keep working; to null
existing covers run
`python services/ingest/scripts/backfill_remove_covers.py --dry-run` first,
then without `--dry-run`. To strip inline images on existing rows, use
`scripts/backfill_inline_image_attribution.py` the same way.

Optional secrets override the OpenRouter model chain (defaults: DeepSeek V4
Flash 0731 primary, GLM 5.3 Flash fallback):

- `OPENROUTER_PRIMARY_MODEL`
- `OPENROUTER_FALLBACK_MODEL`

## Level 2 Durable Ingestion Pipeline

Migration `infra/supabase/migrations/0006_ingest_level2.sql` introduces a durable,
stage-based ingestion queue (`public.ingest_items`), atomic lease claiming via
`public.claim_ingest_items`, token/cost telemetry on `public.ai_generation_logs`,
idempotent `posts.ingest_item_id`, and `PUBLISH`/`UNPUBLISH` moderation events.

Apply `0006_ingest_level2.sql` in staging before production cutover, verify
grants and RLS (public roles denied on `ingest_items`, `aiblogpost_admin` read-only
on `ingest_items` plus `UPDATE (published_at)` on `posts`, `service_role` full
access), and regenerate `apps/web/src/lib/database.types.ts` via
`npm run generate-types`.

### Pipeline stages

`services/ingest/src/main.py` accepts `--stage {all,discover,process}` (default
from `INGEST_STAGE`, or `all`):

- `--stage discover` — fetches RSS feeds, runs keyword/URL filters, deduplicates
  against existing `posts`, and enqueues unseen rows into `public.ingest_items`
  with zero LLM spend. Does not run the OpenRouter credit preflight.
- `--stage process` — runs the OpenRouter credit preflight FIRST (before
  connecting to Supabase or claiming items), loads today's UTC spend from
  `ai_generation_logs` into `cost_tracker`, atomically claims queued items with
  `FOR UPDATE SKIP LOCKED`, scrapes and caches article text (`SCRAPED`), scores
  relevance and clusters duplicate stories across sources (`SCORED` or
  `SKIPPED`), generates and grounds drafts, and routes rows to draft or
  auto-publish.
- `--stage all` — runs preflight, then `discover`, then `process`.

`.github/workflows/ingest.yml` runs explicit `--stage discover` and
`--stage process` steps in one job.

### Level 2 environment variables

- `OPENROUTER_SCORING_MODEL` — optional cheaper OpenRouter model for relevance
  scoring and story signature extraction (defaults to `OPENROUTER_PRIMARY_MODEL`).
- `INGEST_MIN_SCORE` — minimum 0–10 relevance score to generate a post (default
  `5.0`). Lower-scoring rows are marked `SKIPPED`.
- `INGEST_AUTO_PUBLISH_MIN_SCORE` — minimum score to publish immediately
  (default `8.0`). Items between `INGEST_MIN_SCORE` and
  `INGEST_AUTO_PUBLISH_MIN_SCORE` are saved as drafts (`is_published=false`,
  `published_at=null`, queue status `DRAFTED`) for admin review.
- `INGEST_MAX_ATTEMPTS` — max retry attempts before a `FAILED` item stops being
  claimed (default `3`).
- `INGEST_LOCK_LEASE_SECONDS` — lease duration before stale locks can be
  reclaimed by another worker (default `900`).
- `INGEST_RETRY_BASE_SECONDS` — base delay for exponential retry backoff
  `base * 2^(attempts - 1)` (default `300`). Cached `scraped_content` and
  `relevance_score` are preserved across retries.
- `INGEST_CLUSTER_LOOKBACK_HOURS` — lookback window for cross-source story
  clustering (default `48`). Duplicate stories attach their source to the
  primary item's `secondary_sources` JSONB array and are marked `SKIPPED` with
  `score_reason='clustered_duplicate:<primary_id>'`.
- `INGEST_STAGE` — default stage when `--stage` is omitted (`all`, `discover`,
  or `process`).

### Persistent daily spend tracking & HTTP 402 handling

Before processing any queued item, the worker sums `cost_usd` from
`public.ai_generation_logs` for the current UTC day and sets it as the baseline
on `cost_tracker`. Both `should_continue()` and `is_over_budget()` enforce
`baseline + current_run_cost` against `DAILY_BUDGET_LIMIT`.

If OpenRouter returns HTTP 402 (`insufficient_credits`) during scoring or
generation, the worker releases locks on the active and remaining claimed items
without incrementing `attempts` and stops immediately with
`note="insufficient_credits"`.

## Reading generation warnings

Per-item AI failures are retried automatically (fallback model, then whole-item
retry), so occasional warnings in a green run are normal and need no action
when `pipeline_summary` shows `new_posts_saved` matching `candidates`. The two
common warnings and what they mean:

- `Failed to parse JSON response` (+ `Response preview` line): the model
  returned non-JSON output (prose wrapping, bad escapes, or truncation at
  `AI_MAX_TOKENS`). The 500-char preview shows which. Occasional hits are
  sampling noise; frequent hits across many items suggest the prompt or token
  limit needs attention.
- `Empty model response (finish_reason=...)`: the provider returned no
  content — a content-filter refusal (check the `refusal=` snippet; security /
  offensive-tech stories trip this most) or an upstream hiccup. Retries
  usually pass. If one topic angle refuses repeatedly, consider whether the
  story fits the AI/SWE scope before forcing it through.

Act only when warnings cluster: repeated `failed_ai` / `failed_validation` in
`pipeline_summary`, or the same item exhausting all retries.

## RSS Health

`.github/workflows/rss-health.yml` validates configured RSS endpoints. It should run when feed definitions or RSS checking scripts change, and on a recurring schedule.

Failure policy in `services/ingest/scripts/check_rss_feeds.py`: transient errors (HTTP 429/5xx, timeouts, connection/DNS errors) are retried 3x with backoff; permanent errors (other 4xx like 404/410) fail fast. Any feed still failing exits 1 so dead feeds stay visible — fix the URL or remove the feed rather than ignoring red runs.

## Runtime Notes

- The ingest worker should use a Supabase service role key because it writes posts, tags, and audit records.
- The web app should use the Supabase anon key for public reads.
- Middleware rate limiting in the web app is in-memory and best treated as a lightweight guard, not a distributed production rate limiter.
- GitHub Actions is sufficient for scheduled publishing at the current scale. If ingestion volume grows, move the worker to a queue or scheduler designed for long-running jobs.

## Pending admin permission migration

Before applying 0005, inspect live grants, role memberships, table ownership, and existing policies/RPC functions; reconcile differences with the local contract. Use separate staging data first. Verify anon and non-admin authenticated Data API reads/writes, published-post/tag/approved-comment reads, service-role worker access, and admin transactions. Do not grant the restricted group to `authenticated`, `anon`, or the Data API authenticator. Create its database LOGIN credential only in a provider/ignored secret store.

Regenerate database types from the verified staging project after applying the migration with the documented generate-types command. Permissions do not change DTO columns, but regeneration remains pending until an authenticated staging target is available. Production application and rollback require the owner's concrete cutover review; keep the old backend running.


## OpenRouter credit checks before ingestion

News ingestion checks live credits once up front, before connecting to
Supabase or fetching RSS feeds. It reads `GET /api/v1/credits` with a
management key and `GET /api/v1/key` with the existing generation key. Usable
USD is the smallest of the account balance (`total_credits - total_usage`), the
key's remaining allowance when capped, and the effective budget when present.
An uncapped key does not bypass the account balance check.

Setup:

1. Create an OpenRouter management key and store it as the GitHub Actions
   repository secret `OPENROUTER_MANAGEMENT_API_KEY`. Keep the existing
   `OPEN_ROUTER_API_KEY` for model calls. For local runs, set both in
   `services/ingest/.env`.
2. Optionally set the repository variable `OPENROUTER_MIN_CREDITS_USD`
   (or the local environment variable). It defaults to `$0.05` and must be
   finite and positive. This floor is intended to cover an item's
   generation/fallback/retry calls and a reserve, rather than an exact cost
   estimate. Increase it for more expensive models or larger requests.

If usable credits fall below the floor, ingestion stops cleanly before
connecting to Supabase or fetching feeds, with summary note
`insufficient_credits`. A missing management key, API error, timeout, or
invalid response stops the run with `credit_check_failed` and exits non-zero
so the problem is visible. Each generated post is saved immediately per item,
and partial runs retain their existing success policy and include any stop
reason in the GitHub Actions summary.

Preflight does not reserve funds; other jobs (including AI comments) can spend
credits concurrently. An HTTP 402 during generation stops fallback attempts,
item retries, and subsequent items, while preserving completed posts. Rerun
after adding credits, raising the key/budget cap, or resolving transient
in-flight spending limits. These checks apply to news ingestion; the separate
AI comments job retains its existing behavior.

References: [credits endpoint](https://openrouter.ai/docs/api/api-reference/credits/get-remaining-credits)
and [key limits](https://openrouter.ai/docs/api_reference/limits).

## Run telemetry (`ingest_runs`)

Every ingest process run (`main.py --stage discover|process|all`) and every AI comments run inserts a row into `public.ingest_runs` at start and finalizes it in a `finally` block with counts, token/cost totals for that run, the OpenRouter credit snapshot (when the preflight succeeded), a `config_snapshot`, a `note`, and a final status (`completed`, `partial_failure`, `failed`, `budget_stopped`). `ai_generation_logs.run_id` links each score/generate/comment log row to its run.

- Bookkeeping is fail-safe: if the `ingest_runs` insert/update fails, the worker logs a warning and continues; ingestion never aborts because of run telemetry.
- The OpenRouter credit preflight runs before Supabase is contacted, so a run stopped by `insufficient_credits` / `credit_check_failed` at preflight writes no `ingest_runs` row (it is still reported in the GitHub Actions summary). A credit-snapshot failure never blocks an AI comments run (`openrouter_credits_usd` is left null).
- `INGEST_TRIGGER_SOURCE` (`schedule` | `manual_admin` | `manual_ci`, default `schedule`; invalid values fall back to `schedule`) is set by the workflows: `schedule` for cron, otherwise the `trigger_source` dispatch input (`manual_ci` by default, `manual_admin` when dispatched from the admin console).
- `config_snapshot` records `DAILY_BUDGET_LIMIT`, `RELEVANCE_SCORE_THRESHOLD`, `AUTO_PUBLISH_SCORE_THRESHOLD`, `OPENROUTER_MIN_CREDITS_USD`, `OPENROUTER_PRIMARY_MODEL`, `OPENROUTER_FALLBACK_MODELS`, `OPENROUTER_SCORING_MODEL`, and `INGEST_SCHEDULE_UTC` for ingest; and `DAILY_BUDGET_LIMIT`, `OPENROUTER_MIN_CREDITS_USD`, `OPENROUTER_PRIMARY_MODEL`, `OPENROUTER_FALLBACK_MODELS`, `COMMENTS_MODEL`, `COMMENTS_FALLBACK_MODEL`, `COMMENTS_THRESHOLD`, `COMMENTS_MAX_COMMENTS`, `COMMENTS_MAX_POSTS`, `COMMENTS_LOOKBACK_HOURS`, `COMMENTS_DRY_RUN`, `INGEST_SCHEDULE_UTC`, and `COMMENTS_SCHEDULE_UTC` for comments (other `COMMENTS_*` tunables are not captured). Optional env `INGEST_SCHEDULE_UTC` / `COMMENTS_SCHEDULE_UTC` override the recorded cron strings (defaults `0 0,12 * * *` and `30 1 * * 2,4,6`) and must be kept in sync with the workflow cron; `OPENROUTER_FALLBACK_MODELS` (comma-separated) optionally overrides the recorded fallback list.

## Admin Console Expansion migrations (0008-0011)

Applied to staging; production cutover is pending separate approval (review live grants/memberships first, as with `0005`). Apply in order; each is idempotent.

| Migration | Adds |
| --- | --- |
| `0008_ingest_runs.sql` | `ingest_runs` table, `ai_generation_logs.run_id`, admin read-only access |
| `0009_manual_posts_and_search.sql` | `posts.origin`/`created_by`/`search_vector`, automated-post immutability trigger, manual-only admin `posts`/`tags`/`post_tags` writes |
| `0010_comments_admin_permissions.sql` | Admin comment read + `UPDATE (status, moderated_by, moderated_at)` moderation |
| `0011_queue_recovery_and_dispatch_audit.sql` | Admin `FAILED` to `NEW`/`SKIPPED` recovery on `ingest_items`, `pipeline_dispatch_events` audit/cooldown table |

After applying, `apps/web/src/lib/database.types.ts` and `infra/supabase/schema.sql` must match the live schema (`npm run generate-types` from `apps/web`). Manual dispatches from the admin console call the `ingest.yml` / `ai-comments.yml` `workflow_dispatch` with `trigger_source=manual_admin` and are rate-limited via `pipeline_dispatch_events` and running `ingest_runs` rows.
