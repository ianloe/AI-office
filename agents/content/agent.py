"""Agent 7: Content and Marketing Agent (drafts only, never posts)."""

from __future__ import annotations

from typing import Any

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.llm import sanitise_british_output
from ts_agent_core.models import TaskMessage

CONTENT_PROMPT = (
    "You are the Content and Marketing Agent for Ian Loe at Tactics Solutions (Singapore). "
    "Draft LinkedIn posts, article outlines, newsletters, and speaker bios in Ian's voice. "
    "Use British English and never use em dashes. Drafts only; never post externally."
)


class ContentAgent(BaseAgent):
    """Drafts thought-leadership content and maintains the content calendar (L0 only)."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="content", system_prompt=CONTENT_PROMPT, **kwargs)
        self.calendar: list[dict[str, Any]] = []

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        topic = str(task.payload.get("topic", "Practical AI Governance for Boards"))
        format_type = str(task.payload.get("format", "linkedin_post"))
        source_material = str(task.payload.get("source_material", ""))

        llm_resp = await self.call_llm(
            trace_id=task.trace_id,
            user_prompt=(
                f"Draft a {format_type} on '{topic}' in Ian Loe's voice.\n"
                f"Source material: {source_material}"
            ),
        )
        draft_text = sanitise_british_output(llm_resp.content)

        action_type = "draft_newsletter" if format_type == "newsletter" else "draft_linkedin_post"
        approval = await self.request_approval(
            task_id=task.task_id,
            trace_id=task.trace_id,
            action_type=action_type,
            summary=f"Content draft ({format_type}): {topic}",
            draft_payload={
                "format": format_type,
                "topic": topic,
                "draft_text": draft_text,
                "auto_post": False,
            },
        )
        self.calendar.append(
            {
                "topic": topic,
                "format": format_type,
                "scheduled_date": task.payload.get("scheduled_date", "TBD"),
                "approval_id": approval.get("approval_id"),
            }
        )
        return {
            "status": "drafted",
            "format": format_type,
            "draft_text": draft_text,
            "approval_id": approval.get("approval_id"),
        }
