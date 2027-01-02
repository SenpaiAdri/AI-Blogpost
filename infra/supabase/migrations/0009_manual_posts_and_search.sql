-- Phase 2: Manual post authoring, origin/immutability enforcement, full-text search vector,
-- and least-privilege tags/post_tags/posts permissions for aiblogpost_admin.
-- Idempotent across fresh, staging, and production databases.
BEGIN;
SET LOCAL lock_timeout = '5s';

ALTER TABLE public.posts
  ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'automated'
    CHECK (origin IN ('automated', 'manual')),
  ADD COLUMN IF NOT EXISTS created_by text,
  ADD COLUMN IF NOT EXISTS search_vector tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', coalesce(title, '')), 'A')
    || setweight(to_tsvector('english', coalesce(slug, '')), 'A')
    || setweight(to_tsvector('english', coalesce(excerpt, '')), 'B')
    || setweight(to_tsvector('english', coalesce(ai_model, '')), 'C')
  ) STORED;

ALTER TABLE public.posts
  DROP CONSTRAINT IF EXISTS posts_manual_no_ingest_item_check;

ALTER TABLE public.posts
  ADD CONSTRAINT posts_manual_no_ingest_item_check
  CHECK (origin <> 'manual' OR ingest_item_id IS NULL);

CREATE INDEX IF NOT EXISTS posts_search_vector_gin_idx
  ON public.posts USING gin (search_vector);

CREATE INDEX IF NOT EXISTS posts_origin_created_at_idx
  ON public.posts (origin, created_at DESC);

CREATE OR REPLACE FUNCTION public.enforce_automated_post_immutability()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = public
AS $$
BEGIN
  IF pg_has_role(current_user, 'aiblogpost_admin', 'MEMBER')
     AND NOT pg_has_role(current_user, 'service_role', 'MEMBER')
     AND current_user NOT IN ('postgres', 'supabase_admin') THEN
    IF NEW.origin IS DISTINCT FROM OLD.origin THEN
      RAISE EXCEPTION 'post origin cannot be changed by admin' USING ERRCODE = '42501';
    END IF;
    IF OLD.origin = 'automated' AND (
      NEW.title IS DISTINCT FROM OLD.title
      OR NEW.slug IS DISTINCT FROM OLD.slug
      OR NEW.tldr IS DISTINCT FROM OLD.tldr
      OR NEW.content IS DISTINCT FROM OLD.content
      OR NEW.excerpt IS DISTINCT FROM OLD.excerpt
      OR NEW.cover_image IS DISTINCT FROM OLD.cover_image
      OR NEW.source_url IS DISTINCT FROM OLD.source_url
      OR NEW.ai_model IS DISTINCT FROM OLD.ai_model
      OR NEW.ingest_item_id IS DISTINCT FROM OLD.ingest_item_id
      OR NEW.created_by IS DISTINCT FROM OLD.created_by
    ) THEN
      RAISE EXCEPTION 'automated post content is read-only for admin' USING ERRCODE = '42501';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS enforce_automated_post_immutability ON public.posts;
CREATE TRIGGER enforce_automated_post_immutability
  BEFORE UPDATE ON public.posts
  FOR EACH ROW
  EXECUTE FUNCTION public.enforce_automated_post_immutability();

-- Least-privilege grants & RLS for aiblogpost_admin (preserving all anon/authenticated boundaries).
GRANT INSERT (
  slug, title, tldr, content, excerpt, cover_image,
  is_published, published_at, source_url, ai_model, origin, created_by
) ON public.posts TO aiblogpost_admin;

GRANT UPDATE (
  title, slug, excerpt, tldr, content, cover_image,
  source_url, updated_at, is_published, published_at
) ON public.posts TO aiblogpost_admin;

DROP POLICY IF EXISTS admin_insert_manual ON public.posts;
CREATE POLICY admin_insert_manual
  ON public.posts
  FOR INSERT
  TO aiblogpost_admin
  WITH CHECK (origin = 'manual' AND ingest_item_id IS NULL AND created_by IS NOT NULL);

GRANT SELECT, INSERT (name, slug) ON public.tags TO aiblogpost_admin;
GRANT USAGE, SELECT ON SEQUENCE public.tags_id_seq TO aiblogpost_admin;

DROP POLICY IF EXISTS admin_read ON public.tags;
CREATE POLICY admin_read
  ON public.tags
  FOR SELECT
  TO aiblogpost_admin
  USING (true);

DROP POLICY IF EXISTS admin_insert ON public.tags;
CREATE POLICY admin_insert
  ON public.tags
  FOR INSERT
  TO aiblogpost_admin
  WITH CHECK (true);

GRANT SELECT, INSERT (post_id, tag_id), DELETE ON public.post_tags TO aiblogpost_admin;

DROP POLICY IF EXISTS admin_read ON public.post_tags;
CREATE POLICY admin_read
  ON public.post_tags
  FOR SELECT
  TO aiblogpost_admin
  USING (true);

DROP POLICY IF EXISTS admin_insert_manual ON public.post_tags;
CREATE POLICY admin_insert_manual
  ON public.post_tags
  FOR INSERT
  TO aiblogpost_admin
  WITH CHECK (
    EXISTS (
      SELECT 1 FROM public.posts p
      WHERE p.id = post_id AND p.origin = 'manual'
    )
  );

DROP POLICY IF EXISTS admin_delete_manual ON public.post_tags;
CREATE POLICY admin_delete_manual
  ON public.post_tags
  FOR DELETE
  TO aiblogpost_admin
  USING (
    EXISTS (
      SELECT 1 FROM public.posts p
      WHERE p.id = post_id AND p.origin = 'manual'
    )
  );

COMMIT;
