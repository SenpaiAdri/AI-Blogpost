-- Reconcile missing production indexes, cover ingest_items.post_id FK,
-- and remove legacy duplicate permissive RLS policies superseded by 0005.
-- Idempotent across fresh, staging, and production databases.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE INDEX IF NOT EXISTS posts_published_at_idx
  ON public.posts (published_at DESC)
  WHERE is_published = true;

CREATE INDEX IF NOT EXISTS posts_source_url_gin_idx
  ON public.posts USING gin (source_url);

CREATE INDEX IF NOT EXISTS post_tags_tag_id_idx
  ON public.post_tags (tag_id);

CREATE INDEX IF NOT EXISTS ingest_items_post_id_idx
  ON public.ingest_items (post_id);

DO $$
DECLARE
  missing_tables text[];
BEGIN
  SELECT array_agg(t.tablename ORDER BY t.tablename)
    INTO missing_tables
  FROM unnest(ARRAY['posts', 'post_tags', 'tags', 'comments']) AS t(tablename)
  WHERE NOT EXISTS (
    SELECT 1
    FROM pg_policies p
    WHERE p.schemaname = 'public'
      AND p.tablename = t.tablename
      AND p.policyname = 'public_read'
  );

  IF missing_tables IS NOT NULL THEN
    RAISE EXCEPTION
      'Cannot drop legacy policies before migration 0005_admin_permissions.sql creates public_read policy on: %',
      array_to_string(missing_tables, ', ');
  END IF;
END $$;

DROP POLICY IF EXISTS "Public posts are viewable by everyone" ON public.posts;
DROP POLICY IF EXISTS "Public post_tags are viewable by everyone" ON public.post_tags;
DROP POLICY IF EXISTS "Public tags are viewable by everyone" ON public.tags;
DROP POLICY IF EXISTS comments_read_approved ON public.comments;

COMMIT;
