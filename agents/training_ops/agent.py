"""Agent 6: Training Operations Agent."""

from __future__ import annotations

import os
from typing import Any

import psycopg

from agents.proposals.agent import render_a4_html
from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.models import TaskMessage

TRAINING_OPS_PROMPT = (
    "You are the Training Operations Agent for Tactics Solutions (Singapore). "
    "Manage workshop registrations, joining instructions, attendance, feedback, "
    "and A4 completion certificates. Use British English and never use em dashes."
)


class TrainingOpsAgent(BaseAgent):
    """Handles workshop registrations, joining instructions, attendance, and certificates."""

    def __init__(self, *, database_url: str | None = None, **kwargs: Any) -> None:
        super().__init__(agent_id="training_ops", system_prompt=TRAINING_OPS_PROMPT, **kwargs)
        self.registrations: list[dict[str, Any]] = []
        self._db_url = database_url if database_url is not None else os.getenv("DATABASE_URL")

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        course_title = str(task.payload.get("course_title", "Agentic AI Governance Workshop"))

        if task.task_type == "process_registration":
            name = str(task.payload.get("name", "")).strip()
            email = str(task.payload.get("email", "")).strip()
            if not email:
                return {"status": "rejected", "reason": "participant_email_required"}
            reg = {
                "course_title": course_title,
                "course_date": str(task.payload.get("course_date", "")),
                "participant_name": name or email,
                "participant_email": email,
                "organisation": str(task.payload.get("organisation", "")),
                "attended": bool(task.payload.get("attended", False)),
            }
            if self._db_url:
                with psycopg.connect(self._db_url) as conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO training_registrations (
                            course_title, course_date, participant_name,
                            participant_email, organisation, attended
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (course_title, participant_email) DO UPDATE SET
                            participant_name = EXCLUDED.participant_name,
                            organisation = EXCLUDED.organisation,
                            attended = EXCLUDED.attended
                        """,
                        (
                            reg["course_title"],
                            reg["course_date"],
                            reg["participant_name"],
                            reg["participant_email"],
                            reg["organisation"],
                            reg["attended"],
                        ),
                    )
                    conn.commit()
            else:
                self.registrations.append(reg)
            return {"status": "registered", "registration": reg}

        if task.task_type == "send_joining_instructions":
            participants: list[dict[str, str]] = task.payload.get("participants", [])
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="send_joining_instructions",
                summary=f"Joining instructions for {course_title} ({len(participants)} pax)",
                draft_payload={
                    "course_title": course_title,
                    "course_date": task.payload.get("course_date", ""),
                    "venue_or_link": task.payload.get("venue_or_link", "Singapore / Zoom"),
                    "subject": f"Joining Instructions: {course_title}",
                    "recipients": [p.get("email", "") for p in participants if p.get("email")],
                    "body": (
                        f"Dear participant, please find your joining instructions for "
                        f"{course_title}. Timing is in Asia/Singapore (SGT)."
                    ),
                },
            )
            return {
                "status": "queued_for_approval",
                "participant_count": len(participants),
                "approval_id": approval.get("approval_id"),
            }

        if task.task_type == "draft_certificates":
            attendees: list[dict[str, Any]] = task.payload.get("attendees", [])
            certs: list[dict[str, str]] = []
            for att in attendees:
                if not att.get("attended", False):
                    continue
                name = str(att.get("name", "Participant"))
                html = render_a4_html(
                    "Certificate of Completion",
                    f"<p>This certifies that <strong>{name}</strong> completed "
                    f"<em>{course_title}</em> delivered by Ian Loe, Tactics Solutions.</p>",
                )
                certs.append({"name": name, "page_size": "A4", "html": html})
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="draft_certificate",
                summary=f"Draft {len(certs)} A4 certificates for {course_title}",
                draft_payload={"course_title": course_title, "certificates": certs},
            )
            return {
                "status": "certificates_drafted",
                "count": len(certs),
                "approval_id": approval.get("approval_id"),
            }

        if task.task_type == "post_course_followup":
            recipients = [
                str(r).strip() for r in task.payload.get("recipients", []) if str(r).strip()
            ]
            feedback_url = str(
                task.payload.get("feedback_url", "https://forms.example.sg/ts")
            )
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="send_feedback_form",
                summary=f"Post-course feedback form for {course_title}",
                draft_payload={
                    "course_title": course_title,
                    "subject": f"Feedback Request: {course_title}",
                    "recipients": recipients,
                    "feedback_url": feedback_url,
                    "body": (
                        f"Thank you for attending {course_title}. "
                        f"Please share your feedback here: {feedback_url}"
                    ),
                },
            )
            return {"status": "followup_queued", "approval_id": approval.get("approval_id")}

        return {"status": "ignored", "task_type": task.task_type}
