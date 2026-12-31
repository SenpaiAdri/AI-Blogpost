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

## Admin migration in progress (2026-10-30)

The current React/Vite admin and Spring Boot backend remain the deployed system. A separate admin worktree implements the approved TanStack Start replacement: server-owned Supabase Google Auth with HTTP-only cookies, a per-request restricted Postgres connection through cache-disabled Hyperdrive, and Cloudflare Workers Free. Public web and ingest boundaries remain unchanged.

Migration `0005_admin_permissions.sql` is a proposed permission contract, tested only against disposable local PostgreSQL. It adds no columns and has not been applied to production. It limits anon/authenticated reads to public posts/tags/post-tags/approved comments, denies private tables and mutations, preserves service-role worker access, and defines an unprivileged NOLOGIN admin group. A separate login credential is provisioned outside source control after live grants and memberships are inspected.

Real Google flow, direct Supabase Data API checks, staging target mapping, and Workers CPU feasibility remain release gates. This document does not describe the replacement as live.
