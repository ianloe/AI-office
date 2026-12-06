"""Administrative Console API: allow-listed config, status-only secrets, and Markdown."""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import markdown
import nh3
import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ts_agent_core.audit import AuditLogger, InMemoryAuditLogger
from ts_agent_core.config import get_settings
from ts_agent_core.llm import SUPPORTED_LLM_PROVIDERS

DEFAULT_ALLOWED_LLM_HOSTS = frozenset(
    {
        "api.anthropic.com",
        "api.openai.com",
        "openrouter.ai",
        "api.deepseek.com",
        "api.agnes-ai.com",
    }
)
DEFAULT_ALLOWED_LOCAL_LLM_HOSTS = frozenset(
    {"localhost", "127.0.0.1", "host.docker.internal", "ollama", "vllm"}
)
DEFAULT_ALLOWED_EMAIL_HOSTS = frozenset({"imap.ionos.com", "smtp.ionos.com"})


def _reject_control_chars(value: str, field_name: str) -> str:
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise HTTPException(
            status_code=400,
            detail=f"Control characters or newlines are not permitted in '{field_name}'",
        )
    return value


def _validate_base_url(
    url: str,
    field_name: str,
    allowed_hosts: frozenset[str],
    *,
    allow_local_http: bool = False,
) -> str:
    cleaned = _reject_control_chars(url.strip(), field_name)
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise HTTPException(status_code=400, detail=f"'{field_name}' must be a valid URL")

    if allow_local_http and hostname in DEFAULT_ALLOWED_LOCAL_LLM_HOSTS:
        if parsed.scheme not in ("http", "https"):
            raise HTTPException(
                status_code=400, detail=f"'{field_name}' must use http:// or https://"
            )
        return cleaned

    if parsed.scheme != "https":
        raise HTTPException(status_code=400, detail=f"'{field_name}' must use https://")
    if hostname not in allowed_hosts:
        raise HTTPException(
            status_code=400,
            detail=f"Host '{hostname}' is not in the allow-list for '{field_name}'",
        )
    return cleaned


def _validate_host(host: str, field_name: str, allowed_hosts: frozenset[str]) -> str:
    cleaned = _reject_control_chars(host.strip(), field_name).lower()
    if cleaned not in allowed_hosts:
        raise HTTPException(
            status_code=400,
            detail=f"Host '{cleaned}' is not in the allow-list for '{field_name}'",
        )
    return cleaned


def render_markdown_html(raw_md: str) -> str:
    """Render Markdown and sanitise with nh3 allow-list to block XSS (javascript:, onerror)."""
    escaped = html.escape(raw_md)
    raw_html = markdown.markdown(
        escaped,
        extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
    )
    return nh3.clean(
        raw_html,
        tags={
            "h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr",
            "strong", "em", "code", "pre", "blockquote",
            "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td", "a",
        },
        attributes={"a": {"href", "title"}},
        url_schemes={"http", "https", "mailto"},
    )


class LLMConfigUpdate(BaseModel):
    """Non-secret LLM endpoint and model configuration (secrets stay in env/Docker secrets)."""

    llm_provider: str
    llm_model: str
    llm_base_url: str = ""
    governance_llm_provider: str
    governance_llm_model: str
    governance_llm_base_url: str = ""


class SkillUpdateRequest(BaseModel):
    """Payload to save an edited Markdown skill or agent charter."""

    content: str


class MarkdownPreviewRequest(BaseModel):
    """Payload for live Markdown-to-HTML preview."""

    content: str


class EmailConfigUpdate(BaseModel):
    """Non-secret IONOS IMAP/SMTP configuration (passwords stay in env/Docker secrets)."""

    email_backend: str = "imap_smtp"
    imap_host: str = "imap.ionos.com"
    imap_port: int = 993
    smtp_host: str = "smtp.ionos.com"
    smtp_port: int = 587
    smtp_use_starttls: bool = True
    email_username: str = ""
    email_from_name: str = "Ian Loe (Tactics Solutions)"
    email_from_address: str = ""


def create_admin_router(
    *,
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
    audit_logger: AuditLogger | InMemoryAuditLogger | None = None,
    admin_enabled: bool | None = None,
) -> APIRouter:
    """Create the Admin Console APIRouter (disabled by default unless ADMIN_ENABLED=true)."""
    cfg_dir = (config_dir or Path(os.getenv("TS_CONFIG_DIR", "config"))).resolve()
    sk_dir = (skills_dir or Path(os.getenv("TS_SKILLS_DIR", "docs/agents"))).resolve()
    audit = audit_logger or InMemoryAuditLogger()

    router = APIRouter(prefix="/api/admin", tags=["admin"])

    def _assert_admin_enabled() -> None:
        enabled = (
            admin_enabled
            if admin_enabled is not None
            else os.getenv("ADMIN_ENABLED", "false").lower() == "true"
        )
        if not enabled:
            raise HTTPException(
                status_code=403,
                detail="Admin console is disabled; set ADMIN_ENABLED=true to enable",
            )

    def _safe_skill_path(skill_name: str) -> Path:
        if "/" in skill_name or "\\" in skill_name or ".." in skill_name:
            raise HTTPException(status_code=400, detail="Invalid skill filename")
        if not skill_name.endswith(".md"):
            raise HTTPException(status_code=400, detail="Skill file must end with .md")
        target = (sk_dir / skill_name).resolve()
        if target.parent != sk_dir:
            raise HTTPException(status_code=400, detail="Invalid skill path")
        return target

    @router.get("/llm-config")
    async def get_llm_config() -> dict[str, Any]:
        _assert_admin_enabled()
        cfg = get_settings(cfg_dir)
        op_key = (
            os.getenv("ANTHROPIC_API_KEY")
            or os.getenv("OPENROUTER_API_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("AGNES_AI_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("LLM_API_KEY")
            or ""
        )
        gov_key = os.getenv("GOVERNANCE_API_KEY") or ""
        return {
            "llm_provider": cfg.llm_provider,
            "llm_model": cfg.llm_model,
            "llm_base_url": cfg.llm_base_url,
            "llm_api_key_configured": bool(op_key),
            "governance_llm_provider": cfg.governance_llm_provider,
            "governance_llm_model": cfg.governance_llm_model,
            "governance_llm_base_url": cfg.governance_llm_base_url,
            "governance_api_key_configured": bool(gov_key),
        }

    @router.post("/llm-config")
    async def update_llm_config(body: LLMConfigUpdate) -> dict[str, Any]:
        _assert_admin_enabled()
        _reject_control_chars(body.llm_provider, "llm_provider")
        _reject_control_chars(body.llm_model, "llm_model")
        _reject_control_chars(body.governance_llm_provider, "governance_llm_provider")
        _reject_control_chars(body.governance_llm_model, "governance_llm_model")

        op_provider = body.llm_provider.lower().strip()
        gov_provider = body.governance_llm_provider.lower().strip()
        if op_provider not in SUPPORTED_LLM_PROVIDERS:
            raise HTTPException(status_code=400, detail=f"Unsupported provider '{op_provider}'")
        if gov_provider not in SUPPORTED_LLM_PROVIDERS:
            raise HTTPException(status_code=400, detail=f"Unsupported provider '{gov_provider}'")

        extra_llm = {
            h.strip().lower()
            for h in os.getenv("ALLOWED_LLM_HOSTS", "").split(",")
            if h.strip()
        }
        allowed_llm = DEFAULT_ALLOWED_LLM_HOSTS | extra_llm
        clean_base = _validate_base_url(
            body.llm_base_url,
            "llm_base_url",
            allowed_llm,
            allow_local_http=(op_provider == "custom"),
        )
        clean_gov_base = _validate_base_url(
            body.governance_llm_base_url,
            "governance_llm_base_url",
            allowed_llm,
            allow_local_http=(gov_provider == "custom"),
        )

        settings_path = cfg_dir / "settings.yaml"
        data: dict[str, Any] = {}
        if settings_path.exists():
            loaded = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded

        llm_section = data.setdefault("llm", {})
        llm_section["default_provider"] = body.llm_provider
        llm_section["default_model"] = body.llm_model
        llm_section["default_base_url"] = clean_base
        llm_section["governance_provider"] = body.governance_llm_provider
        llm_section["governance_model"] = body.governance_llm_model
        llm_section["governance_base_url"] = clean_gov_base
        settings_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

        os.environ["LLM_PROVIDER"] = body.llm_provider
        os.environ["LLM_MODEL"] = body.llm_model
        os.environ["LLM_BASE_URL"] = clean_base
        os.environ["GOVERNANCE_LLM_PROVIDER"] = body.governance_llm_provider
        os.environ["GOVERNANCE_LLM_MODEL"] = body.governance_llm_model
        os.environ["GOVERNANCE_LLM_BASE_URL"] = clean_gov_base
        get_settings.cache_clear()

        audit.record(
            trace_id="admin-config",
            agent_id="dashboard",
            event_type="decision",
            action="update_llm_config",
            payload={"llm_provider": body.llm_provider, "llm_model": body.llm_model},
        )
        return {"updated": True, "config": await get_llm_config()}

    @router.get("/skills")
    async def list_skills() -> dict[str, Any]:
        _assert_admin_enabled()
        if not sk_dir.exists():
            return {"skills": []}
        files = sorted(p.name for p in sk_dir.glob("*.md") if p.is_file())
        return {"skills": files}

    @router.get("/skills/{skill_name}")
    async def get_skill(skill_name: str) -> dict[str, Any]:
        _assert_admin_enabled()
        target = _safe_skill_path(skill_name)
        if not target.exists():
            raise HTTPException(status_code=404, detail="Skill file not found")
        raw = target.read_text(encoding="utf-8")
        return {
            "name": skill_name,
            "content": raw,
            "rendered_html": render_markdown_html(raw),
        }

    @router.put("/skills/{skill_name}")
    async def update_skill(skill_name: str, body: SkillUpdateRequest) -> dict[str, Any]:
        _assert_admin_enabled()
        target = _safe_skill_path(skill_name)
        sk_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(body.content, encoding="utf-8")
        audit.record(
            trace_id="admin-skill",
            agent_id="dashboard",
            event_type="decision",
            action="update_skill",
            payload={"skill_name": skill_name, "bytes": len(body.content)},
        )
        return {
            "saved": True,
            "name": skill_name,
            "rendered_html": render_markdown_html(body.content),
        }

    @router.post("/markdown/render")
    async def preview_markdown(body: MarkdownPreviewRequest) -> dict[str, str]:
        _assert_admin_enabled()
        return {"rendered_html": render_markdown_html(body.content)}

    @router.get("/email-config")
    async def get_email_config() -> dict[str, Any]:
        _assert_admin_enabled()
        return {
            "email_backend": os.getenv("EMAIL_BACKEND", "mock"),
            "imap_host": os.getenv("IMAP_HOST", "imap.ionos.com"),
            "imap_port": int(os.getenv("IMAP_PORT", "993")),
            "smtp_host": os.getenv("SMTP_HOST", "smtp.ionos.com"),
            "smtp_port": int(os.getenv("SMTP_PORT", "587")),
            "smtp_use_starttls": os.getenv("SMTP_USE_STARTTLS", "true").lower() == "true",
            "email_username": os.getenv("EMAIL_USERNAME", ""),
            "email_password_configured": bool(os.getenv("EMAIL_PASSWORD", "")),
            "email_from_name": os.getenv("EMAIL_FROM_NAME", "Ian Loe (Tactics Solutions)"),
            "email_from_address": os.getenv("EMAIL_FROM_ADDRESS", ""),
        }

    @router.post("/email-config")
    async def update_email_config(body: EmailConfigUpdate) -> dict[str, Any]:
        _assert_admin_enabled()
        extra_email = {
            h.strip().lower()
            for h in os.getenv("ALLOWED_EMAIL_HOSTS", "").split(",")
            if h.strip()
        }
        allowed_email = DEFAULT_ALLOWED_EMAIL_HOSTS | extra_email
        clean_imap = _validate_host(body.imap_host, "imap_host", allowed_email)
        clean_smtp = _validate_host(body.smtp_host, "smtp_host", allowed_email)
        clean_user = _reject_control_chars(body.email_username, "email_username")
        clean_name = _reject_control_chars(body.email_from_name, "email_from_name")
        clean_addr = _reject_control_chars(
            body.email_from_address or clean_user, "email_from_address"
        )
        clean_backend = _reject_control_chars(body.email_backend, "email_backend")

        os.environ["EMAIL_BACKEND"] = clean_backend
        os.environ["IMAP_HOST"] = clean_imap
        os.environ["IMAP_PORT"] = str(body.imap_port)
        os.environ["SMTP_HOST"] = clean_smtp
        os.environ["SMTP_PORT"] = str(body.smtp_port)
        os.environ["SMTP_USE_STARTTLS"] = "true" if body.smtp_use_starttls else "false"
        os.environ["EMAIL_USERNAME"] = clean_user
        os.environ["EMAIL_FROM_NAME"] = clean_name
        os.environ["EMAIL_FROM_ADDRESS"] = clean_addr

        audit.record(
            trace_id="admin-email",
            agent_id="dashboard",
            event_type="decision",
            action="update_email_config",
            payload={
                "email_backend": clean_backend,
                "imap_host": clean_imap,
                "smtp_host": clean_smtp,
            },
        )
        return {"updated": True, "config": await get_email_config()}

    return router
