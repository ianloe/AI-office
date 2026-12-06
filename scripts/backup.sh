#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
TIMESTAMP="$(TZ=Asia/Singapore date +%Y%m%d_%H%M%S)"
mkdir -p "${BACKUP_DIR}"

echo "Backing up PostgreSQL to ${BACKUP_DIR}/ts_office_${TIMESTAMP}.sql.gz..."
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-ts_office}" "${POSTGRES_DB:-ts_office}" \
  | gzip > "${BACKUP_DIR}/ts_office_${TIMESTAMP}.sql.gz"
echo "Backup complete: ${BACKUP_DIR}/ts_office_${TIMESTAMP}.sql.gz"
