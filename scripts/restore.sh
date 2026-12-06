#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup_file.sql.gz.gpg>" >&2
  exit 1
fi
if [[ -z "${BACKUP_PASSPHRASE:-}" ]]; then
  echo "BACKUP_PASSPHRASE is required to decrypt backup." >&2
  exit 1
fi

BACKUP_FILE="$1"
CHECKSUM_FILE="${BACKUP_FILE}.sha256"
if [[ ! -f "${BACKUP_FILE}" || ! -f "${CHECKSUM_FILE}" ]]; then
  echo "Backup or checksum file missing: ${BACKUP_FILE}" >&2
  exit 1
fi

echo "Verifying SHA-256 checksum..."
if command -v sha256sum >/dev/null 2>&1; then
  sha256sum -c "${CHECKSUM_FILE}"
else
  shasum -a 256 -c "${CHECKSUM_FILE}"
fi

TMP_SQL="$(mktemp)"
trap 'rm -f "${TMP_SQL}"' EXIT

gpg --batch --yes --passphrase-fd 3 --decrypt "${BACKUP_FILE}" 3<<<"${BACKUP_PASSPHRASE}" \
  | gunzip > "${TMP_SQL}"

if ! head -n 5 "${TMP_SQL}" | grep -qE '^(--|SET |CREATE |SELECT )'; then
  echo "Refusing restore: decrypted payload does not look like plain PostgreSQL SQL." >&2
  exit 1
fi

echo "Restoring PostgreSQL from verified backup..."
docker compose exec -T postgres psql -U "${POSTGRES_USER:-ts_office}" -d "${POSTGRES_DB:-ts_office}" < "${TMP_SQL}"
echo "Restore complete."
