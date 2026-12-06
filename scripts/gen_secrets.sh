#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${1:-.env}"
if [[ -f "${ENV_FILE}" ]]; then
  echo "${ENV_FILE} already exists. Remove or back it up before regenerating."
  exit 1
fi

rand_hex() {
  openssl rand -hex 32
}

umask 077
cp .env.example "${ENV_FILE}"

# Generate strong cryptographic secrets
PG_PASS="$(rand_hex)"
REDIS_PASS="$(rand_hex)"
MCP_SECRET="$(rand_hex)"
APPROVAL_SECRET="$(rand_hex)"
BUS_SECRET="$(rand_hex)"
CREATE_TOK="$(rand_hex)"
REVIEW_TOK="$(rand_hex)"
DASH_SECRET="$(rand_hex)"
TG_WEBHOOK_SEC="$(rand_hex)"
MARIADB_ROOT="$(rand_hex)"
MARIADB_PASS="$(rand_hex)"
GRAFANA_PASS="$(rand_hex | cut -c1-24)"

# Cross-platform sed in-place helper
replace_var() {
  local key="$1"
  local val="$2"
  python3 -c "
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text()
k, v = sys.argv[2], sys.argv[3]
text = re.sub(rf'^{re.escape(k)}=.*$', f'{k}={v}', text, flags=re.MULTILINE)
p.write_text(text)
" "${ENV_FILE}" "${key}" "${val}"
}

replace_var "POSTGRES_PASSWORD" "${PG_PASS}"
replace_var "DATABASE_URL" "postgresql://ts_office:${PG_PASS}@postgres:5432/ts_office"
replace_var "REDIS_PASSWORD" "${REDIS_PASS}"
replace_var "REDIS_URL" "redis://:${REDIS_PASS}@redis:6379/0"
replace_var "MCP_GATEWAY_TOKEN_SECRET" "${MCP_SECRET}"
replace_var "APPROVAL_GATEWAY_SECRET" "${APPROVAL_SECRET}"
replace_var "BUS_SIGNING_SECRET" "${BUS_SECRET}"
replace_var "APPROVAL_CREATE_TOKEN" "${CREATE_TOK}"
replace_var "APPROVAL_REVIEWER_TOKEN" "${REVIEW_TOK}"
replace_var "DASHBOARD_SESSION_SECRET" "${DASH_SECRET}"
replace_var "TELEGRAM_WEBHOOK_SECRET" "${TG_WEBHOOK_SEC}"
replace_var "MARIADB_ROOT_PASSWORD" "${MARIADB_ROOT}"
replace_var "MARIADB_PASSWORD" "${MARIADB_PASS}"
replace_var "GRAFANA_ADMIN_PASSWORD" "${GRAFANA_PASS}"

chmod 600 "${ENV_FILE}"
echo "Generated strong secrets in ${ENV_FILE} (chmod 600)."
echo "Set your LLM API keys, DASHBOARD_ADMIN_PASSWORD_HASH, and connector credentials before running 'make up'."
