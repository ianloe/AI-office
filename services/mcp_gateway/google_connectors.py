"""Google Calendar & Google Drive REST connectors using OAuth2 refresh tokens."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx


@dataclass
class GoogleOAuthConfig:
    """Google OAuth2 credentials held exclusively by mcp-gateway."""

    client_id: str
    client_secret: str
    refresh_token: str
    calendar_id: str = "primary"
    drive_folder_id: str = ""

    @classmethod
    def from_env(cls) -> GoogleOAuthConfig:
        return cls(
            client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
            refresh_token=os.getenv("GOOGLE_REFRESH_TOKEN", "").strip(),
            calendar_id=(os.getenv("GOOGLE_CALENDAR_ID") or "primary").strip(),
            drive_folder_id=os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip(),
        )


class GoogleOAuthTokenProvider:
    """Fetches and caches short-lived Google OAuth2 access tokens."""

    def __init__(
        self,
        config: GoogleOAuthConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._access_token: str = ""
        self._expires_at: float = 0.0

    async def get_access_token(self) -> str:
        if self._access_token and time.time() < self._expires_at - 60:
            return self._access_token
        if not (self.config.client_id and self.config.client_secret and self.config.refresh_token):
            raise RuntimeError(
                "GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REFRESH_TOKEN are required"
            )
        payload = {
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "refresh_token": self.config.refresh_token,
            "grant_type": "refresh_token",
        }
        if self._client is not None:
            resp = await self._client.post("https://oauth2.googleapis.com/token", data=payload)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post("https://oauth2.googleapis.com/token", data=payload)
                resp.raise_for_status()
                data = resp.json()
        self._access_token = str(data["access_token"])
        self._expires_at = time.time() + int(data.get("expires_in", 3600))
        return self._access_token


class GoogleCalendarConnector:
    """Google Calendar v3 connector supporting list_events and create_event."""

    def __init__(
        self,
        token_provider: GoogleOAuthTokenProvider,
        *,
        calendar_id: str = "primary",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._tokens = token_provider
        self.calendar_id = calendar_id
        self._client = client

    async def list_events(self, args: dict[str, Any]) -> dict[str, Any]:
        token = await self._tokens.get_access_token()
        params: dict[str, Any] = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeZone": "Asia/Singapore",
            "maxResults": int(args.get("max_results", 50)),
        }
        date_prefix = str(args.get("date_prefix", "")).strip()
        if date_prefix:
            params["timeMin"] = f"{date_prefix}T00:00:00+08:00"
            params["timeMax"] = f"{date_prefix}T23:59:59+08:00"
        url = f"https://www.googleapis.com/calendar/v3/calendars/{self.calendar_id}/events"
        headers = {"Authorization": f"Bearer {token}"}
        if self._client is not None:
            resp = await self._client.get(url, headers=headers, params=params)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers, params=params)
                resp.raise_for_status()
                data = resp.json()
        events = [
            {
                "id": item.get("id"),
                "title": item.get("summary", ""),
                "start": item.get("start", {}).get("dateTime")
                or item.get("start", {}).get("date"),
                "end": item.get("end", {}).get("dateTime") or item.get("end", {}).get("date"),
                "meet_link": item.get("hangoutLink", ""),
            }
            for item in data.get("items", [])
        ]
        return {"events": events, "count": len(events)}

    async def create_event(self, args: dict[str, Any]) -> dict[str, Any]:
        start_val = str(args.get("start", "")).strip()
        end_val = str(args.get("end", "")).strip()
        if not start_val or not end_val:
            raise ValueError("calendar.create_event requires explicit 'start' and 'end'")
        token = await self._tokens.get_access_token()
        body: dict[str, Any] = {
            "summary": str(args.get("title", "Meeting")),
            "description": str(args.get("agenda", "")),
            "start": {"dateTime": start_val, "timeZone": "Asia/Singapore"},
            "end": {"dateTime": end_val, "timeZone": "Asia/Singapore"},
            "attendees": [{"email": str(e)} for e in args.get("attendees", []) if e],
            "conferenceData": {
                "createRequest": {
                    "requestId": uuid4().hex,
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            },
        }
        url = f"https://www.googleapis.com/calendar/v3/calendars/{self.calendar_id}/events"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        params = {"conferenceDataVersion": "1", "sendUpdates": "all"}
        if self._client is not None:
            resp = await self._client.post(url, headers=headers, params=params, json=body)
            resp.raise_for_status()
            created: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(url, headers=headers, params=params, json=body)
                resp.raise_for_status()
                created = resp.json()
        return {
            "created": True,
            "event": {
                "id": created.get("id"),
                "title": created.get("summary"),
                "start": created.get("start", {}).get("dateTime"),
                "end": created.get("end", {}).get("dateTime"),
                "meet_link": created.get("hangoutLink", ""),
                "html_link": created.get("htmlLink", ""),
            },
        }


class GoogleDriveConnector:
    """Google Drive v3 connector supporting list_files and upload_file."""

    def __init__(
        self,
        token_provider: GoogleOAuthTokenProvider,
        *,
        default_folder_id: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._tokens = token_provider
        self.default_folder_id = default_folder_id
        self._client = client

    async def list_files(self, args: dict[str, Any]) -> dict[str, Any]:
        token = await self._tokens.get_access_token()
        params: dict[str, Any] = {
            "pageSize": int(args.get("limit", 50)),
            "fields": "files(id, name, mimeType, modifiedTime, webViewLink)",
        }
        if args.get("query"):
            params["q"] = str(args["query"])
        url = "https://www.googleapis.com/drive/v3/files"
        headers = {"Authorization": f"Bearer {token}"}
        if self._client is not None:
            resp = await self._client.get(url, headers=headers, params=params)
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers, params=params)
                resp.raise_for_status()
                data = resp.json()
        return {"files": data.get("files", [])}

    async def upload_file(self, args: dict[str, Any]) -> dict[str, Any]:
        token = await self._tokens.get_access_token()
        filename = str(args.get("filename", "document.txt"))
        content = str(args.get("content", "")).encode("utf-8")
        default_mime = "text/html" if filename.endswith(".html") else "text/plain"
        mime_type = str(args.get("mime_type", default_mime))
        metadata: dict[str, Any] = {"name": filename}
        folder_id = str(args.get("folder_id") or self.default_folder_id).strip()
        if folder_id:
            metadata["parents"] = [folder_id]

        boundary = f"ts-office-{uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\n"
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()

        url = "https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        }
        if self._client is not None:
            resp = await self._client.post(url, headers=headers, content=body)
            resp.raise_for_status()
            uploaded: dict[str, Any] = resp.json()
        else:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(url, headers=headers, content=body)
                resp.raise_for_status()
                uploaded = resp.json()
        return {"uploaded": True, "file": uploaded}
