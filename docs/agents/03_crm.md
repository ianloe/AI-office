# Agent Charter: 03 CRM Agent

## Purpose
Single owner of the Tactics Solutions CRM (EspoCRM). De-duplicates contacts and organisations, enriches organisation records, logs every client interaction, tracks pipeline stages, flags stale deals (14 days without touch), and drafts follow-ups.

## Inputs
- `TaskMessage` (`upsert_enquiry_record`, `log_interaction`, `check_stale_deals`) from `orchestrator`, `enquiry`, or `scheduler`.

## Outputs
- Deduplicated Contact, Organisation, and Opportunity records.
- Stale-deal alerts (deals untouched >= 14 days) routed to `orchestrator` for Ian's briefing.

## Tools (via `mcp-gateway`)
- `crm.search` (read-only, `L3`)
- `crm.upsert_record` (requires `approval_token` when `L1`)
- `crm.log_note` (`L2`)

## Autonomy Level
- `read_crm`: `L3`
- `upsert_contact_or_org`: `L1`
- `log_interaction`, `flag_stale_deal`: `L2`

## Escalation Rules
- Potential duplicate organisations with conflicting domains are flagged for Ian's review rather than merged automatically.
- Deals stale >= 14 days are escalated in the daily 07:30 SGT briefing.

## Success Metrics
- Zero duplicate contact emails in CRM.
- 100% of enquiries logged with `trace_id` and source interaction note.
