"""Stateful test and sandbox connectors for Email, Calendar, CRM, Drive, and Accounting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4


@dataclass
class ConnectorState:
    """In-memory state for test mailbox, test calendar, CRM, Drive, and Accounting."""

    emails: dict[str, dict[str, Any]] = field(default_factory=dict)
    sent_emails: list[dict[str, Any]] = field(default_factory=list)
    calendar_events: list[dict[str, Any]] = field(default_factory=list)
    crm_contacts: dict[str, dict[str, Any]] = field(default_factory=dict)
    crm_organisations: dict[str, dict[str, Any]] = field(default_factory=dict)
    crm_opportunities: dict[str, dict[str, Any]] = field(default_factory=dict)
    crm_notes: list[dict[str, Any]] = field(default_factory=list)
    drive_files: list[dict[str, Any]] = field(default_factory=list)
    invoices: list[dict[str, Any]] = field(default_factory=list)
    expenses: list[dict[str, Any]] = field(default_factory=list)


def build_stateful_handlers(
    state: ConnectorState | None = None,
) -> tuple[ConnectorState, dict[str, Any]]:
    """Build stateful MCP tool handlers backed by ConnectorState."""
    st = state or ConnectorState()

    async def email_list_unread(args: dict[str, Any]) -> dict[str, Any]:
        unread = [msg for msg in st.emails.values() if not msg.get("read", False)]
        return {"messages": unread, "count": len(unread)}

    async def email_read_message(args: dict[str, Any]) -> dict[str, Any]:
        msg_id = str(args.get("message_id", ""))
        msg = st.emails.get(msg_id)
        if not msg:
            return {"found": False, "message_id": msg_id}
        msg["read"] = True
        return {"found": True, "message": msg}

    async def email_send(args: dict[str, Any]) -> dict[str, Any]:
        record = {
            "id": f"sent-{uuid4().hex[:8]}",
            "to": args.get("to"),
            "subject": args.get("subject"),
            "body": args.get("body"),
        }
        st.sent_emails.append(record)
        return {"sent": True, "message": record}

    async def calendar_list_events(args: dict[str, Any]) -> dict[str, Any]:
        date_prefix = args.get("date_prefix")
        events = st.calendar_events
        if date_prefix:
            events = [e for e in events if str(e.get("start", "")).startswith(str(date_prefix))]
        return {"events": events, "count": len(events)}

    async def calendar_create_event(args: dict[str, Any]) -> dict[str, Any]:
        event = {
            "id": f"evt-{uuid4().hex[:8]}",
            "title": args.get("title"),
            "start": args.get("start"),
            "end": args.get("end"),
            "attendees": args.get("attendees", []),
            "meet_link": args.get("meet_link", f"https://meet.google.com/ts-{uuid4().hex[:6]}"),
            "agenda": args.get("agenda", ""),
        }
        st.calendar_events.append(event)
        return {"created": True, "event": event}

    async def crm_search(args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).lower()
        entity = str(args.get("entity", "all")).lower()
        matches: list[dict[str, Any]] = []
        if entity in ("all", "contact"):
            for c in st.crm_contacts.values():
                c_email = str(c.get("email", "")).lower()
                c_name = str(c.get("name", "")).lower()
                if query in c_email or query in c_name:
                    matches.append({"entity": "Contact", **c})
        if entity in ("all", "organisation", "account"):
            for org in st.crm_organisations.values():
                if query in str(org.get("name", "")).lower():
                    matches.append({"entity": "Organisation", **org})
        if entity in ("all", "opportunity", "deal"):
            for opp in st.crm_opportunities.values():
                if not query or query in str(opp.get("title", "")).lower():
                    matches.append({"entity": "Opportunity", **opp})
        return {"records": matches, "count": len(matches)}

    async def crm_upsert_record(args: dict[str, Any]) -> dict[str, Any]:
        entity = str(args.get("entity", "Contact"))
        data = dict(args.get("data", {}))
        if entity == "Contact":
            email = str(data.get("email", "")).lower()
            existing = next(
                (c for c in st.crm_contacts.values() if str(c.get("email", "")).lower() == email),
                None,
            )
            if existing:
                existing.update(data)
                return {"upserted": True, "deduplicated": True, "record": existing}
            rec_id = f"cnt-{uuid4().hex[:8]}"
            rec = {"id": rec_id, **data}
            st.crm_contacts[rec_id] = rec
            return {"upserted": True, "deduplicated": False, "record": rec}
        if entity in ("Organisation", "Account"):
            name = str(data.get("name", "")).lower()
            existing = next(
                (
                    o
                    for o in st.crm_organisations.values()
                    if str(o.get("name", "")).lower() == name
                ),
                None,
            )
            if existing:
                existing.update(data)
                return {"upserted": True, "deduplicated": True, "record": existing}
            rec_id = f"org-{uuid4().hex[:8]}"
            rec = {"id": rec_id, **data}
            st.crm_organisations[rec_id] = rec
            return {"upserted": True, "deduplicated": False, "record": rec}
        rec_id = str(data.get("id") or f"opp-{uuid4().hex[:8]}")
        rec = {"id": rec_id, **data}
        st.crm_opportunities[rec_id] = rec
        return {"upserted": True, "deduplicated": False, "record": rec}

    async def crm_log_note(args: dict[str, Any]) -> dict[str, Any]:
        note = {
            "id": f"note-{uuid4().hex[:8]}",
            "record_id": args.get("record_id"),
            "trace_id": args.get("trace_id"),
            "note": args.get("note"),
        }
        st.crm_notes.append(note)
        return {"logged": True, "note": note}

    async def drive_list_files(args: dict[str, Any]) -> dict[str, Any]:
        return {"files": st.drive_files}

    async def drive_upload_file(args: dict[str, Any]) -> dict[str, Any]:
        doc = {
            "id": f"drv-{uuid4().hex[:8]}",
            "filename": args.get("filename"),
            "folder": args.get("folder", "Tactics-Solutions"),
            "content": args.get("content", ""),
        }
        st.drive_files.append(doc)
        return {"uploaded": True, "file": doc}

    async def accounting_list_invoices(args: dict[str, Any]) -> dict[str, Any]:
        return {"invoices": st.invoices, "currency": "SGD"}

    async def accounting_create_draft_invoice(args: dict[str, Any]) -> dict[str, Any]:
        inv = {
            "id": f"inv-{uuid4().hex[:8]}",
            "status": "draft",
            "currency": args.get("currency", "SGD"),
            "gst_rate": 0.09,
            **args,
        }
        st.invoices.append(inv)
        return {"draft_created": True, "invoice": inv}

    async def accounting_log_expense(args: dict[str, Any]) -> dict[str, Any]:
        exp = {"id": f"exp-{uuid4().hex[:8]}", "currency": "SGD", **args}
        st.expenses.append(exp)
        return {"expense_logged": True, "expense": exp}

    async def web_fetch_url(args: dict[str, Any]) -> dict[str, Any]:
        return {"url": args.get("url"), "content": "", "note": "stub_web_connector"}

    handlers: dict[str, Any] = {
        "email.list_unread": email_list_unread,
        "email.read_message": email_read_message,
        "email.send": email_send,
        "calendar.list_events": calendar_list_events,
        "calendar.create_event": calendar_create_event,
        "crm.search": crm_search,
        "crm.upsert_record": crm_upsert_record,
        "crm.log_note": crm_log_note,
        "drive.list_files": drive_list_files,
        "drive.upload_file": drive_upload_file,
        "accounting.list_invoices": accounting_list_invoices,
        "accounting.create_draft_invoice": accounting_create_draft_invoice,
        "accounting.log_expense": accounting_log_expense,
        "web.fetch_url": web_fetch_url,
    }
    return st, handlers
