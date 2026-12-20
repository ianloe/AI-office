"""Web Dashboard & Administrative Console with session/bearer auth and CSRF protection."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
import redis
from fastapi import FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.dashboard.admin import create_admin_router
from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.budgets import PAUSE_ALL_KEY
from ts_agent_core.config import Settings, get_settings
from ts_agent_core.http_hardening import apply_fastapi_hardening
from ts_agent_core.logging import configure_logging
from ts_agent_core.secrets import require_secret, verify_password

configure_logging("dashboard")

_EXEMPT_PATHS = frozenset({"/health", "/login"})
_MAX_LOGIN_FAILURES = 5
_LOCKOUT_SECONDS = 300


def _sign_session(username: str, ttl_seconds: int = 28800) -> tuple[str, str]:
    secret = require_secret("DASHBOARD_SESSION_SECRET", min_length=32).encode("utf-8")
    exp = int(time.time()) + ttl_seconds
    nonce = base64.urlsafe_b64encode(os.urandom(16)).decode("ascii").rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"u": username, "exp": exp, "n": nonce}).encode("utf-8")
    ).decode("ascii")
    sig = hmac.new(secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
    cookie_val = f"{payload}.{sig}"
    csrf_tok = hmac.new(secret, f"csrf:{cookie_val}".encode("ascii"), hashlib.sha256).hexdigest()
    return cookie_val, csrf_tok


def _verify_session(cookie_val: str | None) -> tuple[bool, str | None]:
    if not cookie_val or "." not in cookie_val:
        return False, None
    secret = require_secret("DASHBOARD_SESSION_SECRET", min_length=32).encode("utf-8")
    payload, sig = cookie_val.rsplit(".", 1)
    expected = hmac.new(secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False, None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
        if int(data["exp"]) < int(time.time()):
            return False, None
    except Exception:
        return False, None
    csrf_tok = hmac.new(secret, f"csrf:{cookie_val}".encode("ascii"), hashlib.sha256).hexdigest()
    return True, csrf_tok


def create_app(
    settings: Settings | None = None,
    redis_client: redis.Redis[Any] | None = None,
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
    audit_logger: AuditLogger | InMemoryAuditLogger | None = None,
    admin_enabled: bool | None = None,
    approval_http: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Create the authenticated Dashboard FastAPI application."""
    cfg = settings or get_settings()
    r_client = redis_client
    if audit_logger is not None:
        audit: AuditLogger | InMemoryAuditLogger = audit_logger
    elif os.getenv("DATABASE_URL"):
        audit = AuditLogger(os.environ["DATABASE_URL"])
    else:
        audit = InMemoryAuditLogger()
    failed_logins: dict[str, tuple[int, float]] = {}

    is_prod = os.getenv("TS_ENV", "development").lower() == "production"
    application = FastAPI(
        title="TS-Office Dashboard",
        version="0.1.0",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
    )
    apply_fastapi_hardening(application)
    assets_dir = Path("docs/assets").resolve()
    if assets_dir.exists():
        application.mount("/static", StaticFiles(directory=str(assets_dir)), name="static")

    application.include_router(
        create_admin_router(
            config_dir=config_dir,
            skills_dir=skills_dir,
            audit_logger=audit,
            admin_enabled=admin_enabled,
        )
    )

    @application.middleware("http")
    async def auth_and_csrf_middleware(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if path in _EXEMPT_PATHS or path.startswith("/static/"):
            exempt_resp: Response = await call_next(request)
            return exempt_resp

        # 1. Authenticate via Reviewer Bearer token OR signed session cookie
        auth_hdr = request.headers.get("authorization", "")
        using_bearer = False
        session_csrf: str | None = None

        if auth_hdr.startswith("Bearer "):
            reviewer_tok = require_secret("APPROVAL_REVIEWER_TOKEN", min_length=32)
            supplied = auth_hdr.removeprefix("Bearer ").strip()
            if not hmac.compare_digest(supplied, reviewer_tok):
                return JSONResponse({"detail": "Invalid bearer token"}, status_code=401)
            using_bearer = True
        else:
            ok, session_csrf = _verify_session(request.cookies.get("ts_session"))
            if not ok:
                accept = request.headers.get("accept", "")
                if "text/html" in accept and not path.startswith(("/api/", "/control/")):
                    return RedirectResponse(url="/login", status_code=302)
                return JSONResponse({"detail": "Authentication required"}, status_code=401)

        # 2. Enforce CSRF + Origin/Host check on state-changing requests using cookies
        if request.method in ("POST", "PUT", "DELETE", "PATCH") and not using_bearer:
            origin = request.headers.get("origin")
            host = request.headers.get("host")
            if origin and host:
                parsed_origin = urlparse(origin)
                if parsed_origin.netloc != host:
                    return JSONResponse(
                        {"detail": "Cross-origin request rejected"}, status_code=403
                    )
            csrf_hdr = request.headers.get("x-csrf-token", "")
            if not session_csrf or not hmac.compare_digest(csrf_hdr, session_csrf):
                return JSONResponse({"detail": "Missing or invalid CSRF token"}, status_code=403)

        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self'; frame-ancestors 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def _get_redis() -> redis.Redis[Any] | None:
        if r_client is not None:
            return r_client
        url = os.getenv("REDIS_URL", cfg.redis_url)
        try:
            return redis.Redis.from_url(url)
        except Exception:
            return None

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "dashboard"}

    @application.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @application.get("/login", response_class=HTMLResponse)
    async def login_page() -> str:
        return """<!DOCTYPE html>
<html lang="en-GB">
<head><meta charset="utf-8" /><title>TS-Office Sign In</title>
<style>
  body { font-family: system-ui, sans-serif; background: #f8fafc; display: grid;
         place-items: center; min-height: 90vh; margin: 0; }
  form { background: #fff; padding: 2rem; border: 1px solid #e2e8f0;
         border-radius: 8px; width: 320px; }
  input { width: 100%; padding: 0.55rem; margin: 0.5rem 0 1rem;
          border: 1px solid #cbd5e1; border-radius: 6px; box-sizing: border-box; }
  button { width: 100%; padding: 0.6rem; border: 0; border-radius: 6px;
           background: #0f766e; color: #fff; font-weight: 600; cursor: pointer; }
</style></head>
<body>
  <form method="post" action="/login">
    <h2>TS-Office Sign In</h2>
    <label>Administrator Password</label>
    <input type="password" name="password" required />
    <button type="submit">Sign In</button>
  </form>
</body></html>"""

    @application.post("/login")
    async def login_submit(request: Request, password: str = Form(...)) -> Response:
        origin = request.headers.get("origin")
        host = request.headers.get("host")
        if origin and host and urlparse(origin).netloc != host:
            return JSONResponse({"detail": "Cross-origin login rejected"}, status_code=403)

        client_ip = request.client.host if request.client else "unknown"
        now = time.time()
        fails, locked_until = failed_logins.get(client_ip, (0, 0.0))
        if now < locked_until:
            return JSONResponse({"detail": "Too many failed login attempts"}, status_code=429)

        stored_hash = os.getenv("DASHBOARD_ADMIN_PASSWORD_HASH", "").strip()
        if not stored_hash or not verify_password(password, stored_hash):
            fails += 1
            new_lock = now + _LOCKOUT_SECONDS if fails >= _MAX_LOGIN_FAILURES else 0.0
            failed_logins[client_ip] = (fails, new_lock)
            audit.record(
                trace_id="dashboard-login",
                agent_id="dashboard",
                event_type="governance_alert",
                action="login_failed",
                payload={"client_ip": client_ip, "attempts": fails},
                status="denied",
            )
            return JSONResponse({"detail": "Invalid credentials"}, status_code=401)

        failed_logins.pop(client_ip, None)
        cookie_val, csrf_tok = _sign_session("Ian Loe")
        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie(
            "ts_session",
            cookie_val,
            httponly=True,
            samesite="strict",
            secure=os.getenv("DASHBOARD_SECURE_COOKIE", "false").lower() == "true",
        )
        resp.set_cookie("ts_csrf", csrf_tok, httponly=False, samesite="strict")
        return resp

    @application.post("/control/pause-all")
    async def pause_all() -> dict[str, bool]:
        client = _get_redis()
        if client is not None:
            client.set(PAUSE_ALL_KEY, "1")
        audit.record(
            trace_id="control",
            agent_id="dashboard",
            event_type="decision",
            action="pause_all",
            payload={"paused_all": True},
        )
        return {"paused_all": True}

    @application.post("/control/resume-all")
    async def resume_all() -> dict[str, bool]:
        client = _get_redis()
        if client is not None:
            client.delete(PAUSE_ALL_KEY)
        audit.record(
            trace_id="control",
            agent_id="dashboard",
            event_type="decision",
            action="resume_all",
            payload={"paused_all": False},
        )
        return {"paused_all": False}

    @application.get("/api/overview")
    async def overview() -> dict[str, Any]:
        paused = False
        client = _get_redis()
        if client is not None:
            try:
                paused = client.get(PAUSE_ALL_KEY) in (b"1", "1")
            except Exception:
                paused = False

        approvals: list[dict[str, Any]] = []
        try:
            reviewer_tok = os.getenv("APPROVAL_REVIEWER_TOKEN", "")
            hdrs = {"Authorization": f"Bearer {reviewer_tok}"} if reviewer_tok else {}
            async with httpx.AsyncClient(timeout=3.0) as http:
                resp = await http.get(f"{cfg.approval_gateway_url}/approvals", headers=hdrs)
                if resp.status_code == 200:
                    approvals = resp.json().get("approvals", [])
        except Exception:
            approvals = []

        return {
            "practice": "Tactics Solutions",
            "timezone": cfg.timezone,
            "currency": cfg.default_currency,
            "gst_rate": cfg.gst_rate,
            "paused_all": paused,
            "agents": list(cfg.budgets.keys()),
            "approvals_pending": len([a for a in approvals if a.get("status") == "pending"]),
        }

    def _approval_headers() -> dict[str, str]:
        reviewer_tok = os.getenv("APPROVAL_REVIEWER_TOKEN", "")
        return {"Authorization": f"Bearer {reviewer_tok}"} if reviewer_tok else {}

    @application.get("/api/approvals")
    async def list_approvals(status: str | None = None) -> dict[str, Any]:
        params = {"status": status} if status else None
        if approval_http is not None:
            resp = await approval_http.get(
                "/approvals", params=params, headers=_approval_headers()
            )
        else:
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.get(
                    f"{cfg.approval_gateway_url}/approvals",
                    params=params,
                    headers=_approval_headers(),
                )
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
        data: dict[str, Any] = resp.json()
        return data

    @application.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, request: Request) -> dict[str, Any]:
        payload: dict[str, Any] = await request.json()
        # Only forward allow-listed decision fields; reviewer is derived server-side.
        body = {
            "decision": payload.get("decision"),
            "review_note": payload.get("review_note"),
            "edited_payload": payload.get("edited_payload"),
        }
        if approval_http is not None:
            resp = await approval_http.post(
                f"/approvals/{approval_id}/decide",
                json=body,
                headers=_approval_headers(),
            )
        else:
            async with httpx.AsyncClient(timeout=35.0) as http:
                resp = await http.post(
                    f"{cfg.approval_gateway_url}/approvals/{approval_id}/decide",
                    json=body,
                    headers=_approval_headers(),
                )
        if resp.status_code >= 400:
            raise HTTPException(status_code=resp.status_code, detail=resp.text[:300])
        data: dict[str, Any] = resp.json()
        return data

    @application.get("/api/tasks")
    async def list_tasks() -> dict[str, Any]:
        db_url = os.getenv("DATABASE_URL", "")
        if not db_url:
            return {"tasks": [], "count": 0}
        try:
            with psycopg.connect(db_url) as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT task_id, trace_id, source_agent, target_agent,
                           task_type, status, priority, error, created_at, updated_at
                    FROM tasks
                    ORDER BY created_at DESC
                    LIMIT 100
                    """
                )
                rows = cur.fetchall()
            items = [
                {
                    "task_id": str(r[0]),
                    "trace_id": r[1],
                    "source_agent": r[2],
                    "target_agent": r[3],
                    "task_type": r[4],
                    "status": r[5],
                    "priority": r[6],
                    "error": r[7],
                    "created_at": r[8].isoformat() if hasattr(r[8], "isoformat") else str(r[8]),
                    "updated_at": r[9].isoformat() if hasattr(r[9], "isoformat") else str(r[9]),
                }
                for r in rows
            ]
            return {"tasks": items, "count": len(items)}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to load tasks: {exc}") from exc

    @application.get("/api/audit")
    async def list_audit_events(limit: int = 100) -> dict[str, Any]:
        safe_limit = max(1, min(limit, 500))
        if isinstance(audit, InMemoryAuditLogger):
            events = list(reversed(audit.events[-safe_limit:]))
            return {"events": events, "count": len(events)}
        db_url = os.getenv("DATABASE_URL", "")
        if not db_url:
            return {"events": [], "count": 0}
        try:
            with psycopg.connect(db_url) as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, trace_id, agent_id, event_type, action, status,
                           payload, prev_hash, event_hash, created_at
                    FROM audit_events
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (safe_limit,),
                )
                rows = cur.fetchall()
            items = [
                {
                    "id": r[0],
                    "trace_id": r[1],
                    "agent_id": r[2],
                    "event_type": r[3],
                    "action": r[4],
                    "status": r[5],
                    "payload": r[6],
                    "prev_hash": r[7],
                    "event_hash": r[8],
                    "created_at": r[9].isoformat() if hasattr(r[9], "isoformat") else str(r[9]),
                }
                for r in rows
            ]
            return {"events": items, "count": len(items)}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to load audit log: {exc}") from exc

    @application.get("/", response_class=HTMLResponse)
    async def index() -> str:
        agent_rows = "".join(
            f"<tr><td>{name}</td><td>SGD {lim.daily_sgd_cap:.2f}</td>"
            f"<td>{lim.daily_token_cap:,}</td></tr>"
            for name, lim in cfg.budgets.items()
        )
        return f"""<!DOCTYPE html>
<html lang="en-GB">
<head>
  <meta charset="utf-8" />
  <title>TS-Office Control Centre</title>
  <style>
    body {{
      font-family: system-ui, -apple-system, sans-serif;
      margin: 2rem; background: #f8fafc; color: #0f172a;
    }}
    header {{
      display: flex; justify-content: space-between;
      align-items: center; margin-bottom: 1.5rem;
    }}
    .grid {{
      display: grid; gap: 1rem;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
    }}
    .card {{
      background: #fff; border: 1px solid #e2e8f0;
      border-radius: 8px; padding: 1rem 1.25rem;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    th, td {{ text-align: left; padding: 0.45rem; border-bottom: 1px solid #e2e8f0; }}
    button {{
      padding: 0.5rem 0.9rem; border-radius: 6px;
      border: 0; cursor: pointer; font-weight: 600;
    }}
    .danger {{ background: #dc2626; color: #fff; }}
    .ok {{ background: #0f766e; color: #fff; }}
  </style>
</head>
<body>
  <div style="margin-bottom: 1.5rem;">
    <img src="/static/ts-office-banner.jpg" alt="TS-Office Multi-Agent AI Back Office"
         style="width: 100%; max-height: 220px; object-fit: cover; border-radius: 10px;" />
  </div>
  <header>
    <div>
      <h1>TS-Office Control Centre</h1>
      <p>
        Tactics Solutions | Timezone: {cfg.timezone} |
        Currency: {cfg.default_currency} | GST: {int(cfg.gst_rate * 100)}%
      </p>
    </div>
    <div>
      <a href="/admin" style="margin-right: 0.75rem; font-weight: 600;">Admin Console</a>
      <button class="danger" onclick="postCtrl('/control/pause-all')">
        Pause All Agents
      </button>
      <button class="ok" onclick="postCtrl('/control/resume-all')">
        Resume All
      </button>
    </div>
  </header>
  <div class="grid">
    <section class="card" style="grid-column: 1 / -1;">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <h2>Approval Queue</h2>
        <button onclick="loadAll()">Refresh</button>
      </div>
      <div id="approval_msg" style="font-size:0.9rem; margin-bottom:0.5rem;"></div>
      <div id="approval_list">Loading approvals...</div>
    </section>
    <section class="card">
      <h2>Task Board</h2>
      <div id="task_list">Loading tasks...</div>
    </section>
    <section class="card">
      <h2>Agent Budgets &amp; Status</h2>
      <table>
        <thead><tr><th>Agent</th><th>Daily Cap</th><th>Token Cap</th></tr></thead>
        <tbody>{agent_rows}</tbody>
      </table>
    </section>
    <section class="card" style="grid-column: 1 / -1;">
      <h2>Audit Log Viewer</h2>
      <div id="audit_list">Loading audit events...</div>
    </section>
  </div>
  <script>
    function getCsrf() {{
      const m = document.cookie.match(/(?:^|; )ts_csrf=([^;]+)/);
      return m ? decodeURIComponent(m[1]) : '';
    }}
    async function postCtrl(url) {{
      await fetch(url, {{method:'POST', headers: {{'X-CSRF-Token': getCsrf()}}}});
      await loadAll();
    }}
    function el(tag, text, cls) {{
      const n = document.createElement(tag);
      if (text !== undefined && text !== null) n.textContent = String(text);
      if (cls) n.className = cls;
      return n;
    }}
    async function decide(approvalId, decision, textareaId, noteId) {{
      const msg = document.getElementById('approval_msg');
      msg.textContent = '';
      let editedPayload = null;
      if (decision === 'approved') {{
        const raw = document.getElementById(textareaId).value;
        try {{
          editedPayload = JSON.parse(raw);
        }} catch (e) {{
          msg.textContent = 'Invalid JSON in edited payload: ' + e.message;
          return;
        }}
      }}
      const note = document.getElementById(noteId).value || null;
      const res = await fetch('/api/approvals/' + encodeURIComponent(approvalId) + '/decide', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf()}},
        body: JSON.stringify({{
          decision: decision,
          review_note: note,
          edited_payload: editedPayload
        }})
      }});
      const txt = await res.text();
      msg.textContent = res.ok
        ? ('Updated approval ' + approvalId)
        : ('Error ' + res.status + ': ' + txt);
      await loadAll();
    }}
    async function loadApprovals() {{
      const box = document.getElementById('approval_list');
      box.textContent = '';
      const res = await fetch('/api/approvals');
      if (!res.ok) {{ box.textContent = 'Failed to load approvals (' + res.status + ').'; return; }}
      const data = await res.json();
      const items = data.approvals || [];
      if (!items.length) {{ box.textContent = 'No approvals found.'; return; }}
      items.forEach(a => {{
        const wrap = el('div', null, 'card');
        wrap.style.marginBottom = '0.75rem';
        const title = el('h3', a.summary + ' [' + a.status + ']');
        wrap.appendChild(title);
        const meta = el(
          'p',
          'ID: ' + a.approval_id + ' | Agent: ' + a.agent_id +
          ' | Action: ' + a.action_type + ' | Tool: ' + (a.mcp_tool || 'none (draft-only)')
        );
        meta.style.fontSize = '0.85rem';
        wrap.appendChild(meta);
        if (a.execution_error) {{
          const err = el('p', 'Execution error: ' + a.execution_error);
          err.style.color = '#dc2626';
          wrap.appendChild(err);
        }}
        const taId = 'payload-' + a.approval_id;
        const noteId = 'note-' + a.approval_id;
        const ta = document.createElement('textarea');
        ta.id = taId;
        ta.style.width = '100%';
        ta.style.minHeight = '110px';
        ta.style.fontFamily = 'ui-monospace, Menlo, monospace';
        const shown = a.final_payload || a.edited_payload || a.draft_payload || {{}};
        ta.value = JSON.stringify(shown, null, 2);
        ta.readOnly = a.status !== 'pending';
        if (
          a.status === 'pending' &&
          Array.isArray(shown.proposed_slots) &&
          shown.proposed_slots.length
        ) {{
          const slotBox = el('div', null);
          slotBox.style.marginBottom = '0.5rem';
          slotBox.appendChild(el('strong', 'Choose 1 SGT slot to book:'));
          shown.proposed_slots.forEach((slot, idx) => {{
            const lbl = document.createElement('label');
            lbl.style.display = 'block';
            lbl.style.fontWeight = 'normal';
            const radio = document.createElement('input');
            radio.type = 'radio';
            radio.name = 'slot-' + a.approval_id;
            radio.onchange = () => {{
              try {{
                const cur = JSON.parse(ta.value);
                cur.start = slot.start;
                cur.end = slot.end;
                ta.value = JSON.stringify(cur, null, 2);
              }} catch (_e) {{}}
            }};
            lbl.appendChild(radio);
            lbl.appendChild(document.createTextNode(' ' + slot.start + ' -> ' + slot.end));
            slotBox.appendChild(lbl);
          }});
          wrap.appendChild(slotBox);
        }}
        wrap.appendChild(ta);
        if (a.status === 'pending') {{
          const note = document.createElement('input');
          note.id = noteId;
          note.placeholder = 'Optional review note';
          note.style.marginTop = '0.4rem';
          note.style.width = '60%';
          wrap.appendChild(note);
          const btnBar = document.createElement('div');
          btnBar.style.marginTop = '0.5rem';
          const okBtn = el('button', a.mcp_tool ? 'Approve & Execute' : 'Approve Draft', 'ok');
          okBtn.style.marginRight = '0.5rem';
          okBtn.onclick = () => decide(a.approval_id, 'approved', taId, noteId);
          const rejBtn = el('button', 'Reject', 'danger');
          rejBtn.onclick = () => decide(a.approval_id, 'rejected', taId, noteId);
          btnBar.appendChild(okBtn);
          btnBar.appendChild(rejBtn);
          wrap.appendChild(btnBar);
        }}
        box.appendChild(wrap);
      }});
    }}
    async function loadTasks() {{
      const box = document.getElementById('task_list');
      box.textContent = '';
      const res = await fetch('/api/tasks');
      if (!res.ok) {{ box.textContent = 'Failed to load tasks.'; return; }}
      const data = await res.json();
      const rows = data.tasks || [];
      if (!rows.length) {{ box.textContent = 'No tasks recorded yet.'; return; }}
      const tbl = document.createElement('table');
      const head = document.createElement('tr');
      ['Target', 'Type', 'Status', 'Trace'].forEach(h => head.appendChild(el('th', h)));
      tbl.appendChild(head);
      rows.forEach(t => {{
        const tr = document.createElement('tr');
        [t.target_agent, t.task_type, t.status, t.trace_id].forEach(
          v => tr.appendChild(el('td', v))
        );
        tbl.appendChild(tr);
      }});
      box.appendChild(tbl);
    }}
    async function loadAudit() {{
      const box = document.getElementById('audit_list');
      box.textContent = '';
      const res = await fetch('/api/audit?limit=50');
      if (!res.ok) {{ box.textContent = 'Failed to load audit log.'; return; }}
      const data = await res.json();
      const rows = data.events || [];
      if (!rows.length) {{ box.textContent = 'No audit events recorded yet.'; return; }}
      const tbl = document.createElement('table');
      const head = document.createElement('tr');
      ['Time', 'Agent', 'Type', 'Action', 'Status', 'Trace'].forEach(
        h => head.appendChild(el('th', h))
      );
      tbl.appendChild(head);
      rows.forEach(e => {{
        const tr = document.createElement('tr');
        [e.created_at || '', e.agent_id, e.event_type, e.action, e.status, e.trace_id]
          .forEach(v => tr.appendChild(el('td', v)));
        tbl.appendChild(tr);
      }});
      box.appendChild(tbl);
    }}
    async function loadAll() {{
      await Promise.all([loadApprovals(), loadTasks(), loadAudit()]);
    }}
    loadAll();
  </script>
</body>
</html>"""

    @application.get("/admin", response_class=HTMLResponse)
    async def admin_console() -> Response:
        enabled = (
            admin_enabled
            if admin_enabled is not None
            else os.getenv("ADMIN_ENABLED", "false").lower() == "true"
        )
        if not enabled:
            return JSONResponse(
                {"detail": "Admin console is disabled; set ADMIN_ENABLED=true to enable"},
                status_code=403,
            )
        return HTMLResponse("""<!DOCTYPE html>
<html lang="en-GB">
<head>
  <meta charset="utf-8" />
  <title>TS-Office Administrative Console</title>
  <style>
    body {
      font-family: system-ui, -apple-system, sans-serif;
      margin: 2rem; background: #f8fafc; color: #0f172a;
    }
    header {
      display: flex; justify-content: space-between;
      align-items: center; margin-bottom: 1.5rem;
    }
    .card {
      background: #fff; border: 1px solid #e2e8f0;
      border-radius: 8px; padding: 1.25rem; margin-bottom: 1.5rem;
    }
    .grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; }
    label { display: block; font-size: 0.85rem; font-weight: 600; margin-top: 0.6rem; }
    input, select, textarea {
      width: 100%; padding: 0.5rem; border: 1px solid #cbd5e1;
      border-radius: 6px; box-sizing: border-box; font-family: inherit;
    }
    textarea { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; min-height: 360px; }
    button {
      padding: 0.55rem 1rem; border-radius: 6px; border: 0; cursor: pointer;
      font-weight: 600; background: #0f766e; color: #fff; margin-top: 0.8rem;
    }
    .md-preview {
      border: 1px solid #e2e8f0; border-radius: 6px; padding: 1rem;
      background: #ffffff; min-height: 360px; overflow-y: auto; line-height: 1.55;
    }
    .status-msg { font-size: 0.9rem; color: #0f766e; margin-left: 0.75rem; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>TS-Office Administrative Console</h1>
      <p>Configure allow-listed endpoints, models, and edit Markdown skills/charters.</p>
    </div>
    <a href="/">Back to Control Centre</a>
  </header>

  <section class="card">
    <h2>LLM Providers, Allow-Listed Base URLs &amp; Models</h2>
    <div class="grid-2">
      <div>
        <h3>Operational Agents (0-8, 10)</h3>
        <label>Provider</label>
        <select id="llm_provider">
          <option value="openrouter">OpenRouter</option>
          <option value="anthropic">Anthropic</option>
          <option value="openai">OpenAI</option>
          <option value="agnes-ai">Agnes-AI</option>
          <option value="deepseek">DeepSeek</option>
          <option value="custom">Custom (Local Model)</option>
          <option value="mock">Mock</option>
        </select>
        <label>Base URL (allow-listed https:// or local host for Custom)</label>
        <input id="llm_base_url" placeholder="https://openrouter.ai/api/v1" />
        <label>Model</label>
        <input id="llm_model" />
        <p id="llm_key_status" style="font-size:0.85rem;"></p>
      </div>
      <div>
        <h3>Independent Governance Agent (9)</h3>
        <label>Provider</label>
        <select id="gov_provider">
          <option value="openai">OpenAI</option>
          <option value="openrouter">OpenRouter</option>
          <option value="anthropic">Anthropic</option>
          <option value="agnes-ai">Agnes-AI</option>
          <option value="deepseek">DeepSeek</option>
          <option value="custom">Custom (Local Model)</option>
          <option value="mock">Mock</option>
        </select>
        <label>Base URL (allow-listed https:// or local host for Custom)</label>
        <input id="gov_base_url" placeholder="https://api.openai.com/v1" />
        <label>Model</label>
        <input id="gov_model" />
        <p id="gov_key_status" style="font-size:0.85rem;"></p>
      </div>
    </div>
    <button onclick="saveLLM()">Save LLM Configuration</button>
    <span id="llm_status" class="status-msg"></span>
  </section>

  <section class="card">
    <h2>Email Server (IONOS IMAP &amp; SMTP)</h2>
    <div class="grid-2">
      <div>
        <label>Backend Mode</label>
        <select id="email_backend">
          <option value="imap_smtp">imap_smtp (Live IONOS)</option>
          <option value="mock">mock (Test Mailbox)</option>
        </select>
        <label>IMAP Host (allow-listed)</label>
        <input id="imap_host" placeholder="imap.ionos.com" />
        <label>IMAP Port (SSL)</label>
        <input id="imap_port" type="number" />
        <label>SMTP Host (allow-listed)</label>
        <input id="smtp_host" placeholder="smtp.ionos.com" />
        <label>SMTP Port (STARTTLS)</label>
        <input id="smtp_port" type="number" />
      </div>
      <div>
        <label>Email Username</label>
        <input id="email_username" placeholder="enquiries@tacticssolutions.sg" />
        <label>From Name</label>
        <input id="email_from_name" />
        <label>From Address</label>
        <input id="email_from_address" />
        <p id="email_pass_status" style="font-size:0.85rem;"></p>
      </div>
    </div>
    <button onclick="saveEmail()">Save Email Configuration</button>
    <span id="email_status" class="status-msg"></span>
  </section>

  <section class="card">
    <h2>Skills &amp; Agent Charters (Markdown Editor &amp; Formatted Preview)</h2>
    <label>Select Skill / Charter (.md)</label>
    <select id="skill_select" onchange="loadSkill()"></select>
    <div class="grid-2" style="margin-top: 0.75rem;">
      <div>
        <label>Markdown Source</label>
        <textarea id="skill_editor" oninput="previewSkill()"></textarea>
        <button onclick="saveSkill()">Save Markdown</button>
        <span id="skill_status" class="status-msg"></span>
      </div>
      <div>
        <label>Formatted Markdown View</label>
        <div id="skill_preview" class="md-preview"></div>
      </div>
    </div>
  </section>

  <script>
    function getCsrf() {
      const m = document.cookie.match(/(?:^|; )ts_csrf=([^;]+)/);
      return m ? decodeURIComponent(m[1]) : '';
    }
    async function init() {
      const cfg = await (await fetch('/api/admin/llm-config')).json();
      document.getElementById('llm_provider').value = cfg.llm_provider;
      document.getElementById('llm_base_url').value = cfg.llm_base_url || '';
      document.getElementById('llm_model').value = cfg.llm_model;
      document.getElementById('llm_key_status').textContent =
        'API Key configured in secrets: ' + (cfg.llm_api_key_configured ? 'Yes' : 'No');
      document.getElementById('gov_provider').value = cfg.governance_llm_provider;
      document.getElementById('gov_base_url').value = cfg.governance_llm_base_url || '';
      document.getElementById('gov_model').value = cfg.governance_llm_model;
      const govKeyOk = cfg.governance_api_key_configured ? 'Yes' : 'No';
      document.getElementById('gov_key_status').textContent =
        'Governance Key configured in secrets: ' + govKeyOk;

      const em = await (await fetch('/api/admin/email-config')).json();
      document.getElementById('email_backend').value = em.email_backend;
      document.getElementById('imap_host').value = em.imap_host;
      document.getElementById('imap_port').value = em.imap_port;
      document.getElementById('smtp_host').value = em.smtp_host;
      document.getElementById('smtp_port').value = em.smtp_port;
      document.getElementById('email_username').value = em.email_username || '';
      document.getElementById('email_from_name').value = em.email_from_name || '';
      document.getElementById('email_from_address').value = em.email_from_address || '';
      document.getElementById('email_pass_status').textContent =
        'Email password configured in secrets: ' + (em.email_password_configured ? 'Yes' : 'No');

      const sk = await (await fetch('/api/admin/skills')).json();
      const sel = document.getElementById('skill_select');
      sk.skills.forEach(name => {
        const opt = document.createElement('option');
        opt.value = name; opt.textContent = name;
        sel.appendChild(opt);
      });
      if (sk.skills.length) await loadSkill();
    }
    async function saveLLM() {
      const payload = {
        llm_provider: document.getElementById('llm_provider').value,
        llm_base_url: document.getElementById('llm_base_url').value,
        llm_model: document.getElementById('llm_model').value,
        governance_llm_provider: document.getElementById('gov_provider').value,
        governance_llm_base_url: document.getElementById('gov_base_url').value,
        governance_llm_model: document.getElementById('gov_model').value,
      };
      const res = await fetch('/api/admin/llm-config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf()},
        body: JSON.stringify(payload)
      });
      document.getElementById('llm_status').textContent = res.ok ? 'Saved.' : 'Error saving.';
    }
    async function saveEmail() {
      const payload = {
        email_backend: document.getElementById('email_backend').value,
        imap_host: document.getElementById('imap_host').value,
        imap_port: Number(document.getElementById('imap_port').value || 993),
        smtp_host: document.getElementById('smtp_host').value,
        smtp_port: Number(document.getElementById('smtp_port').value || 587),
        smtp_use_starttls: true,
        email_username: document.getElementById('email_username').value,
        email_from_name: document.getElementById('email_from_name').value,
        email_from_address: document.getElementById('email_from_address').value,
      };
      const res = await fetch('/api/admin/email-config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf()},
        body: JSON.stringify(payload)
      });
      document.getElementById('email_status').textContent = res.ok ? 'Saved.' : 'Error saving.';
    }
    async function loadSkill() {
      const name = document.getElementById('skill_select').value;
      const data = await (await fetch('/api/admin/skills/' + encodeURIComponent(name))).json();
      document.getElementById('skill_editor').value = data.content;
      document.getElementById('skill_preview').innerHTML = data.rendered_html;
    }
    async function previewSkill() {
      const content = document.getElementById('skill_editor').value;
      const data = await (await fetch('/api/admin/markdown/render', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf()},
        body: JSON.stringify({content})
      })).json();
      document.getElementById('skill_preview').innerHTML = data.rendered_html;
    }
    async function saveSkill() {
      const name = document.getElementById('skill_select').value;
      const content = document.getElementById('skill_editor').value;
      const res = await fetch('/api/admin/skills/' + encodeURIComponent(name), {
        method: 'PUT',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf()},
        body: JSON.stringify({content})
      });
      const data = await res.json();
      document.getElementById('skill_preview').innerHTML = data.rendered_html;
      document.getElementById('skill_status').textContent = res.ok ? 'Saved.' : 'Error saving.';
    }
    init();
  </script>
</body>
</html>""")

    return application


app = create_app()
