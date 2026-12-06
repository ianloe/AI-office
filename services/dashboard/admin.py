"""Administrative Console API & Markdown renderer for LLM settings and Skills/Charters."""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any

import markdown
import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ts_agent_core.config import get_settings


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}...{value[-4:]}"


def _is_masked(value: str) -> bool:
    return value == "****" or "..." in value


def render_markdown_html(raw_md: str) -> str:
    """Render Markdown safely to formatted HTML supporting tables, lists, and code blocks."""
    escaped = html.escape(raw_md)
    return markdown.markdown(
        escaped,
        extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
    )


class LLMConfigUpdate(BaseModel):
    """Payload to update operational and governance LLM URLs, models, and API keys."""

    llm_provider: str
    llm_model: str
    llm_base_url: str = ""
    llm_api_key: str = ""
    governance_llm_provider: str
    governance_llm_model: str
    governance_llm_base_url: str = ""
    governance_api_key: str = ""


class SkillUpdateRequest(BaseModel):
    """Payload to save an edited Markdown skill or agent charter."""

    content: str


class MarkdownPreviewRequest(BaseModel):
    """Payload for live Markdown-to-HTML preview."""

    content: str


class EmailConfigUpdate(BaseModel):
    """Payload to update IONOS IMAP and SMTP email connector settings."""

    email_backend: str = "imap_smtp"
    imap_host: str = "imap.ionos.com"
    imap_port: int = 993
    smtp_host: str = "smtp.ionos.com"
    smtp_port: int = 587
    smtp_use_starttls: bool = True
    email_username: str = ""
    email_password: str = ""
    email_from_name: str = "Ian Loe (Tactics Solutions)"
    email_from_address: str = ""


def _update_env_file(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append key=value pairs in .env without clobbering unrelated keys."""
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    seen: set[str] = set()
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key, _ = line.split("=", 1)
        key = key.strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            new_lines.append(line)

    for key, val in updates.items():
        if key not in seen:
            new_lines.append(f"{key}={val}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def create_admin_router(
    *,
    config_dir: Path | None = None,
    skills_dir: Path | None = None,
    env_file: Path | None = None,
) -> APIRouter:
    """Create the Admin Console APIRouter."""
    cfg_dir = (config_dir or Path(os.getenv("TS_CONFIG_DIR", "config"))).resolve()
    sk_dir = (skills_dir or Path(os.getenv("TS_SKILLS_DIR", "docs/agents"))).resolve()
    env_path = (env_file or Path(os.getenv("TS_ENV_FILE", ".env"))).resolve()

    router = APIRouter(prefix="/api/admin", tags=["admin"])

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
        cfg = get_settings(cfg_dir)
        op_key: str = os.getenv("ANTHROPIC_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        gov_key: str = os.getenv("GOVERNANCE_API_KEY") or ""
        return {
            "llm_provider": cfg.llm_provider,
            "llm_model": cfg.llm_model,
            "llm_base_url": cfg.llm_base_url,
            "llm_api_key_masked": _mask_secret(op_key),
            "governance_llm_provider": cfg.governance_llm_provider,
            "governance_llm_model": cfg.governance_llm_model,
            "governance_llm_base_url": cfg.governance_llm_base_url,
            "governance_api_key_masked": _mask_secret(gov_key),
        }

    @router.post("/llm-config")
    async def update_llm_config(body: LLMConfigUpdate) -> dict[str, Any]:
        settings_path = cfg_dir / "settings.yaml"
        data: dict[str, Any] = {}
        if settings_path.exists():
            loaded = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded

        llm_section = data.setdefault("llm", {})
        llm_section["default_provider"] = body.llm_provider
        llm_section["default_model"] = body.llm_model
        llm_section["default_base_url"] = body.llm_base_url
        llm_section["governance_provider"] = body.governance_llm_provider
        llm_section["governance_model"] = body.governance_llm_model
        llm_section["governance_base_url"] = body.governance_llm_base_url
        settings_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

        env_updates: dict[str, str] = {
            "LLM_PROVIDER": body.llm_provider,
            "LLM_MODEL": body.llm_model,
            "LLM_BASE_URL": body.llm_base_url,
            "GOVERNANCE_LLM_PROVIDER": body.governance_llm_provider,
            "GOVERNANCE_LLM_MODEL": body.governance_llm_model,
            "GOVERNANCE_LLM_BASE_URL": body.governance_llm_base_url,
        }
        os.environ["LLM_PROVIDER"] = body.llm_provider
        os.environ["LLM_MODEL"] = body.llm_model
        os.environ["LLM_BASE_URL"] = body.llm_base_url
        os.environ["GOVERNANCE_LLM_PROVIDER"] = body.governance_llm_provider
        os.environ["GOVERNANCE_LLM_MODEL"] = body.governance_llm_model
        os.environ["GOVERNANCE_LLM_BASE_URL"] = body.governance_llm_base_url

        if body.llm_api_key and not _is_masked(body.llm_api_key):
            key_var = (
                "OPENAI_API_KEY" if body.llm_provider.lower() == "openai" else "ANTHROPIC_API_KEY"
            )
            env_updates[key_var] = body.llm_api_key
            os.environ[key_var] = body.llm_api_key

        if body.governance_api_key and not _is_masked(body.governance_api_key):
            env_updates["GOVERNANCE_API_KEY"] = body.governance_api_key
            os.environ["GOVERNANCE_API_KEY"] = body.governance_api_key

        _update_env_file(env_path, env_updates)
        get_settings.cache_clear()
        return {"updated": True, "config": await get_llm_config()}

    @router.get("/skills")
    async def list_skills() -> dict[str, Any]:
        if not sk_dir.exists():
            return {"skills": []}
        files = sorted(p.name for p in sk_dir.glob("*.md") if p.is_file())
        return {"skills": files}

    @router.get("/skills/{skill_name}")
    async def get_skill(skill_name: str) -> dict[str, Any]:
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
        target = _safe_skill_path(skill_name)
        sk_dir.mkdir(parents=True, exist_ok=True)
        target.write_text(body.content, encoding="utf-8")
        return {
            "saved": True,
            "name": skill_name,
            "rendered_html": render_markdown_html(body.content),
        }

    @router.post("/markdown/render")
    async def preview_markdown(body: MarkdownPreviewRequest) -> dict[str, str]:
        return {"rendered_html": render_markdown_html(body.content)}

    @router.get("/email-config")
    async def get_email_config() -> dict[str, Any]:
        return {
            "email_backend": os.getenv("EMAIL_BACKEND", "mock"),
            "imap_host": os.getenv("IMAP_HOST", "imap.ionos.com"),
            "imap_port": int(os.getenv("IMAP_PORT", "993")),
            "smtp_host": os.getenv("SMTP_HOST", "smtp.ionos.com"),
            "smtp_port": int(os.getenv("SMTP_PORT", "587")),
            "smtp_use_starttls": os.getenv("SMTP_USE_STARTTLS", "true").lower() == "true",
            "email_username": os.getenv("EMAIL_USERNAME", ""),
            "email_password_masked": _mask_secret(os.getenv("EMAIL_PASSWORD", "")),
            "email_from_name": os.getenv("EMAIL_FROM_NAME", "Ian Loe (Tactics Solutions)"),
            "email_from_address": os.getenv("EMAIL_FROM_ADDRESS", ""),
        }

    @router.post("/email-config")
    async def update_email_config(body: EmailConfigUpdate) -> dict[str, Any]:
        updates: dict[str, str] = {
            "EMAIL_BACKEND": body.email_backend,
            "IMAP_HOST": body.imap_host,
            "IMAP_PORT": str(body.imap_port),
            "SMTP_HOST": body.smtp_host,
            "SMTP_PORT": str(body.smtp_port),
            "SMTP_USE_STARTTLS": "true" if body.smtp_use_starttls else "false",
            "EMAIL_USERNAME": body.email_username,
            "EMAIL_FROM_NAME": f'"{body.email_from_name}"',
            "EMAIL_FROM_ADDRESS": body.email_from_address or body.email_username,
        }
        for k, v in updates.items():
            os.environ[k] = v.strip('"')
        if body.email_password and not _is_masked(body.email_password):
            updates["EMAIL_PASSWORD"] = body.email_password
            os.environ["EMAIL_PASSWORD"] = body.email_password

        _update_env_file(env_path, updates)
        return {"updated": True, "config": await get_email_config()}

    return router
