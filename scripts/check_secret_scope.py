"""Verify that docker-compose.yml enforces least-privilege per-service secret scoping."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml

FORBIDDEN_FOR_OPERATIONAL_AGENTS = frozenset(
    {
        "GOVERNANCE_API_KEY",
        "EMAIL_PASSWORD",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REFRESH_TOKEN",
        "CRM_API_KEY",
        "XERO_CLIENT_ID",
        "XERO_CLIENT_SECRET",
        "APPROVAL_GATEWAY_SECRET",
        "APPROVAL_REVIEWER_TOKEN",
        "MCP_GATEWAY_TOKEN_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_WEBHOOK_SECRET",
        "DASHBOARD_SESSION_SECRET",
        "DASHBOARD_ADMIN_PASSWORD_HASH",
    }
)

FORBIDDEN_FOR_GOVERNANCE = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "EMAIL_PASSWORD",
        "GOOGLE_CLIENT_SECRET",
        "GOOGLE_REFRESH_TOKEN",
        "CRM_API_KEY",
        "XERO_CLIENT_SECRET",
        "APPROVAL_GATEWAY_SECRET",
        "APPROVAL_REVIEWER_TOKEN",
        "MCP_GATEWAY_TOKEN_SECRET",
    }
)


def validate_compose_secrets(compose_path: Path) -> list[str]:
    """Return a list of policy violations found in docker-compose.yml."""
    raw = compose_path.read_text(encoding="utf-8")
    data: dict[str, Any] = yaml.safe_load(raw)
    services: dict[str, Any] = data.get("services", {})
    errors: list[str] = []

    if "change_me" in raw.lower():
        errors.append("Found forbidden 'change_me' default secret in docker-compose.yml")

    for svc_name, svc_cfg in services.items():
        if not isinstance(svc_cfg, dict):
            continue
        if "env_file" in svc_cfg:
            errors.append(f"Service '{svc_name}' uses forbidden shared 'env_file'")

        env = svc_cfg.get("environment", {})
        env_keys = (
            set(env.keys())
            if isinstance(env, dict)
            else {str(item).split("=", 1)[0] for item in env}
        )

        if svc_name == "agent-governance":
            bad = sorted(env_keys & FORBIDDEN_FOR_GOVERNANCE)
            if bad:
                errors.append(f"Service '{svc_name}' has forbidden secrets: {bad}")
        elif svc_name.startswith("agent-"):
            bad = sorted(env_keys & FORBIDDEN_FOR_OPERATIONAL_AGENTS)
            if bad:
                errors.append(f"Service '{svc_name}' has forbidden secrets: {bad}")

        if svc_name.startswith("agent-"):
            nets = svc_cfg.get("networks", [])
            if "ts_egress" in nets:
                errors.append(f"Agent '{svc_name}' must not attach directly to 'ts_egress'")

        img = str(svc_cfg.get("image", ""))
        if img.endswith(":latest"):
            errors.append(f"Service '{svc_name}' uses unpinned ':latest' image tag: {img}")

    return errors


def main() -> int:
    path = Path("docker-compose.yml")
    violations = validate_compose_secrets(path)
    if violations:
        for v in violations:
            print(f"SECRET SCOPE ERROR: {v}", file=sys.stderr)
        return 1
    print("Secret scope check passed: all services adhere to least privilege.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
