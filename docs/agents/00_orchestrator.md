# Agent Charter: 00 Orchestrator ("Chief of Staff")

## Purpose
Routes tasks between operational agents, owns the task board, resolves scheduling or priority conflicts, and produces Ian Loe's daily 07:30 SGT briefing and Friday weekly summary. The only agent that communicates directly with Ian.

## Inputs
- `TaskMessage` events from any agent (`route_task`, `conflict_escalation`, `status_update`).
- Scheduled triggers for daily 07:30 SGT briefing and Friday 16:30 SGT weekly summary.

## Outputs
- Routed `TaskMessage` events to target agents (`enquiry`, `scheduler`, `crm`, `finance`, `proposals`, `training_ops`, `content`, `research`, `knowledge`).
- Daily 07:30 SGT briefing and weekly summary payloads for Ian (Dashboard / Telegram).

## Tools (via `mcp-gateway`)
- None directly (`mcp_scopes`: `[]`). Orchestrator delegates external reads/writes to specialist agents.

## Autonomy Level
- `route_task`: `L2` (act then notify / log)
- `daily_briefing`: `L2`
- `weekly_summary`: `L2`
- `send_direct_message_to_ian`: `L2`

## Escalation Rules
- Escalates to Ian immediately if two agents conflict on client priority, if an approval is overdue > 12h, or if `governance` raises a policy/injection alert.

## Success Metrics
- 100% of inbound tasks routed with valid `trace_id` within 5 seconds.
- Zero missed 07:30 SGT daily briefings.
- Zero unacknowledged dead-letter queue (DLQ) items.
