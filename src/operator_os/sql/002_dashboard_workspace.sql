-- Shared dashboard records; runtime credentials remain private to the local server.
BEGIN;
CREATE TABLE IF NOT EXISTS operator_os.dashboard_workspace (
    id TEXT PRIMARY KEY, revision INTEGER NOT NULL, updated_at TEXT NOT NULL,
    data_source TEXT NOT NULL, body TEXT NOT NULL
);
REVOKE ALL ON operator_os.dashboard_workspace FROM PUBLIC;
DO $permissions$
DECLARE role_name TEXT;
BEGIN
    FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
            EXECUTE format('REVOKE ALL ON operator_os.dashboard_workspace FROM %I', role_name);
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='operator_os_app') THEN
        GRANT SELECT,INSERT,UPDATE,DELETE ON operator_os.dashboard_workspace TO operator_os_app;
    END IF;
END
$permissions$;
INSERT INTO operator_os.schema_migrations(version) VALUES ('002') ON CONFLICT(version) DO NOTHING;
COMMIT;
