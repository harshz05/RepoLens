\set ON_ERROR_STOP on
\getenv app_password REPOLENS_APP_DB_PASSWORD
\getenv migration_password REPOLENS_MIGRATION_DB_PASSWORD
\getenv admin_password POSTGRES_PASSWORD

SELECT :'admin_password' ~ '^[a-fA-F0-9]{64}$'
   AND :'migration_password' ~ '^[a-fA-F0-9]{64}$'
   AND :'app_password' ~ '^[a-fA-F0-9]{64}$'
   AND :'admin_password' <> :'migration_password'
   AND :'admin_password' <> :'app_password'
   AND :'migration_password' <> :'app_password' AS valid_passwords
\gset
\if :valid_passwords
\else
    \echo 'Use three distinct 32-byte hex database passwords'
    DO $$BEGIN RAISE EXCEPTION 'Invalid production password configuration'; END$$;
\endif

CREATE EXTENSION vector;
CREATE ROLE repolens_migrator LOGIN PASSWORD :'migration_password';
CREATE ROLE repolens_app LOGIN PASSWORD :'app_password';
REVOKE CONNECT, TEMPORARY ON DATABASE repolens FROM PUBLIC;
GRANT CONNECT ON DATABASE repolens TO repolens_app, repolens_migrator;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO repolens_migrator;
GRANT USAGE ON SCHEMA public TO repolens_app;
ALTER DEFAULT PRIVILEGES FOR ROLE repolens_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO repolens_app;
ALTER DEFAULT PRIVILEGES FOR ROLE repolens_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO repolens_app;
