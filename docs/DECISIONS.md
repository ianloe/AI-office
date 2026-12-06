# Architecture and Design Decisions Log

All default decisions chosen for TS-Office are recorded here. Items marked **Pending Confirmation** correspond to the clarifying questions raised in Phase 0.

## ADR-001: Locale, Currency, Tax, and Document Standards
- **Status**: Accepted
- **Decision**:
  - Timezone: `Asia/Singapore` (SGT, UTC+8) across all containers (`TZ=Asia/Singapore`) and database timestamps (`TIMESTAMPTZ` stored in UTC, formatted in SGT).
  - Currency: `SGD` by default; `USD` supported when a client record is marked overseas.
  - Tax: Singapore GST at `9%` (`0.09`), configurable in `config/settings.yaml` for future rate changes.
  - Language: British English in all system prompts, templates, documentation, and generated outputs. Em dashes are strictly prohibited.
  - Page Size: A4 (`210mm x 297mm`) for all generated PDFs, proposals, quotes, invoices, and certificates.

## ADR-002: Core Technology Stack
- **Status**: Accepted
- **Decision**: Python 3.12, FastAPI, Pydantic v2, PostgreSQL 16 with `pgvector`, and Redis 7.
- **Rationale**: FastAPI and Pydantic v2 provide strict schema validation for tool calls and inter-agent messages. Postgres 16 with `pgvector` consolidates transactional state, the immutable audit log, and semantic knowledge-base search into a single database engine.

## ADR-003: LLM Provider Abstraction and Independent Governance Model
- **Status**: Accepted
- **Decision**: All LLM calls go through `ts_agent_core.llm.LLMClient`, configured via environment variables (`LLM_PROVIDER`, `LLM_MODEL`) rather than hard-coded model strings.
  - Operational agents (0-8, 10) default to Anthropic Claude.
  - The Governance and Audit Agent (9) uses a separate configuration (`GOVERNANCE_LLM_PROVIDER`, `GOVERNANCE_LLM_MODEL`, and separate API key) from a different model family (e.g. OpenAI or Google Gemini).
- **Rationale**: Prevents single-vendor lock-in, allows per-agent cost optimisation (smaller/faster models for triage, stronger models for proposals), and ensures the Governance Agent does not "mark its own homework" using the same model weights and credentials.

## ADR-004: Self-Hosted CRM Selection (EspoCRM vs Twenty)
- **Status**: Proposed (Pending Confirmation)
- **Decision**: Recommend **EspoCRM** (with MariaDB) as the default self-hosted CRM, accessed exclusively by the CRM Agent through `mcp-gateway`.
- **Rationale**:
  - **EspoCRM**: Mature, stable REST API (`/api/v1/`), low memory footprint (~300-500 MB RAM), native B2B entities (Accounts, Contacts, Opportunities, Tasks, Meetings, Emails), and reliable Docker deployment.
  - **Twenty CRM**: Modern UI and Postgres-native, but requires multiple heavy containers (server, worker, db, redis) consuming ~1.5-2 GB RAM and still experiences rapid API/schema evolution.
  - The `mcp-gateway` CRM connector will use a clean internal interface so switching to Twenty later requires changing only one adapter.

## ADR-005: Accounting Integration (Xero API vs Invoice Ninja)
- **Status**: Proposed (Pending Confirmation)
- **Decision**: Recommend **Xero API** (OAuth2 via `mcp-gateway`) as the primary production accounting target, with **Invoice Ninja** (or a local Xero-compatible mock) for offline development and automated tests.
- **Rationale**: Xero is the standard accounting platform for Singapore advisory practices (native SGD, 9% GST tax codes, IRAS GST F5 readiness, and accountant familiarity). Invoice Ninja is a strong self-hosted alternative if Xero OAuth app credentials are not yet ready. In both cases, the Finance Agent only creates draft quotes/invoices and logs expenses; it never executes payments or submits filings to IRAS.

## ADR-006: Approval Notification Channel (Telegram vs Slack)
- **Status**: Proposed (Pending Confirmation)
- **Decision**: Recommend **Telegram Bot API** as the primary chat approval channel alongside the Web Dashboard, with an adapter interface that supports **Slack** if preferred.
- **Rationale**: For a solo principal (Ian Loe), Telegram offers zero workspace overhead, fast mobile push notifications, inline Approve / Reject / Edit buttons, and strict allow-listing to a single verified `TELEGRAM_ALLOWED_CHAT_ID`.

## ADR-007: Inter-Agent Message Bus
- **Status**: Accepted
- **Decision**: Use **Redis Streams** for durable asynchronous task routing (`ts:stream:<agent_name>`), consumer groups, dead-letter handling (`ts:stream:dlq`), and `trace_id` correlation. Use Redis keys (`ts:control:pause_all`, `ts:control:pause:<agent_id>`) for instant kill-switch and pause enforcement.
- **Rationale**: Simpler to operate and lighter than RabbitMQ or Kafka, while providing durability, consumer acknowledgements, and replayability needed for reliable multi-agent workflows.

## ADR-008: Autonomy Levels and Safe Rollout
- **Status**: Accepted
- **Decision**: Implement four explicit autonomy levels per `(agent_id, action_type)` pair in `config/autonomy.yaml`:
  - `L0`: Draft only (stored in approval queue; no external side effects).
  - `L1`: Act after explicit human approval (via Telegram/Slack or Dashboard).
  - `L2`: Act then notify Ian (audit log + notification).
  - `L3`: Fully autonomous (only for low-risk internal read/index actions).
  - All external communications (emails, calendar invites to external parties, quotes/invoices, public posts) start at `L0` or `L1`.

## ADR-009: Data Retention and Singapore PDPA Alignment
- **Status**: Accepted
- **Decision**:
  - Configurable retention windows in `config/retention.yaml` (default: raw inbound email bodies 90 days after closure, audit logs 365 days, financial records 5 years per Singapore statutory requirements, vector KB embeddings purged on client offboarding).
  - No cross-client data leakage: all RAG/KB queries filter by `client_id` or `visibility=public_template` metadata.
  - PII minimisation in LLM prompts where full NRIC/passport/bank details are unnecessary (redacted at `mcp-gateway` before reaching agents).

## ADR-010: IONOS IMAP and SMTP Email Connector
- **Status**: Accepted
- **Decision**: Use standard `imaplib.IMAP4_SSL` (`imap.ionos.com:993`) and `smtplib.SMTP` STARTTLS (`smtp.ionos.com:587`) inside `mcp-gateway` (`services/mcp_gateway/email_imap_smtp.py`) when `EMAIL_BACKEND=imap_smtp`, with `ConnectorState` mock fallback for offline tests.
- **Rationale**: Tactics Solutions' domain email is hosted on `ionos.com`. Keeping IMAP/SMTP credentials strictly inside `mcp-gateway` preserves zero-credential isolation for all 11 agent containers and gates every `email.send` call behind `approval_token` verification.
