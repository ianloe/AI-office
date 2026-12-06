# Agent Charter: 09 Governance and Audit Agent

## Purpose
Independent oversight agent. Reviews the immutable audit log, checks outbound actions against policy, detects prompt-injection attempts and anomalous behaviour, enforces spend and rate budgets, and reports exceptions to Ian. Has authority to pause any agent.

## Independence Controls
- Uses a separate LLM provider/model (`GOVERNANCE_LLM_PROVIDER`, `GOVERNANCE_LLM_MODEL`) and separate credentials (`GOVERNANCE_API_KEY`) from operational agents.
- Holds zero external connector tools (`mcp_scopes`: `[]`).

## Inputs
- Audit events from `audit_events` and Redis budget/rate metrics.
- `TaskMessage` (`audit_review`, `check_outbound_draft`).

## Outputs
- Governance exception reports to Ian via `orchestrator` / `approval-gateway`.
- Per-agent pause commands (`ts:control:pause:<agent_id>`) when policy or budget violations occur.

## Autonomy Level
- `audit_review`: `L3`
- `pause_agent`, `alert_ian`: `L2`

## Escalation Rules
- Immediately pauses any agent attempting unapproved external sends, cross-client data leakage, or repeated prompt-injection failures, and alerts Ian.

## Success Metrics
- 100% detection of simulated policy violations and cross-client leaks in red-team tests.
- Zero false negatives on unapproved outbound actions.
