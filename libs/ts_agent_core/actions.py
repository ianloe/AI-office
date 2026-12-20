"""Single source of truth mapping approval action_types to MCP gateway tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ActionSpec:
    """Metadata describing how an approved action maps to an MCP tool."""

    mcp_tool: str | None
    executable: bool
    requires_single_slot: bool = False
    multi_recipient: bool = False


# Maps agent action_type values (from config/autonomy.yaml) to mcp-gateway tool names.
# Draft-only L0 actions have mcp_tool=None and executable=False.
ACTION_REGISTRY: dict[str, ActionSpec] = {
    "send_reply": ActionSpec(mcp_tool="email.send", executable=True),
    "send_overdue_chaser": ActionSpec(mcp_tool="email.send", executable=True),
    "send_invoice": ActionSpec(mcp_tool="email.send", executable=True),
    "send_proposal": ActionSpec(mcp_tool="email.send", executable=True),
    "upsert_contact_or_org": ActionSpec(mcp_tool="crm.upsert_record", executable=True),
    "send_calendar_invite": ActionSpec(
        mcp_tool="calendar.create_event", executable=True, requires_single_slot=True
    ),
    "reschedule_external": ActionSpec(
        mcp_tool="calendar.create_event", executable=True, requires_single_slot=True
    ),
    "draft_quote_or_invoice": ActionSpec(
        mcp_tool="accounting.create_draft_invoice", executable=True
    ),
    "log_expense": ActionSpec(mcp_tool="accounting.log_expense", executable=True),
    "file_to_drive": ActionSpec(mcp_tool="drive.upload_file", executable=True),
    "send_joining_instructions": ActionSpec(
        mcp_tool="email.send", executable=True, multi_recipient=True
    ),
    "send_feedback_form": ActionSpec(
        mcp_tool="email.send", executable=True, multi_recipient=True
    ),
    # Draft-only (L0) actions: approval records sign-off with no external side effect.
    "draft_proposal": ActionSpec(mcp_tool=None, executable=False),
    "draft_sow": ActionSpec(mcp_tool=None, executable=False),
    "draft_certificate": ActionSpec(mcp_tool=None, executable=False),
    "draft_linkedin_post": ActionSpec(mcp_tool=None, executable=False),
    "draft_newsletter": ActionSpec(mcp_tool=None, executable=False),
    "publish_content": ActionSpec(mcp_tool=None, executable=False),
    # Direct MCP tool names (supported for backwards compatibility).
    "email.send": ActionSpec(mcp_tool="email.send", executable=True),
    "calendar.create_event": ActionSpec(mcp_tool="calendar.create_event", executable=True),
    "crm.upsert_record": ActionSpec(mcp_tool="crm.upsert_record", executable=True),
    "drive.upload_file": ActionSpec(mcp_tool="drive.upload_file", executable=True),
    "accounting.create_draft_invoice": ActionSpec(
        mcp_tool="accounting.create_draft_invoice", executable=True
    ),
    "accounting.log_expense": ActionSpec(mcp_tool="accounting.log_expense", executable=True),
}


def resolve_action_spec(action_type: str) -> ActionSpec | None:
    """Return the ActionSpec for an approval action_type, or None if unknown."""
    return ACTION_REGISTRY.get(action_type)


def build_execution_arguments(
    action_type: str, payload: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Resolve (mcp_tool, canonical_args) from an approved action payload.

    Raises ValueError if the action is non-executable or missing required fields
    (e.g. scheduler payload still containing multiple proposed_slots instead of
    one chosen start/end).
    """
    spec = resolve_action_spec(action_type)
    if spec is None or not spec.executable or not spec.mcp_tool:
        raise ValueError(f"Action '{action_type}' is not directly executable")

    args = dict(payload)

    if spec.requires_single_slot and (not args.get("start") or not args.get("end")):
        raise ValueError(
            "Calendar invite requires a single chosen 'start' and 'end' slot before execution"
        )

    if spec.mcp_tool == "accounting.create_draft_invoice":
        # Safety invariant: accounting stays strictly draft-only.
        args["status"] = "draft"

    return spec.mcp_tool, args
