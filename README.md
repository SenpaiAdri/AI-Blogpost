# AI Blogpost

AI Blogpost is an autonomous tech-news publishing platform focused on AI and software engineering. It watches RSS feeds, applies a tiered keyword gate (broader tech topics like security, infra, hardware, quantum, robotics, and big tech pass only with an AI or software-engineering co-signal), queues unseen stories, scrapes article context, scores and clusters duplicates, generates concise source-backed blog posts via OpenRouter models, and publishes high-scoring posts automatically—or saves lower-scoring items as drafts for admin review—to a Next.js site.

## Architecture

This is a polyglot repository with Supabase as the sole integration boundary (no direct HTTP calls between services):

- `apps/web` — Next.js 16 (React 19, Tailwind CSS v4, TypeScript) public site that reads published posts, tags, related posts, and approved comments from Supabase using the anon key (hosted on Vercel).
- `services/ingest` — Python 3.12 worker running the Level 2 durable stage-based ingestion pipeline (`--stage discover`, `--stage process`, `--stage all`) plus a separate selective AI comments pipeline (`src/comments/runner.py`), writing to Supabase with the service role key.
- `infra/supabase` — Database contract (`schema.sql`, ordered `migrations/`, and `seed.sql`).
- `.github/workflows` — Scheduled GitHub Actions:
  - `ingest.yml` — Twice daily (`0 0,12 * * *` UTC) and manual dispatch: RSS feed check, `--stage discover`, and `--stage process`.
  - `ai-comments.yml` — Tue/Thu/Sat (`30 1 * * 2,4,6` UTC) and manual dispatch: scores recent posts and generates selective AI comments.
  - `rss-health.yml` — Weekly Monday (`0 8 * * 1` UTC), PRs touching feed config/checks, pushes to `main`, and manual dispatch.

## AI Models (OpenRouter)

All LLM generation, relevance scoring, story-signature extraction, and AI comments run through **OpenRouter** (`OPEN_ROUTER_API_KEY`). Direct Gemini provider support is not used in this project.

Configurable defaults (see `services/ingest/src/config.py`):

- **Primary model:** `deepseek/deepseek-v4-flash-0731` (`OPENROUTER_PRIMARY_MODEL`)
- **Fallback model:** `z-ai/glm-5.3-flash` (`OPENROUTER_FALLBACK_MODEL`)
- **Scoring & story-signature model:** `OPENROUTER_SCORING_MODEL` (defaults to `OPENROUTER_PRIMARY_MODEL`)
- **AI comments models:** `COMMENTS_MODEL` / `COMMENTS_FALLBACK_MODEL` (default to the primary/fallback chain)

Cost controls:

- **Live credit preflight:** Checks available credits before `--stage process` (and `--stage all`) via `OPENROUTER_MANAGEMENT_API_KEY` and `OPENROUTER_MIN_CREDITS_USD` (default `$0.05`).
- **Persistent UTC daily spend tracking:** Sums `cost_usd` from `public.ai_generation_logs` and enforces `DAILY_BUDGET_LIMIT` (default `$2.0`, `0` = unlimited).

## Local Development

Copy the example environment files before running locally:

```bash
cp .env.example apps/web/.env.local
cp services/ingest/.env.example services/ingest/.env
```

### Web app

```bash
cd apps/web
npm install
npm run dev             # dev server on :3000
npm run lint            # ESLint
npm run typecheck       # tsc --noEmit
npm run build           # production build
npm run generate-types  # regenerates src/lib/database.types.ts (requires SUPABASE_PROJECT_ID)
```

### Ingest worker

```bash
cd services/ingest
python -m pip install -r requirements.txt
python src/main.py                    # full pipeline (--stage all)
python src/main.py --stage discover   # enqueue unseen RSS items (no LLM spend)
python src/main.py --stage process    # preflight, scrape, score/cluster, generate & publish/draft
python src/comments/runner.py         # score recent posts and generate AI comments
python -m unittest discover tests     # unit tests (no external services required)
python scripts/check_rss_feeds.py     # RSS endpoint health check
```

## Documentation

- [docs/architecture.md](docs/architecture.md) — runtime boundaries, data flow, and architectural decisions.
- [docs/local-development.md](docs/local-development.md) — local setup and testing instructions.
- [docs/operations.md](docs/operations.md) — scheduled workflows, Level 2 pipeline variables, OpenRouter credit checks, and database sync.
- [infra/supabase/README.md](infra/supabase/README.md) — shared database contract overview.

## License

Licensed under the [MIT License](LICENSE).
