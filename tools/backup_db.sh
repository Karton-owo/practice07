#!/bin/sh
# Резервное копирование БД jira_analytics.
#
# Формат: pg_dump -Fc (custom) — сжатый дамп, восстанавливается pg_restore,
# можно выборочно ресторнуть одну таблицу. Имя: jira_analytics_YYYYMMDD_HHMMSS.dump.
# Retention: файлы старше RETENTION_DAYS дней удаляются (по умолчанию 7).
#
# Запуск по расписанию: сервис `backup` в docker-compose.yml крутит этот
# скрипт раз в сутки (cron-подобный `sleep 86400`, см. комментарий в compose).
# Ручной запуск: docker compose run --rm backup -c "sh /tmp/backup_db.sh"
# (entrypoint сервиса уже приводит файл к LF).
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"

PGHOST="${PGHOST:-db}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-app}"
PGDATABASE="${PGDATABASE:-jira_analytics}"
export PGHOST PGPORT PGUSER PGDATABASE

STAMP="$(date +%Y%m%d_%H%M%S)"
TARGET="${BACKUP_DIR}/jira_analytics_${STAMP}.dump"

mkdir -p "$BACKUP_DIR"

# -Fc: custom format; --no-owner/--no-privileges — дамп переносим между
# окружениями, роли и ACL локальной БД в нём не нужны.
pg_dump -Fc --no-owner --no-privileges -f "$TARGET"

# Retention: оставляем только свежие дампы.
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'jira_analytics_*.dump' \
    -mtime +"$RETENTION_DAYS" -delete

echo "backup: ${TARGET} ($(wc -c < "$TARGET") bytes)"
