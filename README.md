![TS-Office Multi-Agent AI Back Office](docs/assets/ts-office-banner.jpg)

# TS-Office

Multi-agent AI back office for **Tactics Solutions**, an independent advisory, training, and speaking practice based in Singapore. Runs entirely from Docker Compose with strict least-privilege tool access, human-in-the-loop approvals, and independent governance auditing.

## Business Functions & Agent Capabilities

![TS-Office Business Function Map](docs/assets/ts-office-business-map.jpg)

TS-Office automates back-office workflows across 11 specialised agents (each in its own container, governed by `L0`-`L3` autonomy levels in [config/autonomy.yaml](config/autonomy.yaml)):

| # | Agent | Business Functions |
|---|---|---|
| 0 | **Orchestrator (Chief of Staff)** | Routes tasks across agents, resolves priority conflicts, owns the task board, and produces a **07:30 SGT daily briefing** and **Friday weekly summary**. |
| 1 | **Enquiry Agent** | Monitors the shared inbox (`enquiries@tacticssolutions.sg` via IONOS IMAP), quarantines untrusted inputs, classifies consulting/training/speaking/media enquiries, extracts key facts (organisation, need, budget signals, dates, urgency), drafts replies in Ian's voice, and triggers CRM/scheduling workflows. |
| 2 | **Scheduler Agent** | Checks Google Calendar availability in `Asia/Singapore`, avoids clashes, protects focus blocks and 30-minute travel buffers, proposes 3 SGT slots, prepares agendas, and queues external calendar invites with Meet/Zoom links for approval. |
| 3 | **CRM Agent** | Single owner of EspoCRM: deduplicates contacts and organisations, enriches records, logs every interaction, tracks pipeline stages, and flags **stale deals (14+ days untouched)**. |
| 4 | **Finance Agent** | Drafts quotes and invoices (**SGD** default, **USD** for overseas clients, **9% Singapore GST**), tracks payment status, drafts escalating overdue invoice chasers (gentle/firm/formal), logs expenses, and builds monthly cash + pipeline-weighted forecasts (never moves money or submits IRAS filings). |
| 5 | **Proposals & Contracts Agent** | Generates **A4** proposals, statements of work (SOWs), and training quotations from templates using CRM context, and flags non-standard commercial/legal clauses (e.g. unlimited liability, Net 60/90, IP assignment, exclusivity) for Ian's review. |
| 6 | **Training Operations Agent** | Manages workshop and course operations: participant registrations, joining instructions, materials distribution, attendance tracking, feedback forms, **A4 completion certificate drafts**, and post-course follow-ups. |
| 7 | **Content & Marketing Agent** | Drafts LinkedIn posts, article outlines, newsletters, and speaker-bio variants from source material and maintains the content calendar (**draft-only `L0`**, never auto-posts). |
| 8 | **Research & Intelligence Agent** | Produces pre-meeting client/attendee briefs, regulatory & market watch (AI governance, **MAS, PDPC, IMDA**), and competitor tracking, with verified `https://` source URLs on every claim. |
| 9 | **Governance & Audit Agent** | Independent oversight (separate LLM provider/model and credentials): reviews the immutable audit log, verifies hash-chain integrity, detects prompt-injection attempts and cross-client leaks, enforces budgets, and can pause any offending agent. |
| 10 | **Knowledge & Admin Agent** | Files documents to Google Drive with consistent naming (`YYYY-MM-DD_<Client>_<DocType>_<Title>`), maintains a client-isolated `pgvector` knowledge base of past proposals/materials/FAQs, and handles routine admin. |

## Architecture

```mermaid
flowchart LR
    Ian["Office Manager (Dashboard / Telegram)"] <--> Approval["Approval Gateway"]
    Ian <--> Dash["Dashboard & Admin Console (/admin)"]
    Bus["Redis Streams Bus"] <--> Agents["11 Isolated Agent Containers"]
    Agents --> MCP["MCP Gateway (Scoped Connectors)"]
    MCP --> Ext["Email / Calendar / Drive / EspoCRM / Xero"]
    Gov["9. Governance Agent (Separate Model & Key)"] -.-> DB[("Postgres 16 + pgvector\nImmutable Audit Log")]
    Agents --> DB
```

## Security Architecture & Hardening

TS-Office is built with defence-in-depth across identity, network, data, and runtime layers (verified by automated red-team tests in `tests/red_team/` and CI security scans):

1. **Zero-Credential Agents & Per-Service Secret Scoping**:
   - No shared `.env` across containers: each service receives only its required environment variables in [docker-compose.yml](docker-compose.yml), enforced in CI by [scripts/check_secret_scope.py](scripts/check_secret_scope.py).
   - Operational agents hold zero external connector credentials (email, Google, CRM, Xero) and cannot access `GOVERNANCE_API_KEY` or token-signing secrets.
   - Fail-closed secret loading in [libs/ts_agent_core/secrets.py](libs/ts_agent_core/secrets.py) refuses missing, short (`< 32` chars), or placeholder secrets (`change_me*`, `dev-*`); strong secrets are generated via [scripts/gen_secrets.sh](scripts/gen_secrets.sh).
2. **Authenticated Gateways & Single-Use Action-Bound Approval Tokens**:
   - `mcp-gateway` authenticates every caller via per-agent Bearer credentials (`MCP_GATEWAY_TOKEN_SECRET`), derives `agent_id` server-side to block impersonation, and enforces per-agent tool allow-lists ([config/mcp_scopes.yaml](config/mcp_scopes.yaml)).
   - External side effects (`email.send`, `calendar.create_event`, `crm.upsert_record`, `drive.upload_file`, `accounting.create_draft_invoice`, `accounting.log_expense`) require a `v1` HMAC-SHA256 approval token ([services/mcp_gateway/tokens.py](services/mcp_gateway/tokens.py)) bound to `agent_id`, `tool_name`, `SHA-256(final_payload)` (including Ian's edits), a 1-hour TTL, and atomic single-use JTI consumption via `RedisConsumedTokenStore` alongside a Redis-backed hourly send rate cap.
   - Approved actions are executed at most once by `approval-gateway`'s `action_executor` ([services/approval_gateway/executor.py](services/approval_gateway/executor.py)) using atomic Postgres claims (`approved -> executing -> executed | execution_failed | outcome_unknown`, flagging uncertain outcomes for manual review instead of retrying), `EMAIL_ALLOWLIST` recipient restriction, and per-recipient fan-out for multi-recipient training emails.
   - `approval-gateway` separates `APPROVAL_CREATE_TOKEN` (agents) from `APPROVAL_REVIEWER_TOKEN` (dashboard), derives `reviewer` server-side, runs an automatic approval expiry loop, and verifies Telegram webhooks via `X-Telegram-Bot-Api-Secret-Token` and `TELEGRAM_ALLOWED_CHAT_ID`.
3. **Hardened Untrusted-Input Quarantine & SSRF Defence**:
   - Inbound emails and web pages pass through [libs/ts_agent_core/quarantine.py](libs/ts_agent_core/quarantine.py): real `HTMLParser` stripping scripts/comments/hidden CSS, `NFKC` Unicode normalisation, invisible/bidi/tag character removal, neutralised delimiters with random per-call `<untrusted_data_{nonce}>` boundaries, Luhn-validated PAN redaction, and Singapore NRIC Mod-11 checksum validation.
   - `enquiry` has zero outbound send tools; `web.fetch_url` is wired to `safe_fetch_url` ([services/mcp_gateway/web_fetch.py](services/mcp_gateway/web_fetch.py)), enforcing `https://` only, DNS resolution checks blocking private/loopback/link-local/metadata IPs (including across redirects), and size/time limits.
4. **Network Isolation, Allow-Listed Egress & Container Hardening**:
   - `ts_internal` is an `internal: true` Docker bridge; agent containers have no direct internet interface and route LLM calls through `egress-proxy` ([config/egress_allowlist.txt](config/egress_allowlist.txt)).
   - Postgres, Redis (`requirepass` + ACL template in [config/redis.acl](config/redis.acl)), `mcp-gateway`, `approval-gateway`, and Prometheus publish no host ports; `dashboard`, `grafana`, and `espocrm` bind to `127.0.0.1` only.
   - Containers run as non-root `tsuser` with `read_only: true`, `/tmp` tmpfs, `cap_drop: [ALL]`, `no-new-privileges:true`, `pids_limit`, CPU/memory caps, pinned image tags, and read-only `:ro` config/charter mounts.
5. **Signed Bus, Immutable Audit Log & Independent Governance**:
   - `MessageBus` ([libs/ts_agent_core/bus.py](libs/ts_agent_core/bus.py)) signs every `TaskMessage` with HMAC-SHA256 (`BUS_SIGNING_SECRET`), reclaims stale pending entries via `XAUTOCLAIM` on agent restart, dispatches `downstream_tasks` ([agents/runner.py](agents/runner.py)), persists `tasks` and `agent_heartbeats`, and routes forged or failing messages to `ts:stream:dlq`.
   - `OrchestratorAgent` runs timed jobs ([agents/orchestrator/scheduler.py](agents/orchestrator/scheduler.py)) with once-per-window Postgres tracking (`scheduler_jobs`), and `EnquiryAgent` polls `INBOX` ([agents/enquiry/poller.py](agents/enquiry/poller.py)) with `processed_emails` UID deduplication.
   - `AuditLogger` ([libs/ts_agent_core/audit.py](libs/ts_agent_core/audit.py)) uses transaction-scoped Postgres advisory locks, hashes sensitive payloads (`body_sha256`, `arguments_sha256`) for PDPA compliance, and is protected by `BEFORE UPDATE / DELETE / TRUNCATE` triggers and least-privilege `audit_writer` / `audit_reader` DB roles ([002_audit_roles_and_truncate.sql](db/migrations/002_audit_roles_and_truncate.sql)).
   - The independent Governance Agent (separate model/credentials) verifies hash-chain continuity via `verify_chain()` and can pause any agent.
6. **Dashboard, Transport, Backup & Supply-Chain Controls**:
   - Dashboard enforces scrypt session login (5-failure lockout) or reviewer Bearer auth, CSRF + `Origin`/`Host` checks, `ADMIN_ENABLED=false` default, allow-listed LLM/email hosts, `nh3` XSS sanitisation, security headers (`CSP`, `X-Frame-Options: DENY`, `nosniff`), body-size/rate limits, and secret redaction in `structlog`. The Control Centre provides a live Approval Queue (payload JSON editing, single-slot SGT radio picker, approve/reject), Task Board, and Postgres Audit Log Viewer.
   - IONOS IMAP/SMTP ([services/mcp_gateway/email_imap_smtp.py](services/mcp_gateway/email_imap_smtp.py)) enforces TLS 1.2+ with `CERT_REQUIRED`, `check_hostname=True`, and fail-closed `STARTTLS`.
   - Backups ([scripts/backup.sh](scripts/backup.sh), [scripts/restore.sh](scripts/restore.sh)) use AES-256 GPG encryption, `chmod 600`, and SHA-256 verification.
   - Dockerfiles install deterministically from `uv.lock`; CI runs Ruff, strict Mypy, Bandit, `pip-audit`, Gitleaks, Trivy, and CodeQL with SHA-pinned GitHub Actions.

## 15-Minute Quick Start

1. **Generate strong secrets & configure `.env`**:
   ```bash
   ./scripts/gen_secrets.sh
   # Generate a dashboard admin password hash:
   python3 -c "from ts_agent_core.secrets import hash_password; print(hash_password('YourStrongPassword'))"
   # Populate DASHBOARD_ADMIN_PASSWORD_HASH, ANTHROPIC_API_KEY, GOVERNANCE_API_KEY, and IONOS email credentials in .env
   ```
2. **Start the stack**:
   ```bash
   make up
   ```
3. **Seed baseline data**:
   ```bash
   make seed
   ```
4. **Open the Control Centre & Admin Console** (bound to `127.0.0.1` only; place behind a TLS reverse proxy for remote access):
   - Control Centre: `http://127.0.0.1:8000/`
   - Administrative Console (set `ADMIN_ENABLED=true` when needed): `http://127.0.0.1:8000/admin`
   - Grafana: `http://127.0.0.1:3000` (EspoCRM on `http://127.0.0.1:8081` when `--profile crm` is enabled)

## Connector Backends & Persistence

All external connectors live exclusively inside `mcp-gateway` and default to `mock` until enabled in `.env`:

- **Email (IONOS IMAP/SMTP)**: `EMAIL_BACKEND=imap_smtp` ([services/mcp_gateway/email_imap_smtp.py](services/mcp_gateway/email_imap_smtp.py)) + `EMAIL_ALLOWLIST` to restrict outbound recipients during testing.
- **CRM (EspoCRM)**: `CRM_BACKEND=espocrm` ([services/mcp_gateway/espocrm.py](services/mcp_gateway/espocrm.py)) with `docker compose --profile crm`.
- **Google Calendar & Drive**: `GOOGLE_BACKEND=google` ([services/mcp_gateway/google_connectors.py](services/mcp_gateway/google_connectors.py)) using OAuth2 refresh tokens (`GOOGLE_CALENDAR_ID`, `GOOGLE_DRIVE_FOLDER_ID`).
- **Accounting (Xero Draft-Only)**: `ACCOUNTING_BACKEND=xero` ([services/mcp_gateway/accounting_xero.py](services/mcp_gateway/accounting_xero.py)) hard-coding `Status="DRAFT"` (no payments, no IRAS filings, no auto-posting).
- **Persistence**: `pgvector` `kb_documents` with client isolation (`EMBEDDING_PROVIDER`), `content_calendar`, `training_registrations`, `agent_usage`, `agent_heartbeats`, and `approval_executions` ([db/migrations/](db/migrations/)).

## Autonomy Rollout Recommendation
- Start with `L0` (draft only) and `L1` (act after approval) in [config/autonomy.yaml](config/autonomy.yaml).
- Run the first two weeks in draft-only mode; promote individual actions to `L2` only once the approval queue shows minimal edits.

## Makefile Targets
- `make up`: Build and start all containers
- `make down`: Stop containers
- `make logs`: Tail container logs
- `make test`: Run pytest suite (unit, integration, red-team, week-in-the-life scenario)
- `make lint` / `make typecheck`: Run Ruff and strict Mypy
- `make security`: Run Ruff, Mypy, Pytest, Bandit, pip-audit, and Compose secret-scope check
- `make seed`: Seed initial baseline data
- `make backup`: Back up PostgreSQL to `./backups/`
- `make pause-all`: Emergency global kill-switch

## Documentation
- Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Decisions Log: [docs/DECISIONS.md](docs/DECISIONS.md)
- Threat Model: [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
- Operations Runbook & SGD Cost Report: [docs/RUNBOOK.md](docs/RUNBOOK.md)
- Completion Plan: [COMPLETION_PLAN.md](COMPLETION_PLAN.md)
- Agent Charters: `docs/agents/00_orchestrator.md` through `10_knowledge.md`
