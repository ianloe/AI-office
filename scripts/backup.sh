#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${BACKUP_PASSPHRASE:-}" ]]; then
  echo "BACKUP_PASSPHRASE is required for encrypted backups." >&2
  exit 1
fi

BACKUP_DIR="${BACKUP_DIR:-./backups}"
TIMESTAMP="$(TZ=Asia/Singapore date +%Y%m%d_%H%M%S)"
mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

OUT_FILE="${BACKUP_DIR}/ts_office_${TIMESTAMP}.sql.gz.gpg"
echo "Backing up and encrypting PostgreSQL to ${OUT_FILE}..."
umask 077
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-ts_office}" "${POSTGRES_DB:-ts_office}" \
  | gzip \
  | gpg --batch --yes --passphrase-fd 3 --symmetric --cipher-algo AES256 -o "${OUT_FILE}" 3<<<"${BACKUP_PASSPHRASE}"

chmod 600 "${OUT_FILE}"
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${OUT_FILE}" > "${OUT_FILE}.sha256"
else
  shasum -a 256 "${OUT_FILE}" > "${OUT_FILE}.sha256"
fi
chmod 600 "${OUT_FILE}.sha256"
echo "Encrypted backup and checksum created: ${OUT_FILE}"
