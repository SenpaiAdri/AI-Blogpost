-- Phase 4: Constrained FAILED ingest_items recovery for aiblogpost_admin
-- and durable manual workflow dispatch audit/cooldown table.
-- Idempotent across fresh, staging, and production databases.
BEGIN;
SET LOCAL lock_timeout = '5s';

-- 1. Constrained queue recovery on public.ingest_items (FAILED -> NEW | SKIPPED only)
GRANT UPDATE (
  status, attempts, next_retry_at, last_error, locked_by, locked_at, updated_at
) ON public.ingest_items TO aiblogpost_admin;

ALTER TABLE public.ingest_items ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS admin_recover_failed ON public.ingest_items;
CREATE POLICY admin_recover_failed
  ON public.ingest_items
  FOR UPDATE
  TO aiblogpost_admin
  USING (status = 'FAILED')
  WITH CHECK (status IN ('NEW', 'SKIPPED'));

-- 2. Durable manual dispatch audit & cooldown log
CREATE TABLE IF NOT EXISTS public.pipeline_dispatch_events (
  id uuid primary key default gen_random_uuid(),
  pipeline text not null check (pipeline in ('ingest', 'ai_comments')),
  workflow_file text not null,
  ref text not null default 'main',
  triggered_by text not null,
  status text not null check (status in ('dispatched', 'rejected', 'failed')),
  note text,
  created_at timestamptz not null default now()
);

COMMENT ON TABLE public.pipeline_dispatch_events IS
  'Audit and cooldown log for manual GitHub Actions workflow dispatches initiated from ai-blogpost-admin.';

CREATE INDEX IF NOT EXISTS pipeline_dispatch_events_pipeline_created_idx
  ON public.pipeline_dispatch_events (pipeline, created_at DESC);

REVOKE ALL ON public.pipeline_dispatch_events FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.pipeline_dispatch_events TO service_role;
GRANT SELECT, INSERT (pipeline, workflow_file, ref, triggered_by, status, note)
  ON public.pipeline_dispatch_events TO aiblogpost_admin;

ALTER TABLE public.pipeline_dispatch_events ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS public_deny ON public.pipeline_dispatch_events;
CREATE POLICY public_deny
  ON public.pipeline_dispatch_events
  AS RESTRICTIVE
  FOR ALL
  TO anon, authenticated
  USING (false)
  WITH CHECK (false);

DROP POLICY IF EXISTS admin_read ON public.pipeline_dispatch_events;
CREATE POLICY admin_read
  ON public.pipeline_dispatch_events
  FOR SELECT
  TO aiblogpost_admin
  USING (true);

DROP POLICY IF EXISTS admin_insert ON public.pipeline_dispatch_events;
CREATE POLICY admin_insert
  ON public.pipeline_dispatch_events
  FOR INSERT
  TO aiblogpost_admin
  WITH CHECK (triggered_by IS NOT NULL);

COMMIT;
