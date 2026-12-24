#!/bin/sh
# Compose only. Initialize missing objects even after an interrupted first boot.
set -eu
if [ "${1:-}" = healthcheck ]; then
    export PGPASSWORD
    PGPASSWORD=$(cat /run/secrets/router-db)
    test -n "$PGPASSWORD"
    exec psql -w -h 127.0.0.1 -U "$PGUSER" -d "$PGDATABASE" -Atqc "SELECT 1"
fi

export POSTGRES_PASSWORD
POSTGRES_PASSWORD=$(head -c 48 /dev/urandom | base64)
(
    until pg_isready -q -h 127.0.0.1 -U postgres -d postgres; do sleep 1; done
    export DB_PASSWORD
    DB_PASSWORD=$(cat /run/secrets/router-db)
    test -n "$DB_PASSWORD"
    psql -v ON_ERROR_STOP=1 --username postgres --dbname postgres <<'SQL'
\getenv password DB_PASSWORD
\getenv role PGUSER
\getenv database PGDATABASE
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'role', :'password')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'role') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'database', :'role')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'database') \gexec
SQL
) &
exec docker-entrypoint.sh postgres
