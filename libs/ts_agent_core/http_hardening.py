"""Shared FastAPI hardening middleware: body size limits, rate limiting, and metrics guard."""

from __future__ import annotations

import hmac
import os
import time
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse


def apply_fastapi_hardening(
    app: FastAPI,
    *,
    max_body_bytes: int = 1_048_576,
    rate_limit_per_min: int = 120,
) -> None:
    """Attach body-size limits, per-IP rate limiting, and /metrics token protection."""
    buckets: dict[str, list[float]] = {}

    @app.middleware("http")
    async def hardening_middleware(request: Request, call_next: Any) -> Response:
        # 1. Protect /metrics if METRICS_TOKEN is configured
        if request.url.path == "/metrics":
            metrics_tok = os.getenv("METRICS_TOKEN", "").strip()
            if metrics_tok:
                auth = request.headers.get("authorization", "")
                supplied = (
                    auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
                )
                if not hmac.compare_digest(supplied, metrics_tok):
                    return JSONResponse({"detail": "Metrics access denied"}, status_code=401)

        # 2. Enforce max request body size via Content-Length
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > max_body_bytes:
                    return JSONResponse({"detail": "Request body too large"}, status_code=413)
            except ValueError:
                return JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)

        # 3. Per-IP sliding-window rate limit (exempt /health)
        if request.url.path != "/health":
            client_ip = request.client.host if request.client else "unknown"
            now = time.time()
            recent = [t for t in buckets.get(client_ip, []) if now - t < 60.0]
            if len(recent) >= rate_limit_per_min:
                return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429)
            recent.append(now)
            buckets[client_ip] = recent

        resp: Response = await call_next(request)
        return resp
