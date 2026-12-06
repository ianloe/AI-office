"""Agent 8: Research and Intelligence Agent."""

from __future__ import annotations

import json
from typing import Any

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.llm import sanitise_british_output
from ts_agent_core.models import TaskMessage
from ts_agent_core.quarantine import sanitise_untrusted_text

RESEARCH_PROMPT = (
    "You are the Research and Intelligence Agent for Tactics Solutions (Singapore). "
    "Produce pre-meeting client briefs and MAS/PDPC/IMDA regulatory watch summaries. "
    "Every claim MUST include a source_url starting with http:// or https://. "
    "Use British English and never use em dashes. Return JSON with key 'claims': "
    "[{\"claim\": ..., \"source_url\": ...}]."
)


def validate_sourced_claims(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter or validate that every claim carries a valid http(s) source_url."""
    verified: list[dict[str, Any]] = []
    for item in claims:
        url = str(item.get("source_url", "")).strip()
        if url.startswith(("http://", "https://")):
            verified.append(
                {
                    "claim": sanitise_british_output(str(item.get("claim", ""))),
                    "source_url": url,
                }
            )
    return verified


class ResearchAgent(BaseAgent):
    """Produces sourced pre-meeting briefs and MAS/PDPC/IMDA regulatory intelligence."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="research", system_prompt=RESEARCH_PROMPT, **kwargs)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        urls: list[str] = task.payload.get("urls", [])
        fetched_snippets: list[str] = []
        for url in urls:
            web_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="web.fetch_url",
                arguments={"url": url},
            )
            raw_content = str(web_resp.result.get("content", ""))
            sanitised = sanitise_untrusted_text(raw_content)
            if sanitised.injection_detected:
                self.audit.record(
                    trace_id=task.trace_id,
                    agent_id=self.agent_id,
                    event_type="governance_alert",
                    action="web_injection_quarantined",
                    payload={"url": url, "patterns": sanitised.matched_patterns},
                    status="quarantined",
                )
                continue
            fetched_snippets.append(f"Source ({url}): {sanitised.wrapped_text}")

        topic = str(task.payload.get("topic", "MAS AI Governance"))
        llm_resp = await self.call_llm(
            trace_id=task.trace_id,
            user_prompt=(
                f"Task: {task.task_type} on {topic}.\n"
                f"Evidence:\n" + "\n".join(fetched_snippets)
            ),
        )
        try:
            parsed = json.loads(llm_resp.content)
            raw_claims = parsed.get("claims", [])
        except json.JSONDecodeError:
            raw_claims = []

        verified_claims = validate_sourced_claims(raw_claims)
        all_sourced = len(verified_claims) == len(raw_claims) and len(verified_claims) > 0
        return {
            "status": "brief_ready",
            "topic": topic,
            "claims": verified_claims,
            "all_claims_sourced": all_sourced,
        }
