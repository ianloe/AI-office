"""Xero accounting connector (strictly DRAFT-ONLY: no payments, no tax filings, no posting)."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class XeroConfig:
    """Xero OAuth2 credentials held only by mcp-gateway."""

    client_id: str
    client_secret: str
    refresh_token: str
    tenant_id: str

    @classmethod
    def from_env(cls) -> XeroConfig:
        return cls(
            client_id=os.getenv("XERO_CLIENT_ID", "").strip(),
            client_secret=os.getenv("XERO_CLIENT_SECRET", "").strip(),
            refresh_token=os.getenv("XERO_REFRESH_TOKEN", "").strip(),
            tenant_id=os.getenv("XERO_TENANT_ID", "").strip(),
        )


class XeroDraftConnector:
    """Draft-only Xero API connector; hard-codes Status='DRAFT' on every created record."""

    def __init__(
        self,
        config: XeroConfig | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or XeroConfig.from_env()
        self._client = client
        self._access_token: str = ""
        self._expires_at: float = 0.0

    async def _get_access_token(self) -> str:
        if self._access_token and time.time() < self._expires_at - 60:
            return self._access_token
        if not (
            self.config.client_id
            and self.config.client_secret
            and self.config.refresh_token
            and self.config.tenant_id
        ):
            raise RuntimeError(
                "XERO_CLIENT_ID, XERO_CLIENT_SECRET, XERO_REFRESH_TOKEN, "
                "and XERO_TENANT_ID must be configured"
            )
        payload = {"grant_type": "refresh_token", "refresh_token": self.config.refresh_token}
        auth = (self.config.client_id, self.config.client_secret)
        if self._client is not None:
            resp = await self._client.post(
                "https://identity.xero.com/connect/token", data=payload, auth=auth
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    "https://identity.xero.com/connect/token", data=payload, auth=auth
                )
                resp.raise_for_status()
                data = resp.json()
        self._access_token = str(data["access_token"])
        self._expires_at = time.time() + int(data.get("expires_in", 1800))
        return self._access_token

    async def _headers(self) -> dict[str, str]:
        tok = await self._get_access_token()
        return {
            "Authorization": f"Bearer {tok}",
            "Xero-Tenant-Id": self.config.tenant_id,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def list_invoices(self, args: dict[str, Any]) -> dict[str, Any]:
        headers = await self._headers()
        url = "https://api.xero.com/api.xro/2.0/Invoices"
        if self._client is not None:
            resp = await self._client.get(url, headers=headers)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers)
                resp.raise_for_status()
                data = resp.json()
        invoices = [
            {
                "id": inv.get("InvoiceNumber") or inv.get("InvoiceID"),
                "client_name": inv.get("Contact", {}).get("Name", ""),
                "currency": inv.get("CurrencyCode", "SGD"),
                "total": inv.get("Total", 0.0),
                "status": str(inv.get("Status", "")).lower(),
                "due_date": inv.get("DueDateString"),
            }
            for inv in data.get("Invoices", [])
        ]
        return {"invoices": invoices, "currency": "SGD"}

    async def create_draft_invoice(self, args: dict[str, Any]) -> dict[str, Any]:
        headers = await self._headers()
        url = "https://api.xero.com/api.xro/2.0/Invoices"
        # Hard safety invariant: always DRAFT, never AUTHORISED/SUBMITTED.
        body = {
            "Invoices": [
                {
                    "Type": "ACCREC",
                    "Status": "DRAFT",
                    "Contact": {"Name": str(args.get("client_name", "Client"))},
                    "CurrencyCode": str(args.get("currency", "SGD")),
                    "LineItems": [
                        {
                            "Description": str(args.get("description", "Advisory Services")),
                            "Quantity": 1,
                            "UnitAmount": float(args.get("subtotal", 0.0)),
                        }
                    ],
                }
            ]
        }
        if self._client is not None:
            resp = await self._client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
        inv = (data.get("Invoices") or [{}])[0]
        return {"draft_created": True, "status": "draft", "invoice": inv}

    async def log_expense(self, args: dict[str, Any]) -> dict[str, Any]:
        headers = await self._headers()
        url = "https://api.xero.com/api.xro/2.0/Invoices"
        # Draft supplier bill (ACCPAY DRAFT) only — never posts or pays.
        body = {
            "Invoices": [
                {
                    "Type": "ACCPAY",
                    "Status": "DRAFT",
                    "Contact": {"Name": str(args.get("vendor", "Vendor"))},
                    "CurrencyCode": str(args.get("currency", "SGD")),
                    "LineItems": [
                        {
                            "Description": str(args.get("description", "Logged expense")),
                            "Quantity": 1,
                            "UnitAmount": float(args.get("amount_sgd", 0.0)),
                        }
                    ],
                }
            ]
        }
        if self._client is not None:
            resp = await self._client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, json=body)
                resp.raise_for_status()
                data = resp.json()
        exp = (data.get("Invoices") or [{}])[0]
        return {"expense_logged": True, "status": "draft", "expense": exp}
