![TS-Office Multi-Agent AI Back Office](docs/assets/ts-office-banner.jpg)

# TS-Office

Multi-agent AI back office for **Tactics Solutions** (Singapore), an independent advisory, training, and speaking practice run by Ian Loe. Runs entirely from Docker Compose with strict least-privilege tool access, human-in-the-loop approvals, and independent governance auditing.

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

## 15-Minute Quick Start

1. **Clone & configure environment**:
   ```bash
   cp .env.example .env
   # Populate ANTHROPIC_API_KEY, GOVERNANCE_API_KEY, and Postgres/Redis passwords
   ```
2. **Start the stack**:
   ```bash
   make up
   ```
3. **Seed baseline data**:
   ```bash
   make seed
   ```
4. **Open the Control Centre & Admin Console**:
   - Control Centre: `http://localhost:8000/`
   - Administrative Console (update LLM URLs, API keys, models, and edit Markdown skills/charters): `http://localhost:8000/admin`
   - Prometheus: `http://localhost:9090` | Grafana: `http://localhost:3000`

## Autonomy Rollout Recommendation
- Start with `L0` (draft only) and `L1` (act after approval) in [config/autonomy.yaml](config/autonomy.yaml).
- Run the first two weeks in draft-only mode; promote individual actions to `L2` only once the approval queue shows minimal edits.

## Makefile Targets
- `make up`: Build and start all containers
- `make down`: Stop containers
- `make logs`: Tail container logs
- `make test`: Run pytest suite (unit, integration, red-team, week-in-the-life scenario)
- `make lint` / `make typecheck`: Run Ruff and strict Mypy
- `make seed`: Seed initial baseline data
- `make backup`: Back up PostgreSQL to `./backups/`
- `make pause-all`: Emergency global kill-switch

## Documentation
- Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Decisions Log: [docs/DECISIONS.md](docs/DECISIONS.md)
- Threat Model: [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)
- Operations Runbook & SGD Cost Report: [docs/RUNBOOK.md](docs/RUNBOOK.md)
- Agent Charters: `docs/agents/00_orchestrator.md` through `10_knowledge.md`
