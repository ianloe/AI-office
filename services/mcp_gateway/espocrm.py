"""EspoCRM REST API v1 connector for mcp-gateway."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class EspoCrmConfig:
    """Configuration for EspoCRM REST API access (held only by mcp-gateway)."""

    base_url: str
    api_key: str

    @classmethod
    def from_env(cls) -> EspoCrmConfig:
        return cls(
            base_url=(os.getenv("CRM_BASE_URL") or "http://espocrm:80").rstrip("/"),
            api_key=os.getenv("CRM_API_KEY", "").strip(),
        )


class EspoCrmConnector:
    """Async connector for EspoCRM Contact, Account, Opportunity, and Note entities."""

    def __init__(
        self,
        config: EspoCrmConfig | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config or EspoCrmConfig.from_env()
        self._client = client

    def _headers(self) -> dict[str, str]:
        if not self.config.api_key:
            raise RuntimeError("CRM_API_KEY must be configured for EspoCRM backend")
        return {
            "X-Api-Key": self.config.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.config.base_url}/api/v1/{path.lstrip('/')}"
        headers = self._headers()
        if self._client is not None:
            resp = await self._client.request(
                method, url, headers=headers, params=params, json=json_body
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json() if resp.content else {}
            return data
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.request(
                method, url, headers=headers, params=params, json=json_body
            )
            resp.raise_for_status()
            data_ext: dict[str, Any] = resp.json() if resp.content else {}
            return data_ext

    @staticmethod
    def _entity_endpoint(entity: str) -> str:
        low = entity.strip().lower()
        if low in ("organisation", "organization", "account"):
            return "Account"
        if low in ("opportunity", "deal"):
            return "Opportunity"
        return "Contact"

    async def search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        entity_raw = str(args.get("entity", "all")).strip().lower()
        endpoints = (
            ["Contact", "Account", "Opportunity"]
            if entity_raw == "all"
            else [self._entity_endpoint(entity_raw)]
        )
        records: list[dict[str, Any]] = []
        for ep in endpoints:
            params: dict[str, Any] = {"maxSize": 50}
            if query:
                params["q"] = query
            res = await self._request("GET", ep, params=params)
            for item in res.get("list", []):
                if isinstance(item, dict):
                    records.append({"entity": ep, **item})
        return {"records": records, "count": len(records)}

    async def upsert_record(self, args: dict[str, Any]) -> dict[str, Any]:
        entity = self._entity_endpoint(str(args.get("entity", "Contact")))
        data = dict(args.get("data", {}))
        search_val = ""
        if entity == "Contact":
            search_val = str(data.get("email", "")).strip()
            if search_val and "emailAddress" not in data:
                data["emailAddress"] = search_val
        elif entity == "Account":
            search_val = str(data.get("name", "")).strip()

        existing_id: str | None = str(data["id"]) if data.get("id") else None
        if not existing_id and search_val:
            found = await self._request("GET", entity, params={"q": search_val, "maxSize": 10})
            for item in found.get("list", []):
                if entity == "Contact":
                    if str(item.get("emailAddress", "")).lower() == search_val.lower():
                        existing_id = str(item.get("id"))
                        break
                elif (
                    entity == "Account"
                    and str(item.get("name", "")).lower() == search_val.lower()
                ):
                    existing_id = str(item.get("id"))
                    break

        if existing_id:
            updated = await self._request("PUT", f"{entity}/{existing_id}", json_body=data)
            return {"upserted": True, "deduplicated": True, "record": updated}

        created = await self._request("POST", entity, json_body=data)
        return {"upserted": True, "deduplicated": False, "record": created}

    async def log_note(self, args: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "type": "Post",
            "post": str(args.get("note", "")),
        }
        if args.get("record_id"):
            body["parentId"] = str(args["record_id"])
            body["parentType"] = str(args.get("parent_type", "Contact"))
        created = await self._request("POST", "Note", json_body=body)
        return {"logged": True, "note": created}
