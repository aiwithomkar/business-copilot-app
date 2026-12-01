-- Apply with the migration/admin role before using voice campaign endpoints on Postgres.
BEGIN;
SET LOCAL search_path TO operator_os, pg_catalog;
CREATE TABLE IF NOT EXISTS voice_campaign_requests (
    request_key TEXT PRIMARY KEY, request_fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL, body TEXT NOT NULL
);
REVOKE ALL ON voice_campaign_requests FROM PUBLIC;
DO $permissions$
DECLARE role_name TEXT;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON operator_os.voice_campaign_requests FROM %I', role_name);
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='operator_os_app') THEN
        GRANT SELECT,INSERT,UPDATE,DELETE ON operator_os.voice_campaign_requests TO operator_os_app;
    END IF;
END
$permissions$;
INSERT INTO schema_migrations(version) VALUES ('003') ON CONFLICT(version) DO NOTHING;
COMMIT;
