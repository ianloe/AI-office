"""Agent 4: Finance Agent."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")

FINANCE_PROMPT = (
    "You are the Finance Agent for Tactics Solutions (Singapore). "
    "Default currency is SGD (USD for overseas clients), GST is 9%. "
    "You never execute payments or file returns with IRAS. "
    "Use British English and never use em dashes."
)


def calculate_gst_totals(
    subtotal: float,
    *,
    currency: str = "SGD",
    is_overseas: bool = False,
    gst_rate: float = 0.09,
) -> dict[str, Any]:
    """Compute subtotal, 9% GST (0% if overseas export), and total with 2dp rounding."""
    sub_d = Decimal(str(subtotal)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    effective_rate = Decimal("0.00") if is_overseas else Decimal(str(gst_rate))
    gst_d = (sub_d * effective_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_d = sub_d + gst_d
    return {
        "currency": "USD" if is_overseas and currency == "SGD" else currency,
        "subtotal": float(sub_d),
        "gst_rate": float(effective_rate),
        "gst_amount": float(gst_d),
        "total": float(total_d),
    }


def chaser_tone_for_days_overdue(days_overdue: int) -> str:
    """Select escalating chaser tone based on days overdue."""
    if days_overdue >= 30:
        return "formal"
    if days_overdue >= 14:
        return "firm"
    return "gentle"


class FinanceAgent(BaseAgent):
    """Drafts quotes/invoices, tracks overdue payments, logs expenses, and forecasts cash."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(agent_id="finance", system_prompt=FINANCE_PROMPT, **kwargs)

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "draft_invoice":
            is_overseas = bool(task.payload.get("is_overseas", False))
            currency = str(task.payload.get("currency", self.settings.default_currency))
            totals = calculate_gst_totals(
                float(task.payload.get("subtotal", 0.0)),
                currency=currency,
                is_overseas=is_overseas,
                gst_rate=self.settings.gst_rate,
            )
            client_name = str(task.payload.get("client_name", "Client"))
            draft_payload = {
                "client_name": client_name,
                "client_email": task.payload.get("client_email", ""),
                "description": task.payload.get("description", "Advisory Services"),
                "page_size": "A4",
                **totals,
            }
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="draft_quote_or_invoice",
                summary=(
                    f"Draft invoice for {client_name}: "
                    f"{totals['currency']} {totals['total']:.2f} (incl. GST)"
                ),
                draft_payload=draft_payload,
            )
            return {
                "status": "drafted",
                "totals": totals,
                "approval_id": approval.get("approval_id"),
            }

        if task.task_type == "check_overdue_invoices":
            inv_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="accounting.list_invoices",
                arguments={},
            )
            now = datetime.now(tz=SGT)
            chasers: list[dict[str, Any]] = []
            for inv in inv_resp.result.get("invoices", []):
                if inv.get("status") != "unpaid":
                    continue
                due_raw = inv.get("due_date")
                if not due_raw:
                    continue
                due_dt = datetime.fromisoformat(str(due_raw)).astimezone(SGT)
                days_overdue = (now - due_dt).days
                if days_overdue >= 7:
                    tone = chaser_tone_for_days_overdue(days_overdue)
                    body = (
                        f"Dear {inv.get('client_name', 'Client')}, "
                        f"this is a {tone} reminder regarding invoice {inv.get('id')} "
                        f"for {inv.get('currency', 'SGD')} {inv.get('total', 0):.2f}, "
                        f"now {days_overdue} days past due."
                    )
                    approval = await self.request_approval(
                        task_id=task.task_id,
                        trace_id=task.trace_id,
                        action_type="send_overdue_chaser",
                        summary=f"Overdue chaser ({tone}, {days_overdue}d): {inv.get('id')}",
                        draft_payload={
                            "to": inv.get("client_email", ""),
                            "subject": f"Payment Reminder: Invoice {inv.get('id')}",
                            "body": body,
                            "tone": tone,
                        },
                    )
                    chasers.append(
                        {
                            "invoice_id": inv.get("id"),
                            "days_overdue": days_overdue,
                            "tone": tone,
                            "approval_id": approval.get("approval_id"),
                        }
                    )
            return {"status": "checked", "chasers": chasers, "count": len(chasers)}

        if task.task_type == "log_expense":
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="log_expense",
                summary=(
                    f"Log expense: {task.payload.get('vendor', 'Vendor')} "
                    f"SGD {float(task.payload.get('amount_sgd', 0)):.2f}"
                ),
                draft_payload=dict(task.payload),
            )
            return {"status": "queued_for_approval", "approval_id": approval.get("approval_id")}

        if task.task_type == "monthly_forecast":
            inv_resp = await self.call_tool(
                trace_id=task.trace_id,
                tool_name="accounting.list_invoices",
                arguments={},
            )
            invoices = inv_resp.result.get("invoices", [])
            confirmed_sgd = sum(
                float(i.get("total", 0.0)) for i in invoices if i.get("status") == "paid"
            )
            receivables_sgd = sum(
                float(i.get("total", 0.0)) for i in invoices if i.get("status") == "unpaid"
            )
            pipeline: list[dict[str, Any]] = task.payload.get("pipeline", [])
            weighted_pipeline_sgd = sum(
                float(d.get("value_sgd", 0.0)) * float(d.get("probability", 0.0))
                for d in pipeline
            )
            return {
                "status": "forecast_ready",
                "currency": "SGD",
                "confirmed_sgd": round(confirmed_sgd, 2),
                "receivables_sgd": round(receivables_sgd, 2),
                "weighted_pipeline_sgd": round(weighted_pipeline_sgd, 2),
                "projected_total_sgd": round(
                    confirmed_sgd + receivables_sgd + weighted_pipeline_sgd, 2
                ),
            }

        return {"status": "ignored", "task_type": task.task_type}
