-- Phase 3: Least-privilege comments moderation permissions for aiblogpost_admin
-- and author_type/status queue index.
-- Idempotent across fresh, staging, and production databases.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE INDEX IF NOT EXISTS comments_author_type_status_created_idx
  ON public.comments (author_type, status, created_at DESC);

GRANT SELECT ON public.comments TO aiblogpost_admin;
GRANT UPDATE (status, moderated_by, moderated_at) ON public.comments TO aiblogpost_admin;

ALTER TABLE public.comments ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS admin_read ON public.comments;
CREATE POLICY admin_read
  ON public.comments
  FOR SELECT
  TO aiblogpost_admin
  USING (true);

DROP POLICY IF EXISTS admin_moderate ON public.comments;
CREATE POLICY admin_moderate
  ON public.comments
  FOR UPDATE
  TO aiblogpost_admin
  USING (true)
  WITH CHECK (status IN ('pending', 'approved', 'rejected', 'spam'));

COMMIT;
