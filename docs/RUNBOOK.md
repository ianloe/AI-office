# TS-Office Operations Runbook & Cost Report

## 1. Daily Operations (Asia/Singapore)
- **07:30 SGT**: Orchestrator generates Ian Loe's daily briefing (pending approvals, urgent enquiries, 14-day stale CRM deals, overdue invoices).
- **Friday 16:30 SGT**: Orchestrator generates the weekly summary.
- **Monitoring**:
  - Dashboard Control Centre: `http://localhost:8000/`
  - Administrative Console (LLM URL, API keys, models, Markdown skills editor): `http://localhost:8000/admin`
  - Prometheus: `http://localhost:9090`
  - Grafana: `http://localhost:3000`

## 2. Emergency Procedures
### Global Pause-All
To halt all 11 agents immediately:
- **CLI**: `make pause-all`
- **Dashboard**: Click **Pause All Agents** on `http://localhost:8000/`
- **Resume**: `docker compose exec -T redis redis-cli DEL ts:control:pause_all` or click **Resume All** on the dashboard.

### Single Agent Pause (Governance Kill-Switch)
To pause one agent (e.g., `enquiry`):
```bash
docker compose exec -T redis redis-cli SET ts:control:pause:enquiry 1
```

## 3. Secret Rotation & Incident Response
1. **Pause Immediately**: Run `make pause-all` (or click **Pause All Agents** in the dashboard).
2. **Rotate Compromised Secrets**:
   - Rotate `APPROVAL_GATEWAY_SECRET`, `MCP_GATEWAY_TOKEN_SECRET`, `BUS_SIGNING_SECRET`, `APPROVAL_CREATE_TOKEN`, `APPROVAL_REVIEWER_TOKEN`, and `DASHBOARD_SESSION_SECRET` in `.env` (or re-run `./scripts/gen_secrets.sh` against a backup).
   - Rotate any exposed external API keys (`ANTHROPIC_API_KEY`, `GOVERNANCE_API_KEY`, `EMAIL_PASSWORD`, `TELEGRAM_BOT_TOKEN`, `CRM_API_KEY`) at the respective provider.
   - Restart affected containers (`docker compose up -d --force-recreate`).
3. **Revoke In-Flight Tokens**: Flushing `ts:approval_jti:*` or rotating `APPROVAL_GATEWAY_SECRET` immediately invalidates all outstanding approval tokens.

## 4. Backup & Disaster Recovery
- **Encrypted Daily Backup**: Export `BACKUP_PASSPHRASE` (stored separately in a password manager, never in `.env` or git) and run `make backup` (creates AES-256 `.sql.gz.gpg` + `.sha256` in `./backups/` with `chmod 600`).
- **Verified Restore**: Export `BACKUP_PASSPHRASE` and run `./scripts/restore.sh ./backups/ts_office_YYYYMMDD_HHMMSS.sql.gz.gpg` (verifies SHA-256 checksum, decrypts, and checks SQL header before piping to `psql`).
- **RPO / RTO Targets**: RPO 24 hours (daily `pg_dump` + Redis AOF), RTO < 15 minutes via `docker compose up -d` and restore script.
- **Audit Integrity**: `audit_events` has Postgres triggers blocking `UPDATE`, `DELETE`, and `TRUNCATE`. Any tampering attempt raises a database exception.

---

## 5. Monthly Cost Estimate (SGD)

Estimates assume `claude-sonnet-4-6` (~SGD 4.05 / 1M input tokens, ~SGD 20.25 / 1M output tokens) for operational agents and `gpt-4o` (~SGD 3.38 / 1M input, ~SGD 13.50 / 1M output) for the independent Governance Agent, plus optional self-hosted VPS hosting (~SGD 25-55/month if not run on local hardware).

| Usage Tier | Monthly Workload | Est. LLM Tokens (In / Out) | LLM Cost (SGD/mo) | Cloud VPS (SGD/mo) | Total Est. (SGD/mo) |
|---|---|---|---|---|---|
| **Low** (Solo quiet month) | ~100 enquiries, 10 proposals, daily briefs | 3M in / 0.6M out | **SGD 24** | SGD 0 (local) - 28 | **SGD 24 - 52** |
| **Medium** (Active practice) | ~400 enquiries, 30 proposals, 4 workshops, weekly research | 12M in / 2.5M out | **SGD 99** | SGD 0 (local) - 45 | **SGD 99 - 144** |
| **High** (Peak conference/training) | ~1,200 enquiries, 60 proposals, 10 workshops, heavy RAG & audit | 35M in / 7M out | **SGD 284** | SGD 0 (local) - 65 | **SGD 284 - 349** |

Per-agent caps in `config/budgets.yaml` prevent runaway spend regardless of volume.
