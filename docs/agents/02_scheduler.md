# Agent Charter: 02 Scheduler Agent

## Purpose
Handles meeting requests, proposes available SGT slots from Google Calendar, avoids clashes, protects focus blocks and Singapore travel buffers, adds Zoom/Meet links, prepares agendas/reminders, and handles reschedules.

## Inputs
- `TaskMessage` (`propose_slots`, `schedule_meeting`, `reschedule_meeting`) from `orchestrator` or `enquiry`.
- Existing calendar events via `calendar.list_events`.

## Outputs
- Ranked list of 3 clash-free SGT meeting slots (respecting 09:00-18:00 SGT working hours, focus blocks, and 30-minute travel/buffer padding).
- Draft calendar invite / meeting proposal submitted to `approval-gateway` (`L0`/`L1`).

## Tools (via `mcp-gateway`)
- `calendar.list_events` (read-only, `L3`)
- `calendar.create_event` (requires `approval_token`, `L1`)
- `email.send` (requires `approval_token`, `L1`)

## Autonomy Level
- `read_calendar`: `L3`
- `propose_slots`: `L0`
- `send_calendar_invite`, `reschedule_external`: `L1`

## Escalation Rules
- Escalates to Ian if no clash-free slots exist within the requested window or if an external party requests overriding a protected focus block.

## Success Metrics
- Zero double-bookings or focus-block violations.
- 100% of external calendar invites gated by `approval_token`.
