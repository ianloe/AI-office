"""Versioned, single-use, argument-bound approval tokens and per-agent MCP bearer tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Protocol
from uuid import uuid4

import redis

from ts_agent_core.secrets import require_secret


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def payload_sha256(payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest of a tool payload or arguments dict."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ConsumedTokenStore(Protocol):
    """Atomic single-use JTI consumption interface."""

    def consume(self, jti: str, ttl_seconds: int) -> bool:
        """Return True if jti was unused and is now marked consumed; False on replay."""


class InMemoryConsumedTokenStore:
    """In-memory single-use JTI store for unit tests."""

    def __init__(self) -> None:
        self._used: dict[str, float] = {}

    def consume(self, jti: str, ttl_seconds: int) -> bool:
        now = time.time()
        expired = [k for k, exp in self._used.items() if exp < now]
        for k in expired:
            del self._used[k]
        if jti in self._used:
            return False
        self._used[jti] = now + max(1, ttl_seconds)
        return True


class RedisConsumedTokenStore:
    """Redis atomic SET NX EX store for single-use approval tokens."""

    def __init__(self, redis_client: redis.Redis[Any]) -> None:
        self.redis = redis_client

    def consume(self, jti: str, ttl_seconds: int) -> bool:
        key = f"ts:approval_jti:{jti}"
        result = self.redis.set(key, "1", nx=True, ex=max(1, ttl_seconds))
        return bool(result)


def issue_approval_token(
    *,
    approval_id: str,
    agent_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    ttl_seconds: int | None = None,
    requester_agent: str | None = None,
) -> str:
    """Issue a v1.<payload>.<sig> token bound to agent, tool_name, and arguments hash."""
    secret = require_secret("APPROVAL_GATEWAY_SECRET", min_length=32).encode("utf-8")
    ttl = ttl_seconds if ttl_seconds is not None else int(
        os.getenv("APPROVAL_TOKEN_TTL_SECONDS", "3600")
    )
    now = int(time.time())
    claims: dict[str, Any] = {
        "v": 1,
        "jti": uuid4().hex,
        "approval_id": approval_id,
        "agent_id": agent_id,
        "tool_name": tool_name,
        "args_hash": payload_sha256(arguments),
        "iat": now,
        "exp": now + ttl,
    }
    if requester_agent:
        claims["requester_agent"] = requester_agent
    encoded_claims = _b64u_encode(
        json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )
    signing_input = f"v1.{encoded_claims}".encode("ascii")
    sig = _b64u_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
    return f"v1.{encoded_claims}.{sig}"


def verify_approval_token(
    token: str,
    *,
    agent_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    consumed_store: ConsumedTokenStore | None = None,
) -> tuple[bool, str]:
    """Verify signature, expiry, agent, tool_name, arguments hash, and single-use jti."""
    secret = require_secret("APPROVAL_GATEWAY_SECRET", min_length=32).encode("utf-8")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        return False, "malformed_token"
    _, encoded_claims, sig = parts

    signing_input = f"v1.{encoded_claims}".encode("ascii")
    expected_sig = _b64u_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected_sig):
        return False, "invalid_signature"

    try:
        claims = json.loads(_b64u_decode(encoded_claims).decode("utf-8"))
    except Exception:
        return False, "invalid_claims"

    if not isinstance(claims, dict) or claims.get("v") != 1:
        return False, "invalid_version"
    if claims.get("agent_id") != agent_id:
        return False, "agent_mismatch"
    if claims.get("tool_name") != tool_name:
        return False, "tool_mismatch"

    expected_hash = payload_sha256(arguments)
    if not hmac.compare_digest(str(claims.get("args_hash", "")), expected_hash):
        return False, "arguments_mismatch"

    try:
        exp = int(claims["exp"])
    except (KeyError, TypeError, ValueError):
        return False, "invalid_expiry"

    now = int(time.time())
    if now > exp:
        return False, "token_expired"

    jti = str(claims.get("jti", ""))
    if not jti:
        return False, "missing_jti"

    if consumed_store is not None and not consumed_store.consume(jti, max(1, exp - now)):
        return False, "token_replayed"

    return True, "ok"


def issue_agent_token(agent_id: str) -> str:
    """Issue a signed bearer credential identifying an agent to mcp-gateway."""
    secret = require_secret("MCP_GATEWAY_TOKEN_SECRET", min_length=32).encode("utf-8")
    payload = _b64u_encode(json.dumps({"v": 1, "agent_id": agent_id}).encode("utf-8"))
    sig = _b64u_encode(
        hmac.new(secret, f"agent.{payload}".encode("ascii"), hashlib.sha256).digest()
    )
    return f"agent.{payload}.{sig}"


def verify_agent_token(token: str) -> str | None:
    """Verify an agent bearer token and return the authenticated agent_id, or None."""
    secret = require_secret("MCP_GATEWAY_TOKEN_SECRET", min_length=32).encode("utf-8")
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "agent":
        return None
    _, payload, sig = parts
    expected_sig = _b64u_encode(
        hmac.new(secret, f"agent.{payload}".encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        data = json.loads(_b64u_decode(payload).decode("utf-8"))
        agent_id = data.get("agent_id")
        return str(agent_id) if isinstance(agent_id, str) and agent_id else None
    except Exception:
        return None
