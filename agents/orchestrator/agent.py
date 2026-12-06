"""Agent 0: Orchestrator ('Chief of Staff')."""

from __future__ import annotations

from typing import Any

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.bus import MessageBus
from ts_agent_core.llm import sanitise_british_output
from ts_agent_core.models import TaskMessage

ORCHESTRATOR_PROMPT = (
    "You are the Chief of Staff (Orchestrator) for Tactics Solutions, an independent AI "
    "governance, agentic AI, and executive education practice in Singapore run by Ian Loe. "
    "Use British English. Never use em dashes. Summarise clearly and concisely."
)


class OrchestratorAgent(BaseAgent):
    """Routes tasks between agents and produces 07:30 SGT briefings and weekly summaries."""

    def __init__(self, *, bus: MessageBus | None = None, **kwargs: Any) -> None:
        super().__init__(agent_id="orchestrator", system_prompt=ORCHESTRATOR_PROMPT, **kwargs)
        self.bus = bus
        self.routed_tasks: list[TaskMessage] = []

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "route_tasks":
            downstream: list[dict[str, Any]] = task.payload.get("tasks", [])
            dispatched: list[str] = []
            for item in downstream:
                routed = TaskMessage(
                    trace_id=task.trace_id,
                    parent_task_id=task.task_id,
                    source_agent=self.agent_id,
                    target_agent=str(item["target_agent"]),
                    task_type=str(item["task_type"]),
                    priority=int(item.get("priority", 5)),
                    hop_count=task.hop_count + 1,
                    payload=dict(item.get("payload", {})),
                )
                self.routed_tasks.append(routed)
                if self.bus is not None:
                    self.bus.publish(routed)
                dispatched.append(f"{routed.target_agent}:{routed.task_type}")
            self.audit.record(
                trace_id=task.trace_id,
                agent_id=self.agent_id,
                event_type="decision",
                action="route_tasks",
                payload={"dispatched": dispatched},
            )
            return {"status": "routed", "dispatched": dispatched}

        if task.task_type in ("daily_briefing", "weekly_summary"):
            items = task.payload.get("items", [])
            prompt = (
                f"Prepare Ian Loe's {task.task_type.replace('_', ' ')} (Asia/Singapore).\n"
                f"Items: {items}"
            )
            resp = await self.call_llm(trace_id=task.trace_id, user_prompt=prompt)
            return {"status": "ok", "briefing": sanitise_british_output(resp.content)}

        return {"status": "ignored", "task_type": task.task_type}
