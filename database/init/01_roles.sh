#!/usr/bin/env bash
set -euo pipefail

# Creates the least-privilege application role (SMIP_APP_USER) separate from the
# migration/owner role (POSTGRES_USER). Runs automatically on fresh Postgres
# volume initialization via /docker-entrypoint-initdb.d.

APP_USER="${SMIP_APP_USER:-smip_app}"
APP_PASSWORD="${SMIP_APP_PASSWORD:?SMIP_APP_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=app_user="$APP_USER" \
  --set=app_password="$APP_PASSWORD" \
  --set=db_name="$POSTGRES_DB" \
  --set=migrator_user="$POSTGRES_USER" <<'EOSQL'
CREATE EXTENSION IF NOT EXISTS pgcrypto;

SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT',
    :'app_user',
    :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

-- Restrict public schema creation so application role cannot run DDL.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_user";
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";

-- Grant DML on any existing tables/sequences.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"app_user";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"app_user";

-- Automatically grant DML on all future tables/sequences created by the migrator role.
ALTER DEFAULT PRIVILEGES FOR ROLE :"migrator_user" IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"app_user";

ALTER DEFAULT PRIVILEGES FOR ROLE :"migrator_user" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO :"app_user";
EOSQL
