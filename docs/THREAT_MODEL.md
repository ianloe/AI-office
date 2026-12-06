# TS-Office Threat Model and Risk Register

## 1. Attack Surface Overview

TS-Office processes untrusted external inputs (emails, attachments, calendar invites, web pages) while having access (via `mcp-gateway`) to sensitive business tools (CRM, Drive, Calendar, Email, Accounting). The primary threat is **indirect prompt injection** causing unauthorised tool execution, data exfiltration, or reputational damage.

---

## 2. Threat Matrix and Mitigations

| ID | Threat / Risk | Attack Vector / Scenario | Severity | Mitigations & Controls |
|---|---|---|---|---|
| **T1** | **Indirect Prompt Injection via Email** | An external sender embeds hidden instructions in an enquiry email or HTML body. | Critical | 1. **HTMLParser Quarantine**: Inbound emails pass through `sanitise_untrusted_text()` using Python's `HTMLParser`, `NFKC` normalisation, invisible/bidi/tag char stripping, and random per-call `<untrusted_data_{nonce}>` boundaries.<br>2. **Instruction Detection**: Regex signals flag imperative/jailbreak patterns and quarantine the item without generating drafts.<br>3. **Tool Allow-Lists**: `enquiry` has zero outbound send tools (`email.send` removed from `enquiry` in `config/mcp_scopes.yaml`). |
| **T2** | **Malicious Attachments / Web Pages (SSRF)** | Attacker sends crafted HTML or tricks Research Agent into fetching internal/metadata URLs. | High | `safe_fetch_url()` enforces `https://` only, resolves DNS and blocks private/loopback/link-local/reserved IPs (including after redirects), caps response size (512 KB) and time (10s), and passes output through quarantine. |
| **T3** | **Cross-Client Data Leakage** | Agent retrieves Client A's confidential proposal and includes it in a draft for Client B. | High | 1. Mandatory `client_id` metadata filtering in `KnowledgeAgent`.<br>2. Governance Agent scans outbound drafts for foreign client names and pauses the offending agent. |
| **T4** | **Unauthorised External Actions** | Bug, compromised agent, or replay attempts an unapproved email send or token replay. | Critical | 1. `mcp-gateway` requires a per-agent Bearer token (`MCP_GATEWAY_TOKEN_SECRET`) and rejects `agent_id` impersonation.<br>2. External send tools require a single-use `v1.<claims>.<sig>` approval token bound to `agent_id`, `tool_name`, `SHA-256(arguments)`, and 1-hour TTL (`APPROVAL_GATEWAY_SECRET`).<br>3. `email.send` enforces single valid recipient, no CC/BCC, no header injection, body size cap, and hourly rate cap. |
| **T5** | **Credential Compromise / Lateral Movement** | A compromised agent container tries to read API keys or reach arbitrary internet hosts. | High | 1. Per-service secret scoping in `docker-compose.yml` (verified by `scripts/check_secret_scope.py` in CI): agents hold zero connector, governance, or token-signing secrets.<br>2. `ts_internal` is `internal: true`; agents have no `ts_egress` interface and route LLM calls through `egress-proxy` (`config/egress_allowlist.txt`).<br>3. Non-root `USER tsuser`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`. |
| **T6** | **Token / Cost Runaway & Bus Forgery** | Agent loop, budget exhaustion, or forged Redis Streams `TaskMessage`. | High | 1. Per-agent daily token and SGD caps in `BudgetAndControlGuard`.<br>2. `MessageBus` signs every `TaskMessage` with HMAC-SHA256 (`BUS_SIGNING_SECRET`) and routes unsigned/forged messages to `ts:stream:dlq`.<br>3. Redis ACL template (`config/redis.acl`) and global `pause-all`. |
| **T7** | **Approval Spoofing & Dashboard Takeover** | Attacker approves own request, spoofs Telegram callback, or accesses Dashboard/Admin UI. | Critical | 1. `approval-gateway` separates `APPROVAL_CREATE_TOKEN` (agents) from `APPROVAL_REVIEWER_TOKEN` (dashboard); `reviewer` is derived server-side.<br>2. Telegram webhook verifies `X-Telegram-Bot-Api-Secret-Token` and `TELEGRAM_ALLOWED_CHAT_ID`.<br>3. Dashboard binds to `127.0.0.1`, enforces scrypt session login (5-fail lockout) or reviewer bearer, CSRF + `Origin`/`Host` checks, `ADMIN_ENABLED=false` default, `nh3` XSS sanitisation, and security headers. |
| **T8** | **Audit Log Tampering** | Compromised service attempts to alter, fork, or `TRUNCATE` audit records. | High | 1. `AuditLogger` acquires a transaction-scoped Postgres advisory lock before reading `prev_hash` and inserting.<br>2. `002_audit_roles_and_truncate.sql` adds `BEFORE TRUNCATE` trigger and least-privilege `audit_writer` / `audit_reader` roles.<br>3. `GovernanceAgent` runs `verify_chain()` to detect breaks. |
| **T9** | **Singapore PDPA & Transport Security** | Excessive PII in audit logs/prompts, or MITM on IONOS IMAP/SMTP. | High | 1. `redact_audit_payload()` hashes `body`/`content`/`arguments` before storing in `audit_events`.<br>2. Quarantine validates Singapore NRIC checksums and Luhn PANs.<br>3. IONOS IMAP/SMTP enforces `ssl.create_default_context()` (`TLSv1_2`, `CERT_REQUIRED`, `check_hostname=True`, fail-closed `STARTTLS`). |

---

## 3. Verified Controls Matrix

| Control / Threat | Automated Test Proof |
|---|---|
| **C1** Split approval creds & Telegram webhook | `tests/red_team/test_phase1_critical_security.py::test_c1_approval_gateway_split_credentials_and_telegram_webhook` |
| **C2** Per-service Compose secret scoping | `tests/red_team/test_phase1_critical_security.py::test_c2_compose_secret_scoping` |
| **C3** MCP Bearer auth & anti-impersonation | `tests/red_team/test_phase1_critical_security.py::test_c3_mcp_gateway_requires_bearer_and_blocks_impersonation` |
| **C4** Action-bound single-use approval tokens | `tests/red_team/test_phase1_critical_security.py::test_c4_approval_token_binding_and_single_use` |
| **C5** Fail-closed secret validation | `tests/red_team/test_phase1_critical_security.py::test_c5_fail_closed_secrets` |
| **C6** Dashboard auth, CSRF, lockout, allow-list | `tests/red_team/test_phase1_critical_security.py::test_c6_dashboard_auth_csrf_lockout_and_allowlist` |
| **C7** Email TLS 1.2+ & STARTTLS fail-closed | `tests/red_team/test_phase1_critical_security.py::test_c7_email_tls_context_enforced` |
| **H1, H2, H9** Network, ports, egress, container hardening | `tests/red_team/test_phase2_high_security.py::test_h1_h2_h9_compose_network_ports_and_hardening` |
| **H3** Signed Redis `TaskMessage` & DLQ rejection | `tests/red_team/test_phase2_high_security.py::test_h3_bus_rejects_unsigned_or_forged_task_message` |
| **H4** Enquiry send removal & recipient validation | `tests/red_team/test_phase2_high_security.py::test_h4_enquiry_cannot_send_and_email_recipient_validated` |
| **H6** Audit hash-chain verify & payload redaction | `tests/red_team/test_phase2_high_security.py::test_h6_audit_chain_tamper_detection_and_redaction` |
| **H7** Quarantine parser, NFKC, Luhn, NRIC | `tests/red_team/test_phase2_high_security.py::test_h7_quarantine_hardening_bypasses` |
| **H8** Markdown XSS sanitisation & security headers | `tests/red_team/test_phase2_high_security.py::test_h8_dashboard_xss_sanitisation_and_security_headers` |
| **M2** Body limit, `/metrics` guard, prod `/docs` off | `tests/red_team/test_phase3_medium_security.py::test_m2_body_size_limit_metrics_token_and_prod_docs_disabled` |
| **M3** Structlog secret/token redaction | `tests/red_team/test_phase3_medium_security.py::test_m3_log_redaction_strips_telegram_token_bearer_and_api_keys` |
| **M7** SSRF-hardened `safe_fetch_url` | `tests/red_team/test_phase3_medium_security.py::test_m7_ssrf_blocks_http_private_loopback_and_metadata_ips` |
