-- Durable run-level telemetry for ingest and AI comments pipelines (Admin Console Expansion Phase 1).
-- Idempotent across fresh, staging, and production databases.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS public.ingest_runs (
  id uuid primary key default gen_random_uuid(),
  pipeline text not null check (pipeline in ('ingest', 'ai_comments')),
  trigger_source text not null default 'schedule' check (trigger_source in ('schedule', 'manual_admin', 'manual_ci')),
  stage text,
  status text not null default 'running' check (status in ('running', 'completed', 'partial_failure', 'failed', 'budget_stopped')),
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  discovered_count integer not null default 0,
  processed_count integer not null default 0,
  posts_published_count integer not null default 0,
  posts_drafted_count integer not null default 0,
  comments_created_count integer not null default 0,
  skipped_count integer not null default 0,
  error_count integer not null default 0,
  total_input_tokens integer not null default 0,
  total_output_tokens integer not null default 0,
  total_cost_usd numeric(10,6) not null default 0,
  openrouter_credits_usd numeric(12,6),
  config_snapshot jsonb not null default '{}'::jsonb,
  note text,
  created_at timestamptz not null default now()
);

COMMENT ON TABLE public.ingest_runs IS
  'Durable run-level telemetry for ingest and AI comments workers. Written by service_role; read-only for admin.';

CREATE INDEX IF NOT EXISTS ingest_runs_pipeline_started_at_idx
  ON public.ingest_runs (pipeline, started_at DESC);

CREATE INDEX IF NOT EXISTS ingest_runs_started_at_idx
  ON public.ingest_runs (started_at DESC);

ALTER TABLE public.ai_generation_logs
  ADD COLUMN IF NOT EXISTS run_id uuid references public.ingest_runs(id) on delete set null;

CREATE INDEX IF NOT EXISTS ai_generation_logs_run_id_idx
  ON public.ai_generation_logs (run_id)
  WHERE run_id IS NOT NULL;

REVOKE ALL ON public.ingest_runs FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.ingest_runs TO service_role;
GRANT SELECT ON public.ingest_runs TO aiblogpost_admin;

ALTER TABLE public.ingest_runs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS public_deny ON public.ingest_runs;
CREATE POLICY public_deny ON public.ingest_runs AS RESTRICTIVE FOR ALL TO anon, authenticated USING (false) WITH CHECK (false);
DROP POLICY IF EXISTS admin_read ON public.ingest_runs;
CREATE POLICY admin_read ON public.ingest_runs FOR SELECT TO aiblogpost_admin USING (true);

COMMIT;
