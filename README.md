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
- Agent Charters: `docs/agents/00_orchestrator.md` through `10_knowledge.md`
