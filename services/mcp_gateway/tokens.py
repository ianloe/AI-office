"""HMAC-SHA256 approval token issuance and verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any


def _secret() -> bytes:
    return os.getenv("APPROVAL_GATEWAY_SECRET", "dev-approval-secret").encode("utf-8")


def payload_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest of a tool payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue_approval_token(
    *,
    approval_id: str,
    agent_id: str,
    action_type: str,
    payload: dict[str, Any],
    ttl_seconds: int = 86400,
) -> str:
    """Issue a signed approval token bound to agent, action, and payload hash."""
    exp = int(time.time()) + ttl_seconds
    p_hash = payload_sha256(payload)
    body = f"{approval_id}:{agent_id}:{action_type}:{p_hash}:{exp}"
    sig = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{body}:{sig}"


def verify_approval_token(token: str, *, agent_id: str) -> tuple[bool, str]:
    """Verify token signature, expiry, and agent binding."""
    parts = token.split(":")
    if len(parts) != 6:
        return False, "malformed_token"
    approval_id, tok_agent, action_type, p_hash, exp_str, sig = parts
    if tok_agent != agent_id:
        return False, "agent_mismatch"
    try:
        exp = int(exp_str)
    except ValueError:
        return False, "invalid_expiry"
    if time.time() > exp:
        return False, "token_expired"
    body = f"{approval_id}:{tok_agent}:{action_type}:{p_hash}:{exp_str}"
    expected = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False, "invalid_signature"
    return True, "ok"
