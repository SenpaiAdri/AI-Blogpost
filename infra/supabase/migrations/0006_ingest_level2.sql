-- Level 2 durable ingestion queue, cost telemetry, and draft publish contract.
-- Review effective live grants/memberships before any separately approved production cutover.
-- Apply to disposable local/staging data first.
BEGIN;

CREATE TABLE IF NOT EXISTS public.ingest_items (
  id uuid primary key default gen_random_uuid(),
  canonical_url text not null unique,
  url text not null,
  source_name text not null,
  title text not null,
  snippet text,
  published_at timestamptz,
  status text not null default 'NEW' check (status in ('NEW', 'SCRAPED', 'SCORED', 'DRAFTED', 'PUBLISHED', 'SKIPPED', 'FAILED')),
  cluster_key text,
  secondary_sources jsonb not null default '[]'::jsonb,
  scraped_content text,
  relevance_score numeric(4,2),
  score_reason text,
  attempts integer not null default 0,
  next_retry_at timestamptz,
  locked_by text,
  locked_at timestamptz,
  last_error text,
  post_id uuid references public.posts(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

COMMENT ON TABLE public.ingest_items IS
  'Durable Level 2 ingestion queue. Written by the Python ingestion worker (service_role); read-only for admin.';

CREATE INDEX IF NOT EXISTS ingest_items_status_retry_created_idx
  ON public.ingest_items (status, next_retry_at, created_at);

CREATE INDEX IF NOT EXISTS ingest_items_cluster_key_idx
  ON public.ingest_items (cluster_key)
  WHERE cluster_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS ingest_items_status_locked_at_idx
  ON public.ingest_items (status, locked_at);

ALTER TABLE public.ai_generation_logs
  ADD COLUMN IF NOT EXISTS input_tokens integer,
  ADD COLUMN IF NOT EXISTS output_tokens integer,
  ADD COLUMN IF NOT EXISTS cost_usd numeric(10,6),
  ADD COLUMN IF NOT EXISTS stage text;

CREATE INDEX IF NOT EXISTS ai_generation_logs_cost_created_at_idx
  ON public.ai_generation_logs (created_at)
  WHERE cost_usd IS NOT NULL;

ALTER TABLE public.posts
  ADD COLUMN IF NOT EXISTS ingest_item_id uuid unique references public.ingest_items(id) on delete set null;

DO $$
DECLARE
  v_conname text;
BEGIN
  FOR v_conname IN
    SELECT c.conname
    FROM pg_constraint c
    WHERE c.conrelid = 'public.post_moderation_events'::regclass
      AND c.contype = 'c'
      AND (
        c.conname = 'post_moderation_events_action_check'
        OR pg_get_constraintdef(c.oid) ~* '\yaction\y'
      )
  LOOP
    EXECUTE format('ALTER TABLE public.post_moderation_events DROP CONSTRAINT %I', v_conname);
  END LOOP;

  ALTER TABLE public.post_moderation_events
    ADD CONSTRAINT post_moderation_events_action_check
    CHECK (action IN ('UNPUBLISH', 'PUBLISH'));
END $$;

REVOKE ALL ON public.ingest_items FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.ingest_items TO service_role;
GRANT SELECT ON public.ingest_items TO aiblogpost_admin;
GRANT UPDATE (published_at) ON public.posts TO aiblogpost_admin;

ALTER TABLE public.ingest_items ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS public_deny ON public.ingest_items;
CREATE POLICY public_deny ON public.ingest_items AS RESTRICTIVE FOR ALL TO anon, authenticated USING (false) WITH CHECK (false);
DROP POLICY IF EXISTS admin_read ON public.ingest_items;
CREATE POLICY admin_read ON public.ingest_items FOR SELECT TO aiblogpost_admin USING (true);

CREATE OR REPLACE FUNCTION public.claim_ingest_items(
  p_worker_id text,
  p_batch_size integer default 5,
  p_max_attempts integer default 3,
  p_lease_seconds integer default 900
)
RETURNS SETOF public.ingest_items
LANGUAGE sql
SECURITY INVOKER
SET search_path = public
AS $$
  WITH candidates AS (
    SELECT id
    FROM public.ingest_items
    WHERE (
      status IN ('NEW', 'SCRAPED', 'SCORED')
      OR (
        status = 'FAILED'
        AND attempts < p_max_attempts
        AND (next_retry_at IS NULL OR next_retry_at <= now())
      )
    )
    AND (
      locked_at IS NULL
      OR locked_at < now() - make_interval(secs => p_lease_seconds)
    )
    ORDER BY published_at DESC NULLS LAST, created_at ASC
    LIMIT GREATEST(p_batch_size, 0)
    FOR UPDATE SKIP LOCKED
  )
  UPDATE public.ingest_items i
  SET
    locked_by = p_worker_id,
    locked_at = now(),
    updated_at = now()
  FROM candidates c
  WHERE i.id = c.id
  RETURNING i.*;
$$;

REVOKE ALL ON FUNCTION public.claim_ingest_items(text, integer, integer, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_ingest_items(text, integer, integer, integer) TO service_role;

COMMIT;
