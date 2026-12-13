#!/bin/sh
# Выполняется образом postgres ОДИН раз, при создании пустого тома (скрипты из /docker-entrypoint-initdb.d).
# Таблицы создаёт Alembic (сервис migrate), а эта роль получит права на них через ALTER DEFAULT PRIVILEGES.
set -eu
psql -v ON_ERROR_STOP=1 -v app_password="$APP_DB_PASSWORD" --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -f /docker-entrypoint-initdb.d/roles.psql
