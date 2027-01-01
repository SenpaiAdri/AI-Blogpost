# AI Blogpost Architecture

AI Blogpost is a small polyglot system: a Next.js web app, a Python ingestion worker, and Supabase as the shared persistence layer.

It is not a classic monolith because the read path and write path run as separate runtimes. It is also not a formal package-managed monorepo yet. The repo is structured as a lightweight monorepo-style project with explicit app, service, infrastructure, and documentation boundaries.

## Runtime Boundaries

```mermaid
flowchart LR
  rssFeeds[RSS Feeds] --> ingestWorker[Python Ingest Worker]
  ingestWorker --> openRouter[OpenRouter API]
  openRouter --> ingestWorker
  ingestWorker --> supabase[(Supabase)]
  nextWeb[Next.js Web App] --> supabase
  users[Readers] --> nextWeb
  githubActions[GitHub Actions Schedule] --> ingestWorker
```

## Components

- `apps/web`: Next.js app that renders the public site, blog detail pages, tag filtering, and markdown content.
- `services/ingest`: Python worker running the Level 2 durable stage-based pipeline—fetching RSS feeds, queuing unseen candidates in `ingest_items`, scraping article context, scoring relevance and clustering duplicates via OpenRouter, generating and validating posts, routing items to draft or auto-publish, and writing to Supabase. It also hosts the separate selective AI comments batch pipeline (`src/comments/runner.py`).
- `infra/supabase`: Database contract documentation and migration location.
- `.github/workflows`: Scheduled automation for ingestion (`ingest.yml`), AI comments (`ai-comments.yml`), and RSS health checks (`rss-health.yml`).

## Data Flow

1. GitHub Actions starts the ingest worker on a schedule or manual dispatch (`--stage discover` followed by `--stage process`).
2. The `discover` stage fetches RSS feeds, applies the tiered keyword gate (AI/SWE core terms pass; security/infra/hardware/big-tech/quantum/robotics require an AI or SWE co-signal), deduplicates against existing posts, and enqueues unseen items into `public.ingest_items` with zero LLM spend.
3. The `process` stage runs the OpenRouter credit preflight, loads UTC daily spend from `ai_generation_logs`, claims queued items atomically, and scrapes and caches article content when available.
4. OpenRouter models score relevance, extract story signatures for cross-source clustering, and generate structured post data (using the configured primary/fallback model chain).
5. The worker validates and stores the post, tags, sources, and token/cost telemetry in Supabase, routing high-scoring items to auto-publish and lower-scoring items above the minimum threshold to drafts for admin review.
6. The Next.js app reads published posts, tags, related posts, and approved comments from Supabase and renders them for readers.
7. Separately, `ai-comments.yml` runs `src/comments/runner.py` to score recent posts and generate selective AI comments through OpenRouter.

## Architectural Decision

Keep the web app and ingest worker separate. The worker has long-running, network-heavy responsibilities that fit a scheduled batch process better than a request/response web server.

Supabase is the correct integration point at this scale. If the product grows, the next major architecture step should be queue-backed ingestion, not merging the worker into the web app.

## Admin Dashboard

The admin dashboard (`ai-blogpost-admin`) runs as a TanStack Start app on Cloudflare Workers (`ai-blogpost-admin-production`) using server-owned Supabase Google Auth with HTTP-only cookies and a per-request restricted PostgreSQL connection (`aiblogpost_admin`) through cache-disabled Hyperdrive. Public web and ingest boundaries remain unchanged.

Migrations `0005_admin_permissions.sql`, `0006_ingest_level2.sql`, and `0007_prod_indexes_and_rls_cleanup.sql` are applied in production: anon/authenticated reads are limited to published posts, tags, post-tags, and approved comments; private tables and mutations are denied; `service_role` worker access is preserved; and `aiblogpost_admin` holds scoped read/moderation/topic/source permissions. The legacy Spring Boot backend (`ai-blogpost-backend`) and legacy Cloudflare Pages deployment have been retired and archived.
