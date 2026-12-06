"""SSRF-hardened HTTPS fetcher for Research Agent (M7)."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse

import httpx

from ts_agent_core.quarantine import sanitise_untrusted_text

_ALLOWED_CONTENT_TYPES = ("text/html", "text/plain", "application/json", "application/xml")
_MAX_RESPONSE_BYTES = 512_000


def _assert_public_https_url(url: str) -> str:
    """Validate HTTPS scheme and verify resolved IPs are strictly public (no SSRF)."""
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Only https:// URLs with a valid hostname are permitted")

    host = parsed.hostname
    try:
        addr_infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"DNS resolution failed for '{host}': {exc}") from exc

    if not addr_infos:
        raise ValueError(f"No IP addresses resolved for '{host}'")

    for info in addr_infos:
        ip_str = str(info[4][0])
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Blocked non-public IP address '{ip_str}' for host '{host}'")
    return url


async def safe_fetch_url(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    max_redirects: int = 2,
) -> dict[str, Any]:
    """Fetch HTTPS URL with SSRF IP checks, size/time limits, and quarantine sanitisation."""
    current_url = _assert_public_https_url(url)
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=10.0, follow_redirects=False)
    try:
        for _ in range(max_redirects + 1):
            resp = await http.get(current_url)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if not loc:
                    raise ValueError("Redirect without Location header")
                current_url = _assert_public_https_url(loc)
                continue
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype and not any(ctype.startswith(a) for a in _ALLOWED_CONTENT_TYPES):
                raise ValueError(f"Disallowed content-type: {ctype}")
            raw_bytes = resp.content[:_MAX_RESPONSE_BYTES]
            quarantined = sanitise_untrusted_text(raw_bytes.decode("utf-8", errors="replace"))
            return {
                "url": current_url,
                "content": quarantined.clean_text,
                "injection_detected": quarantined.injection_detected,
            }
        raise ValueError("Exceeded maximum redirects")
    finally:
        if owns_client:
            await http.aclose()
