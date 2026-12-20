"""Phase 1 closed-loop tests: triage -> dashboard review/edit -> execute once -> audit."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pytest
from agents.crm.agent import CRMAgent
from agents.enquiry.agent import EnquiryAgent
from agents.runner import dispatch_downstream_tasks
from services.approval_gateway.app import create_app as create_approval_app
from services.approval_gateway.store import InMemoryApprovalStore
from services.dashboard.app import create_app as create_dashboard_app
from services.mcp_gateway.app import create_app as create_mcp_app
from services.mcp_gateway.connectors import ConnectorState, build_stateful_handlers
from services.mcp_gateway.tokens import issue_agent_token
from tests.unit.test_budgets_and_bus import FakeRedis

from ts_agent_core.audit import InMemoryAuditLogger
from ts_agent_core.bus import MessageBus, stream_name
from ts_agent_core.config import get_settings
from ts_agent_core.llm import LLMClient, MockLLMProvider
from ts_agent_core.models import ApprovalStatus, TaskMessage


class _FullFakeRedis(FakeRedis):
    """FakeRedis extended with SET NX EX and sorted-set ops for gateway tests."""

    def __init__(self) -> None:
        super().__init__()
        self._zsets: dict[str, dict[str, float]] = {}

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:  # type: ignore[override]
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    def pipeline(self) -> Any:  # type: ignore[override]
        return _FullFakePipe(self)


class _FullFakePipe:
    def __init__(self, r: _FullFakeRedis) -> None:
        self._r = r
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    def zremrangebyscore(self, key: str, min_score: float, max_score: float) -> _FullFakePipe:
        self._ops.append(("zrem", (key, min_score, max_score)))
        return self

    def zcard(self, key: str) -> _FullFakePipe:
        self._ops.append(("zcard", (key,)))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> _FullFakePipe:
        self._ops.append(("zadd", (key, mapping)))
        return self

    def expire(self, key: str, seconds: int) -> _FullFakePipe:
        self._ops.append(("expire", (key, seconds)))
        return self

    def execute(self) -> list[Any]:
        out: list[Any] = []
        for op, args in self._ops:
            if op == "zrem":
                key, lo, hi = args
                zs = self._r._zsets.setdefault(key, {})
                for m in [k for k, v in zs.items() if lo <= v <= hi]:
                    del zs[m]
                out.append(True)
            elif op == "zcard":
                out.append(len(self._r._zsets.get(args[0], {})))
            elif op == "zadd":
                key, mapping = args
                self._r._zsets.setdefault(key, {}).update(mapping)
                out.append(len(mapping))
            else:
                out.append(True)
        self._ops.clear()
        return out


@pytest.mark.asyncio
async def test_phase1_closed_loop_with_edit_and_at_most_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_ALLOWLIST", "ian.test@example.sg,wei.ming@meridianbank.sg")
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    fake_redis = _FullFakeRedis()
    bus = MessageBus(fake_redis)  # type: ignore[arg-type]
    store = InMemoryApprovalStore()

    state = ConnectorState(
        emails={
            "msg-p1": {
                "id": "msg-p1",
                "from": "wei.ming@meridianbank.sg",
                "subject": "AI Governance Workshop",
                "body": "Hi Ian, could we discuss a workshop for our board?",
                "read": False,
            }
        }
    )
    _, handlers = build_stateful_handlers(state)
    mcp_app = create_mcp_app(
        settings=cfg,
        audit_logger=audit,
        handlers=handlers,
        redis_client=fake_redis,  # type: ignore[arg-type]
    )
    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    approval_app = create_approval_app(
        audit_logger=audit,
        store=store,
        start_executor_loop=True,
        mcp_http=mcp_http,
    )
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )
    dashboard_app = create_dashboard_app(
        settings=cfg,
        redis_client=fake_redis,  # type: ignore[arg-type]
        audit_logger=audit,
        approval_http=approval_http,
    )
    dashboard_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=dashboard_app), base_url="http://dashboard"
    )

    enquiry_json = json.dumps(
        {
            "category": "training",
            "organisation": "Meridian Bank",
            "contact_name": "Wei Ming",
            "contact_email": "wei.ming@meridianbank.sg",
            "need": "Board workshop on AI governance",
            "budget_signals": "SGD 15,000",
            "dates": "Q1 2027",
            "urgency": "high",
            "meeting_requested": False,
            "proposed_next_step": "Reply with scope",
            "draft_reply": "Initial draft reply.",
        }
    )
    enquiry = EnquiryAgent(
        settings=cfg,
        llm_client=LLMClient(
            agent_id="enquiry", provider=MockLLMProvider(enquiry_json), model="mock"
        ),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("enquiry"),
    )
    crm = CRMAgent(
        settings=cfg,
        llm_client=LLMClient(agent_id="crm", provider=MockLLMProvider(), model="mock"),
        audit_logger=audit,
        mcp_http=mcp_http,
        approval_http=approval_http,
        mcp_agent_token=issue_agent_token("crm"),
    )

    # 1. Triage inbound email and dispatch downstream tasks via runner helper
    triage_task = TaskMessage(
        source_agent="poller",
        target_agent="enquiry",
        task_type="triage_enquiry",
        payload={"message_id": "msg-p1"},
    )
    triage_res = await enquiry.run_task(triage_task)
    assert triage_res["status"] == "triaged"
    dispatched = dispatch_downstream_tasks(bus, triage_task, "enquiry", triage_res)
    assert dispatched == ["crm:upsert_enquiry_record"]
    assert len(fake_redis.streams[stream_name("crm")]) == 1

    # 2. Decode published CRM task from Redis stream and run CRMAgent
    published_crm_raw = fake_redis.streams[stream_name("crm")][0][1]["payload"]
    crm_task = TaskMessage.model_validate_json(published_crm_raw)
    await crm.run_task(crm_task)

    # 3. Verify enquiry still cannot call email.send directly
    enquiry_send = await mcp_http.post(
        "/tools/call",
        headers={"Authorization": f"Bearer {issue_agent_token('enquiry')}"},
        json={
            "agent_id": "enquiry",
            "trace_id": triage_task.trace_id,
            "tool_name": "email.send",
            "arguments": {"to": "wei.ming@meridianbank.sg", "subject": "No", "body": "No"},
        },
    )
    assert enquiry_send.status_code == 403

    # 4. Dashboard lists both pending approvals (send_reply + upsert_contact_or_org)
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}
    list_resp = await dashboard_http.get("/api/approvals", headers=reviewer_hdr)
    assert list_resp.status_code == 200
    approvals = list_resp.json()["approvals"]
    assert len(approvals) == 2
    reply_app = next(a for a in approvals if a["action_type"] == "send_reply")
    crm_app = next(a for a in approvals if a["action_type"] == "upsert_contact_or_org")

    # 5. Ian edits the reply body and approves via dashboard -> executes EXACT edited body
    edited_payload = dict(reply_app["draft_payload"])
    edited_payload["body"] = "Edited by Ian: pleased to schedule a board workshop."
    decide_resp = await dashboard_http.post(
        f"/api/approvals/{reply_app['approval_id']}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved", "edited_payload": edited_payload},
    )
    assert decide_resp.status_code == 200
    decided = decide_resp.json()
    assert decided["status"] == ApprovalStatus.EXECUTED.value
    assert len(state.sent_emails) == 1
    assert state.sent_emails[0]["body"] == edited_payload["body"]

    # 6. Double-click approve returns 409; re-execute is skipped (still 1 sent email)
    dup_decide = await dashboard_http.post(
        f"/api/approvals/{reply_app['approval_id']}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved", "edited_payload": edited_payload},
    )
    assert dup_decide.status_code == 409
    re_exec = await approval_http.post(
        f"/approvals/{reply_app['approval_id']}/execute", headers=reviewer_hdr
    )
    assert re_exec.json().get("skipped") is True
    assert len(state.sent_emails) == 1

    # 7. Approve CRM upsert -> executes into CRM state
    crm_decide = await dashboard_http.post(
        f"/api/approvals/{crm_app['approval_id']}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved"},
    )
    assert crm_decide.status_code == 200
    assert crm_decide.json()["status"] == ApprovalStatus.EXECUTED.value
    assert len(state.crm_contacts) == 1

    # 8. Dashboard audit viewer shows outbound executed events
    audit_resp = await dashboard_http.get("/api/audit?limit=50", headers=reviewer_hdr)
    assert audit_resp.status_code == 200
    outbound = [e for e in audit_resp.json()["events"] if e["event_type"] == "outbound"]
    assert {e["action"] for e in outbound} == {"email.send", "crm.upsert_record"}

    await dashboard_http.aclose()
    await approval_http.aclose()
    await mcp_http.aclose()


@pytest.mark.asyncio
async def test_email_allowlist_and_unknown_outcome_no_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMAIL_ALLOWLIST", "allowed@example.sg")
    cfg = get_settings()
    audit = InMemoryAuditLogger()
    store = InMemoryApprovalStore()
    state = ConnectorState()
    _, handlers = build_stateful_handlers(state)

    mcp_app = create_mcp_app(settings=cfg, audit_logger=audit, handlers=handlers)
    mcp_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp-gateway"
    )
    approval_app = create_approval_app(
        audit_logger=audit, store=store, start_executor_loop=True, mcp_http=mcp_http
    )
    approval_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=approval_app), base_url="http://approval-gateway"
    )
    create_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_CREATE_TOKEN']}"}
    reviewer_hdr = {"Authorization": f"Bearer {os.environ['APPROVAL_REVIEWER_TOKEN']}"}

    # 1. Blocked recipient -> execution_failed, nothing sent
    c1 = await approval_http.post(
        "/approvals",
        headers=create_hdr,
        json={
            "trace_id": "t-allow",
            "agent_id": "enquiry",
            "action_type": "send_reply",
            "autonomy_level": "L1",
            "summary": "Blocked recipient",
            "draft_payload": {"to": "outsider@real-client.com", "subject": "Hi", "body": "Hi"},
        },
    )
    d1 = await approval_http.post(
        f"/approvals/{c1.json()['approval_id']}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved"},
    )
    assert d1.json()["status"] == ApprovalStatus.EXECUTION_FAILED.value
    assert len(state.sent_emails) == 0

    # 2. Timeout/network error -> outcome_unknown, never retried
    class _FailingClient:
        async def post(self, *args: object, **kwargs: object) -> httpx.Response:
            raise httpx.ReadTimeout("timeout after send")

    fail_app = create_approval_app(
        audit_logger=audit,
        store=store,
        start_executor_loop=True,
        mcp_http=_FailingClient(),  # type: ignore[arg-type]
    )
    fail_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fail_app), base_url="http://approval-gateway"
    )
    c2 = await fail_http.post(
        "/approvals",
        headers=create_hdr,
        json={
            "trace_id": "t-unk",
            "agent_id": "enquiry",
            "action_type": "send_reply",
            "autonomy_level": "L1",
            "summary": "Timeout test",
            "draft_payload": {"to": "allowed@example.sg", "subject": "Hi", "body": "Hi"},
        },
    )
    aid2 = c2.json()["approval_id"]
    d2 = await fail_http.post(
        f"/approvals/{aid2}/decide",
        headers=reviewer_hdr,
        json={"decision": "approved"},
    )
    assert d2.json()["status"] == ApprovalStatus.OUTCOME_UNKNOWN.value
    retry = await fail_http.post(f"/approvals/{aid2}/execute", headers=reviewer_hdr)
    assert retry.json().get("skipped") is True
    assert retry.json()["status"] == ApprovalStatus.OUTCOME_UNKNOWN.value

    await fail_http.aclose()
    await approval_http.aclose()
    await mcp_http.aclose()
