"""Agent 5: Proposals and Contracts Agent."""

from __future__ import annotations

import re
from typing import Any

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.llm import sanitise_british_output
from ts_agent_core.models import TaskMessage

PROPOSALS_PROMPT = (
    "You are the Proposals and Contracts Agent for Tactics Solutions (Singapore). "
    "Generate structured A4 proposals and SOWs in British English. Never use em dashes. "
    "Flag any non-standard commercial or legal terms for Ian Loe."
)

_NON_STANDARD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("unlimited_liability", re.compile(r"\bunlimited\s+liability\b", re.IGNORECASE)),
    (
        "extended_payment_terms",
        re.compile(r"\bnet\s*(?:60|90|120)\b|\b(?:60|90|120)\s+days\b", re.IGNORECASE),
    ),
    ("full_ip_assignment", re.compile(r"\bassign\s+all\s+background\s+ip\b", re.IGNORECASE)),
    ("exclusivity_clause", re.compile(r"\bexclusiv(?:e|ity)\b", re.IGNORECASE)),
]


def detect_non_standard_terms(text: str) -> list[str]:
    """Scan contract/SOW text for non-standard legal or commercial clauses."""
    return [name for name, pat in _NON_STANDARD_PATTERNS if pat.search(text)]


def render_a4_html(title: str, body_html: str) -> str:
    """Wrap proposal or certificate content in an A4 print-ready HTML container."""
    return (
        "<!DOCTYPE html><html lang='en-GB'><head><meta charset='utf-8'/>"
        "<style>@page { size: A4; margin: 20mm; } "
        "body { font-family: Georgia, serif; max-width: 170mm; margin: 0 auto; }"
        "</style></head><body>"
        f"<h1>{title}</h1>{body_html}</body></html>"
    )


class ProposalsAgent(BaseAgent):
    """Builds A4 proposals/SOWs from CRM context and flags non-standard terms."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="proposals", system_prompt=PROPOSALS_PROMPT, **kwargs)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        client_name = str(task.payload.get("client_name", "Prospective Client"))
        scope = str(task.payload.get("scope", "AI Governance Advisory"))
        terms_text = str(task.payload.get("client_terms", ""))
        flagged_terms = detect_non_standard_terms(terms_text)

        crm_resp = await self.call_tool(
            trace_id=task.trace_id,
            tool_name="crm.search",
            arguments={"query": client_name, "entity": "all"},
        )
        crm_context = crm_resp.result.get("records", [])

        llm_resp = await self.call_llm(
            trace_id=task.trace_id,
            user_prompt=(
                f"Draft an A4 {task.task_type} for {client_name} covering: {scope}.\n"
                f"CRM context: {crm_context}\n"
                f"Currency: {task.payload.get('currency', 'SGD')}, GST 9%."
            ),
        )
        body = sanitise_british_output(llm_resp.content)
        a4_html = render_a4_html(f"Tactics Solutions Proposal: {client_name}", f"<p>{body}</p>")

        flag_note = f" [FLAGGED TERMS: {', '.join(flagged_terms)}]" if flagged_terms else ""
        approval = await self.request_approval(
            task_id=task.task_id,
            trace_id=task.trace_id,
            action_type="draft_proposal",
            summary=f"Proposal for {client_name}{flag_note}",
            draft_payload={
                "client_name": client_name,
                "page_size": "A4",
                "flagged_terms": flagged_terms,
                "content_html": a4_html,
            },
        )
        return {
            "status": "drafted",
            "page_size": "A4",
            "flagged_terms": flagged_terms,
            "approval_id": approval.get("approval_id"),
        }
