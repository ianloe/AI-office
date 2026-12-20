# TS-Office Completion Plan (Phase 0)

Baseline reviewed at commit `5d3d313`. Plan only — no code has been modified.

---

## 1. Verification of the 13 Prompt Gaps

Every gap listed in `antigravity-ai-office-completion-prompt.md` was verified against the codebase. All 13 are **confirmed** (with minor clarifications noted where applicable).

| # | Gap Summary | Verdict | Code Evidence |
|---|---|---|---|
| 1 | No code executes an approved action; approval token is only returned in the decide response | **Confirmed** | [services/approval_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L178-L197) issues `approval_token` onto the returned dict and writes an audit event, nothing else. No caller in `agents/`, `services/`, or `libs/` calls `mcp-gateway` with an approval token. |
| 2 | Token binds `tool_name = action_type` (e.g. `send_reply`) and `agent_id = requesting agent`, which fails verification against MCP tool name (`email.send`) and requester scope (`enquiry` has no send scope) | **Confirmed** | [services/approval_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L179-L184) sets `agent_id=record["agent_id"]`, `tool_name=record["action_type"]`. [services/mcp_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/app.py#L141-L175) checks `cfg.is_tool_allowed(auth_agent_id, req.tool_name)` and `verify_approval_token(..., agent_id=auth_agent_id, tool_name=req.tool_name)`. [config/mcp_scopes.yaml](file:///Volumes/Work/web-app-dev/TS-office/config/mcp_scopes.yaml#L36-L38) gives `enquiry` only `email.list_unread` and `email.read_message`. |
| 3 | `agents/runner.py` discards agent results, so `downstream_tasks` from `enquiry` never reach `crm` or `scheduler` | **Confirmed** | [agents/runner.py](file:///Volumes/Work/web-app-dev/TS-office/agents/runner.py#L34-L36) calls `await agent.run_task(task)` without capturing or routing the returned dict. [agents/enquiry/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/enquiry/agent.py#L105-L138) returns `downstream_tasks`, which are never published to Redis Streams. |
| 4 | Nothing polls the mailbox or runs the schedules in `config/settings.yaml` | **Confirmed** | [config/settings.yaml](file:///Volumes/Work/web-app-dev/TS-office/config/settings.yaml#L22-L26) defines `daily_briefing_sgt`, `weekly_summary_day`, `weekly_summary_sgt`, `stale_deal_days`, but no scheduler/poller loop exists anywhere in `agents/` or `services/`. |
| 5 | Dashboard approval queue, task board, and audit viewer are placeholders; Telegram webhook cannot reach `approval-gateway` | **Confirmed** | [services/dashboard/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/dashboard/app.py#L358-L376) renders static `<p>` text; no `/api/approvals`, `/api/tasks`, or `/api/audit` routes exist. [docker-compose.yml](file:///Volumes/Work/web-app-dev/TS-office/docker-compose.yml#L111-L140) defines no `ports:` for `approval-gateway`. |
| 6 | Production `approval-gateway` never starts its expiry loop | **Confirmed** | [services/approval_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L92) defaults `start_expiry_loop: bool = False`, and line [337](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L337) calls `app = create_app()` without enabling it. |
| 7 | Calendar, CRM, Drive, and accounting are in-memory; EspoCRM is deployed but unused | **Confirmed** | [services/mcp_gateway/connectors.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/connectors.py#L10-L193) stores all state in `ConnectorState` dataclasses. [services/mcp_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/app.py#L55-L63) only overrides email handlers when `EMAIL_BACKEND=imap_smtp`. `CRM_BASE_URL` / `CRM_API_KEY` in `docker-compose.yml:89-90` are never read. |
| 8 | `web.fetch_url` is a stub even though `safe_fetch_url` exists | **Confirmed** | [services/mcp_gateway/connectors.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/connectors.py#L174-L175) returns `{"note": "stub_web_connector"}`. `safe_fetch_url` in [services/mcp_gateway/web_fetch.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/web_fetch.py#L48-L81) has zero callers. |
| 9 | Email defaults to mock; IMAP/SMTP connector exists but needs live mailbox testing | **Confirmed** | [docker-compose.yml](file:///Volumes/Work/web-app-dev/TS-office/docker-compose.yml#L76) and [services/mcp_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/app.py#L58) default `EMAIL_BACKEND` to `mock`. Note: `.env.example:56` already sets `EMAIL_BACKEND=imap_smtp` with placeholder password. |
| 10 | `mcp-gateway` uses in-memory consumed-token store and in-memory send rate cap | **Confirmed** | [services/mcp_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/app.py#L81-L82) uses `InMemoryConsumedTokenStore()` and `send_timestamps: dict[str, list[float]] = {}`. `RedisConsumedTokenStore` in [services/mcp_gateway/tokens.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/tokens.py#L58-L67) is unused. |
| 11 | Knowledge base and content calendar are Python lists; `pgvector` table is unused | **Confirmed** | [agents/knowledge/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/knowledge/agent.py#L43) uses `self.kb_store: list[dict] = []`. [agents/content/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/content/agent.py#L23) uses `self.calendar: list[dict] = []`. `kb_documents` in [db/migrations/001_initial.sql](file:///Volumes/Work/web-app-dev/TS-office/db/migrations/001_initial.sql#L99-L110) has zero references in Python code. |
| 12 | Scheduler drafts several `proposed_slots`, but `calendar.create_event` expects one `start` and `end` | **Confirmed** | [agents/scheduler/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/scheduler/agent.py#L97-L102) submits `proposed_slots: slots` (list of 3 dicts). [services/mcp_gateway/connectors.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/connectors.py#L61-L72) reads top-level `start` and `end`. |
| 13 | Joining instructions have many `recipients`, but `email.send` accepts one | **Confirmed** | [agents/training_ops/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/training_ops/agent.py#L34-L43) submits `recipients: [p.get("email", "") ...]`. [services/mcp_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/app.py#L38-L46) rejects multiple recipients (`,`, `;`) and `cc`/`bcc`. |

---

## 2. Additional Gaps Discovered

Beyond the 13 gaps above, the code audit uncovered these issues:

1. **Dashboard audit logger is always in-memory**: [services/dashboard/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/dashboard/app.py#L79) runs `audit = audit_logger or InMemoryAuditLogger()` unconditionally, ignoring `DATABASE_URL`. Dashboard login failures and pause/resume events are never persisted to `audit_events`.
2. **Postgres tables `tasks`, `agent_usage`, `agent_heartbeats`, and `kb_documents` are completely unused**: Zero `INSERT`/`UPDATE`/`SELECT` references exist in `agents/`, `services/`, `libs/`, or `scripts/`.
3. **Admin Console writes fail in Docker**: [docker-compose.yml](file:///Volumes/Work/web-app-dev/TS-office/docker-compose.yml#L156-L157) mounts `./config:/app/config:ro` and `./docs/agents:/app/docs/agents:ro`, so `POST /api/admin/llm-config`, `POST /api/admin/email-config`, and `PUT /api/admin/skills/{name}` in [services/dashboard/admin.py](file:///Volumes/Work/web-app-dev/TS-office/services/dashboard/admin.py#L204-L250) will fail with a read-only filesystem error in containers (and running agents only read config at startup).
4. **No DLQ / crash recovery in `agents/runner.py`**: [agents/runner.py](file:///Volumes/Work/web-app-dev/TS-office/agents/runner.py#L31-L41) does not recover pending entries (`XAUTOCLAIM`) after a crash and leaves failed tasks unacked in the Redis stream PEL forever with no dead-letter routing or `tasks` status update.
5. **`approval_gateway` `edited_payload` falsy check**: [services/approval_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L167) uses `edited_payload or record["draft_payload"]` instead of `if edited_payload is not None else ...`.
6. **Doc drift on `enquiry` scope**: [docs/agents/01_enquiry.md](file:///Volumes/Work/web-app-dev/TS-office/docs/agents/01_enquiry.md) lists `email.send` under its tools, contradicting [config/mcp_scopes.yaml](file:///Volumes/Work/web-app-dev/TS-office/config/mcp_scopes.yaml#L36-L38), [README.md](file:///Volumes/Work/web-app-dev/TS-office/README.md#L54), and the project rule that `enquiry` gets zero send tools.
7. **No embedding client in `libs/ts_agent_core/llm.py`**: [libs/ts_agent_core/llm.py](file:///Volumes/Work/web-app-dev/TS-office/libs/ts_agent_core/llm.py) only implements chat completions (`complete()`), with no `embed()` interface to populate `kb_documents.embedding vector(1536)`.
8. **`seed.py` only writes a single audit log row**: [scripts/seed.py](file:///Volumes/Work/web-app-dev/TS-office/scripts/seed.py#L11-L25) does not seed sample tasks, approvals, KB entries, or CRM records.
9. **Research agent `all_claims_sourced` edge case**: [agents/research/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/research/agent.py#L22-L34) allows `http://` claims even though README promises `https://` source URLs.
10. **Missing `mcp_gateway` `In-Reply-To` / IMAP message deduplication**: When polling `INBOX`, nothing records processed IMAP UIDs (e.g. in Postgres or Redis), so an unread message could be re-triaged on repeated polls before it is marked read.
11. **Egress / proxy consistency**: `mcp-gateway` and `approval-gateway` attach directly to `ts_egress` ([docker-compose.yml](file:///Volumes/Work/web-app-dev/TS-office/docker-compose.yml#L107-L109)), bypassing `egress-proxy` and `config/egress_allowlist.txt`.
12. **Draft-to-HTML/PDF gap**: Proposals and Training Ops produce HTML strings with `@page { size: A4; }`, not actual PDF files; Google Drive upload will need to decide whether to upload HTML or render PDF (e.g., WeasyPrint).
13. **Agent `main.py` entrypoints do not pass `mcp_gateway` or `approval_gateway` HTTP hardening/retries**: `BaseAgent.call_tool` and `request_approval` ([libs/ts_agent_core/base_agent.py](file:///Volumes/Work/web-app-dev/TS-office/libs/ts_agent_core/base_agent.py#L150-L199)) create a new `httpx.AsyncClient` per call and have no idempotency key header.

---

## 3. Capability Audit (`README.md` & `docs/agents/*.md`)

Legend: **Working** = implemented end-to-end with real persistence/boundary; **Partial** = logic/unit exists, but mocked, in-memory, disconnected, or missing execution loop; **Missing** = not implemented.

| # | Agent / Area | Capability | Status | Evidence (`file:line`) |
|---|---|---|---|---|
| 0 | **Orchestrator** | Route tasks across agents via Redis Streams | **Partial** | [agents/orchestrator/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/orchestrator/agent.py#L28-L53) works when called directly, but [agents/runner.py](file:///Volumes/Work/web-app-dev/TS-office/agents/runner.py#L35) never dispatches `downstream_tasks` to Orchestrator. |
| 0 | Orchestrator | Own the task board (`tasks` table) | **Missing** | `tasks` table in [db/migrations/001_initial.sql](file:///Volumes/Work/web-app-dev/TS-office/db/migrations/001_initial.sql#L38-L52) is never written or read. |
| 0 | Orchestrator | Resolve priority conflicts & escalate overdue approvals (>12h) | **Missing** | Mentioned in [docs/agents/00_orchestrator.md](file:///Volumes/Work/web-app-dev/TS-office/docs/agents/00_orchestrator.md); no handler in `orchestrator/agent.py`. |
| 0 | Orchestrator | 07:30 SGT daily briefing & Friday 16:30 weekly summary | **Partial** | Handler exists ([agents/orchestrator/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/orchestrator/agent.py#L55-L62)), but no scheduler triggers it and no channel delivers it to Ian. |
| 1 | **Enquiry** | Monitor shared inbox (`enquiries@tacticssolutions.sg` via IMAP) | **Partial** | [services/mcp_gateway/email_imap_smtp.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/email_imap_smtp.py#L102-L144) exists, but defaults to `mock` and nothing polls it. |
| 1 | Enquiry | Quarantine untrusted input (HTML strip, NFKC, delimiters, PII redaction) | **Working** | [agents/enquiry/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/enquiry/agent.py#L47-L64) calls `sanitise_untrusted_text`. |
| 1 | Enquiry | Classify enquiry & extract structured facts | **Working** | [agents/enquiry/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/enquiry/agent.py#L66-L88) (with safe JSON fallback). |
| 1 | Enquiry | Draft reply in Ian's voice (British English, no em dashes) & submit approval | **Working** | [agents/enquiry/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/enquiry/agent.py#L90-L103). |
| 1 | Enquiry | Send approved reply once | **Missing** | No executor; token binding mismatch (Gaps #1, #2). |
| 1 | Enquiry | Trigger CRM & scheduler downstream workflows | **Partial** | Builds `downstream_tasks` ([agents/enquiry/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/enquiry/agent.py#L105-L138)), discarded by `runner.py`. |
| 2 | **Scheduler** | Check Google Calendar availability in `Asia/Singapore` | **Partial** | `find_free_slots_sgt` works ([agents/scheduler/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/scheduler/agent.py#L21-L66)); `calendar.list_events` is in-memory ([connectors.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/connectors.py#L54-L59)). |
| 2 | Scheduler | Protect focus blocks & 30-min travel buffers | **Partial** | 30-min buffer implemented ([scheduler/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/scheduler/agent.py#L26-L45)); explicit focus-block rules not modelled. |
| 2 | Scheduler | Propose 3 SGT slots & prepare agenda | **Working** | [agents/scheduler/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/scheduler/agent.py#L76-L103). |
| 2 | Scheduler | Queue & create external Google Calendar invite with Meet/Zoom link | **Partial** | Queues `proposed_slots` instead of one chosen `start`/`end` (Gap #12); Google Calendar API not wired. |
| 2 | Scheduler | Reschedule meetings | **Missing** | Charter mentions `reschedule_meeting`; handler returns `ignored` ([scheduler/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/scheduler/agent.py#L110)). |
| 3 | **CRM** | EspoCRM integration (single owner) | **Missing** | `connectors.py:74-140` is in-memory; EspoCRM container unused (Gap #7). |
| 3 | CRM | Deduplicate contacts/orgs & log interactions | **Partial** | Dedup logic exists in mock connector ([connectors.py](file:///Volumes/Work/web-app-dev/TS-office/services/mcp_gateway/connectors.py#L94-L130)); `crm.upsert_record` approval never executes. |
| 3 | CRM | Flag stale deals (14+ days untouched) | **Partial** | Handler exists ([agents/crm/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/crm/agent.py#L74-L87)), but never scheduled and reads in-memory CRM. |
| 4 | **Finance** | Draft quotes/invoices (SGD default, USD overseas, 9% GST, 0% export) | **Partial** | `calculate_gst_totals` works ([agents/finance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/finance/agent.py#L23-L41)); approval never executes into Xero/accounting. |
| 4 | Finance | Track payment status & overdue invoice chasers (gentle/firm/formal) | **Partial** | Handler exists ([agents/finance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/finance/agent.py#L93-L137)), reads in-memory invoices, never scheduled, chaser never sent. |
| 4 | Finance | Log expenses (draft/approval only) | **Partial** | Queues approval ([agents/finance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/finance/agent.py#L139-L150)), never executed. |
| 4 | Finance | Monthly cash + pipeline-weighted forecast | **Partial** | Handler exists ([agents/finance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/finance/agent.py#L152-L179)), reads in-memory invoices, never scheduled. |
| 4 | Finance | Draft-only safety (no payments, no IRAS filings) | **Working** | No payment/tax tools exist in [config/mcp_scopes.yaml](file:///Volumes/Work/web-app-dev/TS-office/config/mcp_scopes.yaml). |
| 5 | **Proposals** | Generate A4 proposals/SOWs using CRM context | **Partial** | Generates A4 HTML ([agents/proposals/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/proposals/agent.py#L34-L93)); CRM context is in-memory; no PDF render or Drive filing execution. |
| 5 | Proposals | Flag non-standard commercial/legal clauses | **Working** | Regex detector in [agents/proposals/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/proposals/agent.py#L18-L32). |
| 6 | **Training Ops** | Joining instructions | **Partial** | Queues approval with `recipients: [...]` ([agents/training_ops/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/training_ops/agent.py#L27-L49)); fails `email.send` single-recipient check (Gap #13) and never executes. |
| 6 | Training Ops | A4 completion certificate drafts | **Partial** | Generates HTML strings ([agents/training_ops/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/training_ops/agent.py#L51-L75)); no PDF render or Drive upload execution. |
| 6 | Training Ops | Post-course feedback follow-ups | **Partial** | Queues approval ([agents/training_ops/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/training_ops/agent.py#L77-L88)); no recipients or email execution. |
| 6 | Training Ops | Participant registration & attendance tracking | **Missing** | Mentioned in README and charter; no persistence table or `process_registration` handler. |
| 7 | **Content** | Draft LinkedIn posts, newsletters (L0 draft-only, never auto-posts) | **Partial** | Drafts & queues approval ([agents/content/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/content/agent.py#L25-L65)); no `speaker_bio` or `update_calendar` handler. |
| 7 | Content | Maintain persistent content calendar | **Missing** | Stored in in-memory Python list `self.calendar` ([agents/content/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/content/agent.py#L23)). |
| 8 | **Research** | Pre-meeting client briefs & MAS/PDPC/IMDA regulatory watch | **Partial** | Handler exists ([agents/research/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/research/agent.py#L43-L87)); `web.fetch_url` is a stub (Gap #8) and no schedule triggers regulatory watch. |
| 8 | Research | Verified `https://` source URLs on every claim | **Partial** | `validate_sourced_claims` ([agents/research/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/research/agent.py#L22-L34)) accepts both `http://` and `https://`. |
| 9 | **Governance** | Independent provider/model/credentials | **Working** | Separate env vars in [docker-compose.yml](file:///Volumes/Work/web-app-dev/TS-office/docker-compose.yml#L661-L671) and [agents/governance/main.py](file:///Volumes/Work/web-app-dev/TS-office/agents/governance/main.py#L21-L26). |
| 9 | Governance | Hash-chain audit verification & pause offending agent | **Partial** | Logic works ([agents/governance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/governance/agent.py#L30-L106)); nothing periodically triggers `audit_review` or feeds real `audit_events` from Postgres. |
| 9 | Governance | Cross-client leak & em-dash detection | **Working** | [agents/governance/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/governance/agent.py#L86-L106). |
| 10 | **Knowledge** | Drive filing with standard naming (`YYYY-MM-DD_<Client>_<DocType>_<Title>`) | **Partial** | Naming helper works ([agents/knowledge/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/knowledge/agent.py#L22-L35)); Drive connector is in-memory and approvals never execute. |
| 10 | Knowledge | Client-isolated `pgvector` knowledge base | **Missing** | Uses in-memory `self.kb_store: list` ([agents/knowledge/agent.py](file:///Volumes/Work/web-app-dev/TS-office/agents/knowledge/agent.py#L43)); `kb_documents` table and embeddings unused. |
| — | **Platform** | Auth, CSRF, per-agent secret scoping, quarantine, audit chain | **Working** | Implemented across `secrets.py`, `quarantine.py`, `audit.py`, `bus.py`, `dashboard/app.py`, `mcp_gateway/app.py`, `approval_gateway/app.py`. |
| — | Platform | Persistent single-use token store & rate limits | **Partial** | `RedisConsumedTokenStore` exists but not wired; rate cap is in-memory (Gap #10). |
| — | Platform | Dashboard Approval Queue / Task Board / Audit Viewer | **Missing** | Static placeholders ([services/dashboard/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/dashboard/app.py#L358-L376)). |
| — | Platform | Remote approval (Telegram webhook reachable) | **Partial** | Webhook code exists ([approval_gateway/app.py](file:///Volumes/Work/web-app-dev/TS-office/services/approval_gateway/app.py#L289-L332)), but no exposed port/tunnel. |

---

## 4. Design for Executing Approved Actions

### Goals & Hard Invariants
- **Nothing external happens without explicit human approval.**
- **Exact-what-you-saw binding:** Approval token hashes the *final* payload (after Ian's edits). No hidden mutation between review and execution.
- **At-most-once execution** across double-clicks, retries, restarts, and crashes. **Unknown outcomes are flagged, never auto-retried.**
- **`enquiry` keeps zero send scope.** Agents hold zero external credentials. Only `mcp-gateway` holds external credentials.
- **Accounting stays draft-only** (no payments, no IRAS filings, no auto-posting).

### Architecture: Dedicated Action Executor inside `approval-gateway` (or sibling `action-executor` worker)

Using a dedicated **executor** identity (`action_executor` with its own server-side HMAC agent token from `MCP_GATEWAY_TOKEN_SECRET`, allowed to call only approval-gated write tools **and only with a valid single-use `v1` approval token**) cleanly solves Gap #2 **without** granting `enquiry` (or any operational agent) extra send scopes.

```mermaid
sequenceDiagram
    participant Agent as Agent (e.g. enquiry)
    participant AG as Approval Gateway
    participant DB as Postgres (approvals)
    participant Ian as Ian (Dashboard / Telegram)
    participant Exec as Executor Worker (in AG)
    participant MCP as MCP Gateway (Redis JTI + Rate Cap)
    participant Ext as External Connector

    Agent->>AG: POST /approvals (action_type, draft_payload)
    AG->>DB: INSERT status='pending', draft_payload, payload_hash
    Ian->>AG: POST /approvals/{id}/decide (approved, edited_payload?)
    AG->>DB: Atomic UPDATE WHERE status='pending' -> 'approved',<br/>final_payload, final_hash, resolved_at
    Exec->>DB: Atomic claim: UPDATE WHERE status='approved'<br/>SET status='executing', claimed_at=NOW(), execution_key=uuid<br/>RETURNING *
    Exec->>Exec: Map action_type -> (mcp_tool, canonical_args)<br/>Verify SHA-256(canonical_args) == final_hash<br/>Issue v1 token bound to:<br/>agent_id='action_executor',<br/>requester_agent=record.agent_id,<br/>tool_name=mcp_tool, args_hash=final_hash
    Exec->>MCP: POST /tools/call (Bearer action_executor, approval_token, canonical_args)
    MCP->>MCP: Verify agent token, scope, v1 token sig/expiry/hash,<br/>Redis SET NX EX jti (atomic single-use),<br/>Redis send rate cap & outbound allow-list
    alt Definitive success
        MCP->>Ext: Execute external call
        Ext-->>MCP: ok + external_id
        MCP-->>Exec: 200 ok
        Exec->>DB: UPDATE status='executed', execution_result=...
        Exec->>DB: AuditLogger.record(outbound, ok)
    else Definitive pre-call rejection (400/401/403/429)
        MCP-->>Exec: 4xx
        Exec->>DB: UPDATE status='execution_failed', execution_error=...
    else Timeout / network drop / 5xx after claim
        Exec->>DB: UPDATE status='outcome_unknown', execution_error=...
        Exec-->>Ian: Alert Ian (Dashboard + Telegram) — DO NOT RETRY
    end
```

### Key Design Details

1. **Explicit `action_type` → `mcp_tool` Registry** (single source of truth in `config/action_registry.yaml` or shared module):

   | `action_type` | `mcp_tool` | Executable? | Payload Transformation / Resolution |
   |---|---|---|---|
   | `send_reply` | `email.send` | Yes | `{to, subject, body, in_reply_to?}` |
   | `send_overdue_chaser` | `email.send` | Yes | `{to, subject, body}` |
   | `upsert_contact_or_org` | `crm.upsert_record` | Yes | `{entity, data}` |
   | `send_calendar_invite` | `calendar.create_event` | Yes (with Gap #12 fix) | Requires **one** chosen slot (`start`, `end`) selected by Ian in the approval UI; cannot approve while only `proposed_slots` is present. |
   | `draft_quote_or_invoice` | `accounting.create_draft_invoice` | Yes (draft only) | Enforces `status: "draft"` server-side in `mcp-gateway`. |
   | `log_expense` | `accounting.log_expense` | Yes (draft only) | `{vendor, amount_sgd, ...}` |
   | `file_to_drive` | `drive.upload_file` | Yes | `{filename, folder, content}` |
   | `send_joining_instructions` | `email.send` (fan-out) | Yes (with Gap #13 fix) | **Split into per-recipient approval items OR expand at approval time** into individual child execution records (`approval_executions` table), each with its own `idempotency_key`, `jti`, and single-recipient `email.send` call. Recommend **per-recipient child rows** so one failed recipient does not block or duplicate others. |
   | `send_feedback_form` | `email.send` | Yes | Requires `recipients` list added to `TrainingOpsAgent.post_course_followup`. |
   | `draft_proposal`, `draft_sow`, `draft_certificate`, `draft_linkedin_post`, `draft_newsletter`, `publish_content` | *None* (`L0` draft-only) | Approve = mark `approved` only | Never calls an external write tool; `publish_content` stays `L0` forever. |

2. **Token Binding Fix (Gap #2)**:
   - Add an optional `requester_agent` claim to `v1` approval tokens for auditability, while binding `agent_id` to `action_executor` (or keep `agent_id` = `action_executor` only for tokens issued by the executor right before calling `mcp-gateway`).
   - Add `action_executor` to `config/mcp_scopes.yaml` containing **only** `requires_approval: true` write tools. `mcp-gateway` enforces that `action_executor` cannot call any tool without a valid single-use `v1` approval token.
   - `enquiry` remains strictly `email.list_unread` and `email.read_message` (and we remove `email.send` from `docs/agents/01_enquiry.md`).
   - Note: `approval_token` is **not** returned in HTTP decide responses to the dashboard/Telegram (reduces token leakage); the executor mints and consumes it internally right after atomic DB claim.

3. **Postgres Schema Additions** (new migration `003_execution_tracking.sql`):
   - Extend `approvals` with:
     - `status` values: `pending | approved | executing | executed | execution_failed | outcome_unknown | rejected | expired`
     - `mcp_tool TEXT`
     - `final_payload JSONB` (exact snapshot approved by Ian, `edited_payload` if not `None` else `draft_payload`)
     - `final_payload_hash TEXT`
     - `claimed_at TIMESTAMPTZ`, `executed_at TIMESTAMPTZ`
     - `execution_key UUID UNIQUE`
     - `execution_result JSONB`, `execution_error TEXT`
   - Optional `approval_executions` child table for multi-recipient fan-out (`send_joining_instructions`).
   - Add `processed_emails` table (`mailbox`, `uid`, `message_id`, `processed_at`) to prevent duplicate triage during IMAP polling.
   - Add `content_calendar` table (for Agent 7 persistence).
   - Add `scheduler_jobs` table (or Postgres advisory lock + `last_run_at`) so timed jobs run once per schedule window across restarts.

4. **Crash / Unknown-Outcome Handling**:
   - On startup, the executor scans for rows stuck in `status='executing'` longer than the HTTP timeout (e.g., 60s). It transitions them to `outcome_unknown` (never back to `approved`) and raises an alert in the Dashboard + Telegram so Ian can manually verify in Sent Mail / Calendar / CRM / Xero.
   - Double-click on Approve: `UPDATE approvals SET status='approved' WHERE approval_id=%s AND status='pending'` returns 0 rows on the second click → HTTP 409.
   - Outbound email safety guard during development: `EMAIL_ALLOWLIST` env var in `mcp-gateway` restricting `email.send` recipients strictly to Ian's test addresses (fail-closed if empty when `EMAIL_BACKEND=imap_smtp` and `TS_ENV!=production`).

5. **Persistent Replay & Rate Protection (Gap #10)**:
   - Wire `RedisConsumedTokenStore(redis_client)` in `services/mcp_gateway/app.py` whenever `REDIS_URL` is configured (fail-closed in production if Redis is unavailable).
   - Move `send_timestamps` rate cap into Redis sorted sets (`ZREMRANGEBYSCORE` + `ZCARD` + `ZADD` inside a Lua script or pipeline).

---

## 5. Accounts, Credentials & Decisions Needed from Ian

Before moving past Phase 1 into live connectors, please provide/confirm:

### Credentials (you add to `.env` yourself — never share or commit them)
1. **Mailbox (Phase 1)**
   - Confirm whether to use a dedicated **test IONOS mailbox** (or Gmail/other test account with app password) for Phase 1.
   - Confirm the **`EMAIL_ALLOWLIST`** of test recipient addresses permitted during development.
2. **LLM & Embedding Providers**
   - Confirm operational LLM provider/model (`.env.example` defaults to **OpenRouter** + `anthropic/claude-sonnet-4-6`).
   - Confirm independent Governance Agent provider/model (**OpenAI** `gpt-4o` in `.env.example`) — must be separate credentials/model.
   - Confirm **embedding provider** for `pgvector` `kb_documents` (currently `vector(1536)` — e.g. OpenAI `text-embedding-3-small`, OpenRouter embeddings, or local Ollama model requiring a dimension change).
3. **EspoCRM (Phase 3a)**
   - Confirm enabling `--profile crm` with a fresh API user/key in EspoCRM (`CRM_API_KEY`, `MARIADB_ROOT_PASSWORD`, `MARIADB_PASSWORD`).
4. **Google Calendar & Google Drive (Phase 3c–3d)**
   - Dedicated Google Cloud project + **test/sandbox Google account** (or secondary test calendar & Drive folder).
   - OAuth2 Desktop/Web credentials: `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` with minimal scopes (`calendar.events`, `calendar.readonly`, `drive.file`).
   - Confirm default calendar ID and root Drive folder ID.
5. **Accounting (Phase 3e)**
   - Decision: **Xero demo/sandbox organisation** (`XERO_CLIENT_ID`, `XERO_CLIENT_SECRET`, `XERO_TENANT_ID`) vs **Invoice Ninja** vs staying draft-only mock for now.
   - Reminder: draft invoices and draft expenses only — no payments, no IRAS filings, no auto-posting.
6. **Remote Approval Channel**
   - Decision: **Dashboard only (localhost / Tailscale / VPN)** vs **Telegram bot**.
   - If Telegram: confirm whether you prefer (a) **outbound long-polling** (`getUpdates`) inside `approval-gateway` (no public port needed, best security posture) or (b) exposing `approval-gateway`'s `/telegram/webhook` via a reverse proxy / Cloudflare Tunnel.

### Decisions to Confirm
- **Gap #12 (Scheduler slots):** Confirm you want the approval UI to show radio buttons for the 3 proposed SGT slots (plus editable `start`/`end`) and block approval until exactly 1 slot is chosen.
- **Gap #13 (Joining instructions):** Confirm splitting multi-recipient joining instructions into **per-recipient individual approval items** vs **one approval that fans out into individual child `email.send` executions**.
- **Admin Console in Docker:** Confirm whether `/admin` should stay read-only config (recommended for container immutability) or gain a dedicated writable config volume / DB-backed overrides table.
- **PDF generation:** Confirm whether A4 proposals/certificates should be uploaded as print-ready HTML initially or rendered to PDF (adds WeasyPrint system deps).

---

## 6. Phased Execution Roadmap

We will stop after each phase for your review, with end-to-end tests run against the **running Docker Compose stack**.

- **Phase 1 — One Complete Closed Loop**:
  - Migration `003_execution_tracking.sql` (`approvals` execution columns + `processed_emails`).
  - Wire `RedisConsumedTokenStore` + Redis rate cap + `EMAIL_ALLOWLIST` in `mcp-gateway`.
  - Add `action_executor` scope in `config/mcp_scopes.yaml` (keep `enquiry` read-only) + `action_type` → `mcp_tool` registry.
  - Implement atomic claim + execute + `outcome_unknown` handling in `approval-gateway`.
  - Fix `approval-gateway` `edited_payload` falsy check; fix `docs/agents/01_enquiry.md` doc drift.
  - Build real Dashboard Approval Queue UI (view draft, edit payload, approve/reject with CSRF) + Task Board + Audit Viewer backed by Postgres (and switch Dashboard `AuditLogger` to Postgres when `DATABASE_URL` is set).
  - Route `enquiry`'s `downstream_tasks` from `runner.py` to `crm` (at least `upsert_enquiry_record`).
  - **E2E test:** test email arrives → triaged → reply + CRM approval appear in dashboard → approve (with optional edit) → reply sent **once** (to allow-listed test address) and audited; double-click/replay blocked.

- **Phase 2 — Scheduling, Dispatch & Lifecycle**:
  - Enable `start_expiry_loop=True` in `approval-gateway` production entrypoint.
  - Add `scheduler` / polling loop service (or inside `orchestrator`) for: IMAP mailbox polling (with `processed_emails` dedup), `07:30 SGT` daily briefing, `Friday 16:30 SGT` weekly summary, stale deals check, overdue invoices check, governance audit review.
  - Persist `tasks` table lifecycle + `XAUTOCLAIM` crash recovery + DLQ in `agents/runner.py`.
  - Wire Telegram approval channel (long-polling or webhook per your decision).

- **Phase 3 — Real Connectors (one at a time, each with Docker E2E test)**:
  1. **EspoCRM** (`crm.search`, `crm.upsert_record`, `crm.log_note`) against `--profile crm`.
  2. **Web Fetch** (`web.fetch_url` → `safe_fetch_url`, keeping SSRF checks + quarantine).
  3. **Google Calendar** (`calendar.list_events`, `calendar.create_event`) + Gap #12 single-slot selection UI.
  4. **Google Drive** (`drive.list_files`, `drive.upload_file`).
  5. **Accounting** (Xero sandbox or chosen backend, draft-only).

- **Phase 4 — Persistence & Remaining Agents**:
  - Wire `pgvector` `kb_documents` + embedding provider (strict `client_id` isolation).
  - Persist Content calendar in Postgres; add `speaker_bio` and `update_calendar` handlers.
  - Resolve Gap #13 (joining instructions multi-recipient fan-out) + `TrainingOpsAgent` registration/attendance + feedback recipients.
  - Persist `agent_usage` and `agent_heartbeats` in Postgres; wire Dashboard metrics.
  - Decide/implement A4 PDF rendering if requested.
