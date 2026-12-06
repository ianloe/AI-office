# TS-Office Architecture Plan

## 1. System Overview

TS-Office is a containerised, multi-agent AI back office for **Tactics Solutions** (Singapore), an independent advisory, training, and speaking practice run by Ian Loe. The platform runs entirely from Docker Compose, enforcing strict least-privilege tool access, human-in-the-loop approvals, and independent governance auditing.

### Core Design Principles

1. **Zero Credential Exposure to Agents**: Agents never hold API keys or OAuth tokens for external systems (Gmail, Calendar, Drive, CRM, Accounting). All external tool calls pass through `mcp-gateway`, which enforces per-agent tool allow-lists and scopes.
2. **Untrusted Input Quarantine**: All inbound data (emails, attachments, web pages, calendar invites) is treated as untrusted data, never instructions. Inbound content passes through a dedicated quarantine parser and instruction-detection layer before reaching operational agents.
3. **Human-in-the-Loop by Default**: Every agent and action type is governed by an autonomy level (`L0` draft only, `L1` act after approval, `L2` act then notify, `L3` autonomous). All external actions start at `L0` or `L1`.
4. **Independent Governance**: The Governance and Audit Agent runs in its own container with separate credentials and a different LLM provider/model family from the operational agents it reviews.
5. **Immutable Auditability**: Every prompt, tool call, decision, approval, and outbound action is recorded in an append-only Postgres audit log with `agent_id`, `trace_id`, and timestamp (`Asia/Singapore`).

---

## 2. High-Level Architecture Diagram

```mermaid
flowchart TB
    subgraph External["External Systems and Channels"]
        User["Ian Loe (Telegram / Web Dashboard)"]
        Email["Gmail / IMAP"]
        Cal["Google Calendar"]
        Drive["Google Drive"]
        Xero["Xero / Invoice Ninja"]
        Web["Public Web / Regulators"]
    end

    subgraph Core["Shared Infrastructure"]
        Dashboard["Web Dashboard (FastAPI + HTMX/UI)"]
        Approval["Approval Gateway"]
        Bus["Redis Streams (Message Bus & Task Queue)"]
        DB[("Postgres 16 + pgvector\n(State, Audit Log, KB)")]
        MCP["MCP Gateway\n(Per-Agent Scoped Connectors)"]
        CRM["Self-Hosted CRM\n(EspoCRM / Twenty)"]
    end

    subgraph Agents["Agent Containers (11 Isolated Services)"]
        A0["0. Orchestrator (Chief of Staff)"]
        A1["1. Enquiry Agent"]
        A2["2. Scheduler Agent"]
        A3["3. CRM Agent"]
        A4["4. Finance Agent"]
        A5["5. Proposals & Contracts Agent"]
        A6["6. Training Operations Agent"]
        A7["7. Content & Marketing Agent"]
        A8["8. Research & Intelligence Agent"]
        A9["9. Governance & Audit Agent"]
        A10["10. Knowledge & Admin Agent"]
    end

    subgraph Obs["Observability"]
        Prom["Prometheus"]
        Graf["Grafana"]
    end

    User <--> Dashboard
    User <--> Approval
    Approval <--> Bus
    Dashboard <--> DB
    Dashboard <--> Approval

    A0 <--> Bus
    A1 <--> Bus
    A2 <--> Bus
    A3 <--> Bus
    A4 <--> Bus
    A5 <--> Bus
    A6 <--> Bus
    A7 <--> Bus
    A8 <--> Bus
    A10 <--> Bus

    Agents --> MCP
    Agents --> DB
    MCP --> Email
    MCP --> Cal
    MCP --> Drive
    MCP --> Xero
    MCP --> CRM
    MCP --> Web

    A9 -. "Reads Audit Log & Enforces Kill Switch" .-> DB
    A9 -. "Pauses Agents / Alerts Ian" .-> Bus
    A9 --> Approval

    Agents -. "/metrics & JSON logs" .-> Prom
    Prom --> Graf
```

---

## 3. Component Breakdown

### 3.1 Shared Services
- **Postgres 16 (`pgvector`)**: Primary relational store for task state, agent budgets, approval requests, immutable audit log (`audit_events` with append-only permissions), and vector embeddings for the Knowledge Base.
- **Redis**: Message bus (Redis Streams with consumer groups and dead-letter queues), rate-limiting counters, and global/per-agent pause flags (`kill_switch:*`).
- **MCP Gateway (`mcp-gateway`)**: Single FastAPI service exposing scoped MCP/tool endpoints. Validates `X-Agent-Id` and service token, checks per-agent tool allow-lists, sanitises responses, and logs every call to the audit log before/after execution.
- **Approval Gateway (`approval-gateway`)**: Manages `L1` approval requests, expiry timers, reminders, Telegram/Slack interactive callbacks, and dashboard approvals. Emits `approval.resolved` events back to Redis Streams.
- **Web Dashboard (`dashboard`)**: Lightweight operator UI showing the task board, approval queue (with inline diff/edit), agent health and pause controls, daily/monthly SGD cost per agent, and searchable audit log viewer.
- **CRM (`crm`)**: Self-hosted CRM (EspoCRM recommended; see `docs/DECISIONS.md`) accessed exclusively by the CRM Agent via `mcp-gateway`.
- **Observability (`prometheus`, `grafana`)**: Scrapes `/metrics` from all containers; pre-built Grafana dashboards for token usage, SGD spend, queue depth, latency, and governance exceptions.

### 3.2 Agent Containers
All 11 agents inherit from a shared `ts_agent_core` library providing:
- LLM provider abstraction (Anthropic Claude default; configurable provider/model per agent)
- Redis Streams consumer/producer with `trace_id` propagation
- Budget & rate-limit enforcement (token + SGD cap)
- Global and per-agent pause check before every task
- Structured JSON logging and Prometheus metrics
- Quarantine parser wrapper for any untrusted external payload

| ID | Agent | Primary Responsibility | Default Starting Autonomy |
|---|---|---|---|
| 0 | `orchestrator` | Task routing, conflict resolution, 07:30 SGT daily brief, Friday weekly summary | `L0`/`L1` (only agent talking directly to Ian) |
| 1 | `enquiry` | Inbox triage, quarantine parsing, fact extraction, draft replies in Ian's voice | `L0` (draft only) |
| 2 | `scheduler` | Slot proposals, clash detection, focus/travel protection, Zoom/Meet links | `L0`/`L1` (external invites require approval) |
| 3 | `crm` | Single owner of CRM, deduplication, pipeline tracking, 14-day stale deal alerts | `L1`/`L2` (internal CRM writes `L1` initially, external `L0`) |
| 4 | `finance` | Quotes/invoices (SGD, 9% GST), overdue chasing drafts, expense logging, monthly pack | `L0`/`L1` (never moves money or files with IRAS) |
| 5 | `proposals` | Proposals, SOWs, training quotes (A4 templates), flags non-standard terms | `L0` |
| 6 | `training-ops` | Registrations, joining instructions, materials, attendance, feedback, certificates | `L0`/`L1` |
| 7 | `content` | LinkedIn posts, outlines, newsletter, speaker bios, content calendar | `L0` (drafts only, never posts) |
| 8 | `research` | Pre-meeting briefs, MAS/PDPC/IMDA regulatory watch, competitor tracking (with URLs) | `L0`/`L2` (internal briefs only) |
| 9 | `governance` | Independent audit log review, prompt-injection detection, budget enforcement, pause power | `L2` (can pause any agent, alerts Ian) |
| 10 | `knowledge` | Drive filing with naming conventions, `pgvector` KB indexing, routine admin | `L1` |

---

## 4. Build Phases

- **Phase 0 (Current)**: Architecture plan, repo tree, threat model, decisions log. Pause for approval.
- **Phase 1**: Foundations: `docker-compose.yml`, Postgres + `pgvector` schema & migrations, Redis, `mcp-gateway` skeleton, `approval-gateway`, immutable audit log, dashboard skeleton, `ts_agent_core` shared library, CI workflow, `Makefile`.
- **Phase 2**: `orchestrator`, `enquiry`, `crm`, and `scheduler` agents end-to-end on test mailbox and test calendar. Demo: inbound enquiry -> quarantine parse -> CRM record -> draft reply + meeting proposal in approval queue.
- **Phase 3**: `finance`, `proposals`, and `training-ops` agents with A4 document generation (SGD, 9% GST) and accounting integration.
- **Phase 4**: `research`, `content`, `knowledge` agents, followed by the independent `governance` agent (separate model/credentials).
- **Phase 5**: Hardening: red-team prompt-injection suite, synthetic "week in the life" simulator, load/failure tests, backup/restore scripts, runbook, disaster recovery notes, and SGD cost report.
