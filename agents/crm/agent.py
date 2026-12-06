"""Agent 3: CRM Agent (single owner of CRM)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")

CRM_PROMPT = (
    "You are the CRM Agent for Tactics Solutions (Singapore). "
    "You own contact deduplication, organisation enrichment, pipeline stages, "
    "and 14-day stale-deal detection. Use British English and never use em dashes."
)


class CRMAgent(BaseAgent):
    """Single owner of EspoCRM records, interaction logging, and stale-deal checks."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="crm", system_prompt=CRM_PROMPT, **kwargs)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "upsert_enquiry_record":
            email = str(task.payload.get("contact_email", ""))
            org_name = str(task.payload.get("organisation", "Unknown"))
            search_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="crm.search",
                arguments={"query": email, "entity": "contact"},
            )
            existing = search_resp.result.get("records", [])

            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="upsert_contact_or_org",
                summary=f"CRM upsert: {org_name} ({email})",
                draft_payload={
                    "entity": "Contact",
                    "data": {
                        "name": task.payload.get("contact_name", email),
                        "email": email,
                        "organisation": org_name,
                        "stage": "Enquiry",
                        "need": task.payload.get("need", ""),
                    },
                },
            )

            note_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="crm.log_note",
                arguments={
                    "record_id": existing[0]["id"] if existing else email,
                    "trace_id": task.trace_id,
                    "note": (
                        f"Inbound {task.payload.get('category', 'enquiry')}: "
                        f"{task.payload.get('need', '')}"
                    ),
                },
            )
            return {
                "status": "logged",
                "existing_matches": len(existing),
                "approval_id": approval.get("approval_id"),
                "note_logged": note_resp.ok,
            }

        if task.task_type == "check_stale_deals":
            stale_days = int(task.payload.get("stale_days", 14))
            opps_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="crm.search",
                arguments={"query": "", "entity": "opportunity"},
            )
            cutoff = datetime.now(tz=SGT) - timedelta(days=stale_days)
            stale: list[dict[str, Any]] = []
            for rec in opps_resp.result.get("records", []):
                touched_str = rec.get("last_touched_at")
                if touched_str and datetime.fromisoformat(str(touched_str)) <= cutoff:
                    stale.append(rec)
            return {"status": "checked", "stale_deals": stale, "count": len(stale)}

        return {"status": "ignored", "task_type": task.task_type}
