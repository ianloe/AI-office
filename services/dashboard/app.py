"""Web Dashboard skeleton: task board, approval queue, agent status, cost, audit log."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import redis
from fastapi import FastAPI, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from services.dashboard.admin import create_admin_router
from ts_agent_core.budgets import PAUSE_ALL_KEY
from ts_agent_core.config import Settings, get_settings
from ts_agent_core.logging import configure_logging

configure_logging("dashboard")


def create_app(
    settings: Settings | None = None,
    redis_client: redis.Redis[Any] | None = None,
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
    env_file: Path | None = None,
) -> FastAPI:
    """Create the Dashboard FastAPI application."""
    cfg = settings or get_settings()
    r_client = redis_client

    application = FastAPI(title="TS-Office Dashboard", version="0.1.0")
    assets_dir = Path("docs/assets").resolve()
    if assets_dir.exists():
        application.mount("/static", StaticFiles(directory=str(assets_dir)), name="static")
    application.include_router(
        create_admin_router(config_dir=config_dir, skills_dir=skills_dir, env_file=env_file)
    )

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

    @application.post("/control/pause-all")
    async def pause_all() -> dict[str, bool]:
        client = _get_redis()
        if client is not None:
            client.set(PAUSE_ALL_KEY, "1")
        return {"paused_all": True}

    @application.post("/control/resume-all")
    async def resume_all() -> dict[str, bool]:
        client = _get_redis()
        if client is not None:
            client.delete(PAUSE_ALL_KEY)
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
            async with httpx.AsyncClient(timeout=3.0) as http:
                resp = await http.get(f"{cfg.approval_gateway_url}/approvals")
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
      <button class="danger" onclick="fetch('/control/pause-all', {{method:'POST'}})">
        Pause All Agents
      </button>
      <button class="ok" onclick="fetch('/control/resume-all', {{method:'POST'}})">
        Resume All
      </button>
    </div>
  </header>
  <div class="grid">
    <section class="card">
      <h2>Approval Queue</h2>
      <p>Pending approvals from <code>approval-gateway</code> appear here for Ian Loe.</p>
    </section>
    <section class="card">
      <h2>Task Board</h2>
      <p>Active inter-agent tasks routed via Redis Streams.</p>
    </section>
    <section class="card">
      <h2>Agent Budgets &amp; Status</h2>
      <table>
        <thead><tr><th>Agent</th><th>Daily Cap</th><th>Token Cap</th></tr></thead>
        <tbody>{agent_rows}</tbody>
      </table>
    </section>
    <section class="card">
      <h2>Audit Log Viewer</h2>
      <p>Immutable hash-chained events recorded in PostgreSQL.</p>
    </section>
  </div>
</body>
</html>"""

    @application.get("/admin", response_class=HTMLResponse)
    async def admin_console() -> str:
        return """<!DOCTYPE html>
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
    .md-preview h1, .md-preview h2, .md-preview h3 {
      border-bottom: 1px solid #e2e8f0; padding-bottom: 0.25rem;
    }
    .md-preview table { border-collapse: collapse; width: 100%; margin: 0.75rem 0; }
    .md-preview th, .md-preview td {
      border: 1px solid #cbd5e1; padding: 0.4rem 0.6rem; text-align: left;
    }
    .md-preview code { background: #f1f5f9; padding: 0.15rem 0.35rem; border-radius: 4px; }
    .md-preview pre {
      background: #0f172a; color: #f8fafc;
      padding: 0.75rem; border-radius: 6px; overflow-x: auto;
    }
    .status-msg { font-size: 0.9rem; color: #0f766e; margin-left: 0.75rem; }
  </style>
</head>
<body>
  <div style="margin-bottom: 1.5rem;">
    <img src="/static/ts-office-banner.jpg" alt="TS-Office Multi-Agent AI Back Office"
         style="width: 100%; max-height: 220px; object-fit: cover; border-radius: 10px;" />
  </div>
  <header>
    <div>
      <h1>TS-Office Administrative Console</h1>
      <p>Configure LLM endpoints, API keys, models, and edit Markdown skills/charters.</p>
    </div>
    <a href="/">Back to Control Centre</a>
  </header>

  <section class="card">
    <h2>LLM Providers, Base URLs, Models &amp; API Keys</h2>
    <div class="grid-2">
      <div>
        <h3>Operational Agents (0-8, 10)</h3>
        <label>Provider</label>
        <select id="llm_provider">
          <option value="anthropic">anthropic</option>
          <option value="openai">openai</option>
          <option value="mock">mock</option>
        </select>
        <label>Base URL (optional override)</label>
        <input id="llm_base_url" placeholder="https://api.anthropic.com" />
        <label>Model</label>
        <input id="llm_model" />
        <label>API Key (leave masked to keep existing)</label>
        <input id="llm_api_key" type="password" />
      </div>
      <div>
        <h3>Independent Governance Agent (9)</h3>
        <label>Provider</label>
        <select id="gov_provider">
          <option value="openai">openai</option>
          <option value="anthropic">anthropic</option>
          <option value="mock">mock</option>
        </select>
        <label>Base URL (optional override)</label>
        <input id="gov_base_url" placeholder="https://api.openai.com/v1" />
        <label>Model</label>
        <input id="gov_model" />
        <label>Governance API Key (leave masked to keep existing)</label>
        <input id="gov_api_key" type="password" />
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
        <label>IMAP Host</label>
        <input id="imap_host" placeholder="imap.ionos.com" />
        <label>IMAP Port (SSL)</label>
        <input id="imap_port" type="number" />
        <label>SMTP Host</label>
        <input id="smtp_host" placeholder="smtp.ionos.com" />
        <label>SMTP Port (STARTTLS)</label>
        <input id="smtp_port" type="number" />
      </div>
      <div>
        <label>Email Username</label>
        <input id="email_username" placeholder="enquiries@tacticssolutions.sg" />
        <label>Email Password (leave masked to keep existing)</label>
        <input id="email_password" type="password" />
        <label>From Name</label>
        <input id="email_from_name" />
        <label>From Address</label>
        <input id="email_from_address" />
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
    async function init() {
      const cfg = await (await fetch('/api/admin/llm-config')).json();
      document.getElementById('llm_provider').value = cfg.llm_provider;
      document.getElementById('llm_base_url').value = cfg.llm_base_url || '';
      document.getElementById('llm_model').value = cfg.llm_model;
      document.getElementById('llm_api_key').value = cfg.llm_api_key_masked || '';
      document.getElementById('gov_provider').value = cfg.governance_llm_provider;
      document.getElementById('gov_base_url').value = cfg.governance_llm_base_url || '';
      document.getElementById('gov_model').value = cfg.governance_llm_model;
      document.getElementById('gov_api_key').value = cfg.governance_api_key_masked || '';

      const em = await (await fetch('/api/admin/email-config')).json();
      document.getElementById('email_backend').value = em.email_backend;
      document.getElementById('imap_host').value = em.imap_host;
      document.getElementById('imap_port').value = em.imap_port;
      document.getElementById('smtp_host').value = em.smtp_host;
      document.getElementById('smtp_port').value = em.smtp_port;
      document.getElementById('email_username').value = em.email_username || '';
      document.getElementById('email_password').value = em.email_password_masked || '';
      document.getElementById('email_from_name').value = em.email_from_name || '';
      document.getElementById('email_from_address').value = em.email_from_address || '';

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
        llm_api_key: document.getElementById('llm_api_key').value,
        governance_llm_provider: document.getElementById('gov_provider').value,
        governance_llm_base_url: document.getElementById('gov_base_url').value,
        governance_llm_model: document.getElementById('gov_model').value,
        governance_api_key: document.getElementById('gov_api_key').value,
      };
      const res = await fetch('/api/admin/llm-config', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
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
        email_password: document.getElementById('email_password').value,
        email_from_name: document.getElementById('email_from_name').value,
        email_from_address: document.getElementById('email_from_address').value,
      };
      const res = await fetch('/api/admin/email-config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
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
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({content})
      })).json();
      document.getElementById('skill_preview').innerHTML = data.rendered_html;
    }
    async function saveSkill() {
      const name = document.getElementById('skill_select').value;
      const content = document.getElementById('skill_editor').value;
      const res = await fetch('/api/admin/skills/' + encodeURIComponent(name), {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({content})
      });
      const data = await res.json();
      document.getElementById('skill_preview').innerHTML = data.rendered_html;
      document.getElementById('skill_status').textContent = res.ok ? 'Saved.' : 'Error saving.';
    }
    init();
  </script>
</body>
</html>"""

    return application


app = create_app()
