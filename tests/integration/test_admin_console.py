"""Integration tests for the Administrative Console (LLM config + Markdown skills editor)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from services.dashboard.app import create_app
from tests.unit.test_budgets_and_bus import FakeRedis


def test_admin_console_llm_config_and_markdown_skills(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "settings.yaml").write_text(
        "practice:\n  timezone: Asia/Singapore\nllm:\n  default_provider: anthropic\n",
        encoding="utf-8",
    )
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "01_enquiry.md").write_text(
        "# Enquiry Agent\n\n| Key | Value |\n|---|---|\n| Level | L0 |\n",
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_API_KEY=sk-ant-old-key-1234\n", encoding="utf-8")

    app = create_app(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        config_dir=cfg_dir,
        skills_dir=skills_dir,
        env_file=env_file,
    )
    client = TestClient(app)

    assert client.get("/admin").status_code == 200

    # Update LLM URL, model, and API keys
    upd = client.post(
        "/api/admin/llm-config",
        json={
            "llm_provider": "openai",
            "llm_model": "gpt-4.1",
            "llm_base_url": "https://proxy.example.sg/v1",
            "llm_api_key": "sk-new-operational-9999",
            "governance_llm_provider": "anthropic",
            "governance_llm_model": "claude-sonnet-4-6",
            "governance_llm_base_url": "https://api.anthropic.com",
            "governance_api_key": "sk-gov-secret-7777",
        },
    )
    assert upd.status_code == 200
    data = upd.json()["config"]
    assert data["llm_base_url"] == "https://proxy.example.sg/v1"
    assert data["llm_model"] == "gpt-4.1"
    assert "9999" in data["llm_api_key_masked"]
    assert "sk-new-operational-9999" not in data["llm_api_key_masked"]
    assert "OPENAI_API_KEY=sk-new-operational-9999" in env_file.read_text(encoding="utf-8")

    # Skills list & formatted Markdown rendering
    skills = client.get("/api/admin/skills").json()["skills"]
    assert skills == ["01_enquiry.md"]

    skill_doc = client.get("/api/admin/skills/01_enquiry.md").json()
    assert "<h1>Enquiry Agent</h1>" in skill_doc["rendered_html"]
    assert "<table>" in skill_doc["rendered_html"]

    # Edit skill & verify rendered HTML updates
    put_res = client.put(
        "/api/admin/skills/01_enquiry.md",
        json={"content": "## Updated Skill\n\n- British English only\n"},
    )
    assert put_res.status_code == 200
    assert "<h2>Updated Skill</h2>" in put_res.json()["rendered_html"]
    assert "<li>British English only</li>" in put_res.json()["rendered_html"]

    # Path traversal blocked
    bad_res = client.get("/api/admin/skills/..%2Fsettings.yaml")
    assert bad_res.status_code in (400, 404)
