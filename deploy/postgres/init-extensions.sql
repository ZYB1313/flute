-- =====================================================================
-- kb-site -- PostgreSQL bootstrap
--
-- Mounted at /docker-entrypoint-initdb.d/ by docker compose, so it runs
-- automatically the FIRST time the data volume is created. It is
-- idempotent, so it is safe to re-run manually:
--
--   docker compose -f deploy/docker-compose.core.yml exec postgres \
--     psql -U kbsite -d kbsite -f /docker-entrypoint-initdb.d/10-extensions.sql
--
-- Extensions used:
--   pg_trgm  -- trigram similarity, powers fuzzy title/body matching and
--               the GIN indexes behind B9 search and E6/E7 duplicate
--               detection.
--   unaccent -- folds diacritics so "resume" matches "résumé"; harmless
--               for CJK content and useful for mixed-language libraries.
--
-- NOTE: `CREATE EXTENSION` requires superuser. Inside the official
-- postgres image the POSTGRES_USER is a superuser, so this succeeds.
-- On managed hosting (RDS / Cloud SQL / Azure) these two extensions are
-- usually available but must be enabled by the provider's own console
-- or by a migration user with rds_superuser. If your host does not
-- offer `unaccent`, delete that line -- the application degrades
-- gracefully (see backend/app/services/search/backends/pg.py).
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

-- Report what is active so the container log confirms the bootstrap ran.
SELECT extname AS installed_extension, extversion AS version
FROM pg_extension
WHERE extname IN ('pg_trgm', 'unaccent')
ORDER BY extname;
