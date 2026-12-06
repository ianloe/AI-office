"""IONOS-compatible IMAP and SMTP email connector for mcp-gateway."""

from __future__ import annotations

import asyncio
import email
import imaplib
import os
import smtplib
import ssl
from dataclasses import dataclass
from email.header import decode_header
from email.message import EmailMessage, Message
from email.utils import formataddr
from typing import Any


def _decode_mime_header(raw_value: str | None) -> str:
    if not raw_value:
        return ""
    parts: list[str] = []
    for chunk, encoding in decode_header(raw_value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(encoding or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


def _extract_body(msg: Message) -> str:
    """Extract plain text body, falling back to HTML if no text/plain part exists."""
    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            disposition = str(part.get("Content-Disposition", "")).lower()
            if "attachment" in disposition:
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace")
            if ctype == "text/plain":
                return decoded
            if ctype == "text/html" and not html_fallback:
                html_fallback = decoded
        return html_fallback

    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return str(payload or "")


def build_tls_context() -> ssl.SSLContext:
    """Create a strict TLS 1.2+ SSLContext with certificate and hostname verification."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    return ctx


@dataclass
class ImapSmtpConfig:
    """Configuration for IONOS (or standard) IMAP and SMTP servers."""

    imap_host: str
    imap_port: int
    smtp_host: str
    smtp_port: int
    smtp_use_starttls: bool
    username: str
    password: str
    from_name: str
    from_address: str

    @classmethod
    def from_env(cls) -> ImapSmtpConfig:
        username = os.getenv("EMAIL_USERNAME", "")
        return cls(
            imap_host=os.getenv("IMAP_HOST", "imap.ionos.com"),
            imap_port=int(os.getenv("IMAP_PORT", "993")),
            smtp_host=os.getenv("SMTP_HOST", "smtp.ionos.com"),
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_use_starttls=os.getenv("SMTP_USE_STARTTLS", "true").lower() == "true",
            username=username,
            password=os.getenv("EMAIL_PASSWORD", ""),
            from_name=os.getenv("EMAIL_FROM_NAME", "Ian Loe (Tactics Solutions)"),
            from_address=os.getenv("EMAIL_FROM_ADDRESS", username),
        )


class ImapSmtpEmailConnector:
    """Async wrapper over Python imaplib and smtplib for IONOS mailboxes."""

    def __init__(self, config: ImapSmtpConfig | None = None) -> None:
        self.config = config or ImapSmtpConfig.from_env()

    def _list_unread_sync(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self.config.username or not self.config.password:
            raise RuntimeError("EMAIL_USERNAME and EMAIL_PASSWORD must be configured")

        messages: list[dict[str, Any]] = []
        tls_ctx = build_tls_context()
        with imaplib.IMAP4_SSL(
            self.config.imap_host, self.config.imap_port, ssl_context=tls_ctx
        ) as client:
            client.login(self.config.username, self.config.password)
            client.select("INBOX")
            status, data = client.uid("search", "", "UNSEEN")
            if status != "OK" or not data or not data[0]:
                return []
            uids = data[0].split()[-limit:]
            for uid_bytes in uids:
                uid = uid_bytes.decode("ascii")
                f_status, msg_data = client.uid("fetch", uid, "(BODY.PEEK[])")
                if f_status != "OK" or not msg_data:
                    continue
                raw_bytes = next(
                    (
                        item[1]
                        for item in msg_data
                        if isinstance(item, tuple) and isinstance(item[1], bytes)
                    ),
                    None,
                )
                if raw_bytes is None:
                    continue
                parsed = email.message_from_bytes(raw_bytes)
                messages.append(
                    {
                        "id": uid,
                        "from": _decode_mime_header(parsed.get("From")),
                        "to": _decode_mime_header(parsed.get("To")),
                        "subject": _decode_mime_header(parsed.get("Subject")),
                        "date": _decode_mime_header(parsed.get("Date")),
                        "body": _extract_body(parsed),
                        "read": False,
                    }
                )
        return messages

    def _read_message_sync(self, uid: str, mark_read: bool = True) -> dict[str, Any]:
        if not self.config.username or not self.config.password:
            raise RuntimeError("EMAIL_USERNAME and EMAIL_PASSWORD must be configured")

        tls_ctx = build_tls_context()
        with imaplib.IMAP4_SSL(
            self.config.imap_host, self.config.imap_port, ssl_context=tls_ctx
        ) as client:
            client.login(self.config.username, self.config.password)
            client.select("INBOX")
            fetch_cmd = "(RFC822)" if mark_read else "(BODY.PEEK[])"
            status, msg_data = client.uid("fetch", uid, fetch_cmd)
            if status != "OK" or not msg_data:
                return {"found": False, "message_id": uid}
            raw_bytes = next(
                (
                    item[1]
                    for item in msg_data
                    if isinstance(item, tuple) and isinstance(item[1], bytes)
                ),
                None,
            )
            if raw_bytes is None:
                return {"found": False, "message_id": uid}
            parsed = email.message_from_bytes(raw_bytes)
            return {
                "found": True,
                "message": {
                    "id": uid,
                    "from": _decode_mime_header(parsed.get("From")),
                    "to": _decode_mime_header(parsed.get("To")),
                    "subject": _decode_mime_header(parsed.get("Subject")),
                    "date": _decode_mime_header(parsed.get("Date")),
                    "body": _extract_body(parsed),
                    "read": mark_read,
                },
            }

    def _send_sync(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
    ) -> dict[str, Any]:
        if not self.config.username or not self.config.password:
            raise RuntimeError("EMAIL_USERNAME and EMAIL_PASSWORD must be configured")

        msg = EmailMessage()
        msg["From"] = formataddr((self.config.from_name, self.config.from_address))
        msg["To"] = to
        msg["Subject"] = subject
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        msg.set_content(body)

        tls_ctx = build_tls_context()
        if self.config.smtp_use_starttls:
            with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=30) as smtp:
                smtp.ehlo()
                if not smtp.has_extn("STARTTLS"):
                    raise RuntimeError("SMTP server does not offer STARTTLS; failing closed")
                smtp.starttls(context=tls_ctx)
                smtp.ehlo()
                smtp.login(self.config.username, self.config.password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP_SSL(
                self.config.smtp_host, self.config.smtp_port, timeout=30, context=tls_ctx
            ) as smtp:
                smtp.login(self.config.username, self.config.password)
                smtp.send_message(msg)

        return {"sent": True, "to": to, "subject": subject}

    async def list_unread(self, args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 20))
        msgs = await asyncio.to_thread(self._list_unread_sync, limit)
        return {"messages": msgs, "count": len(msgs)}

    async def read_message(self, args: dict[str, Any]) -> dict[str, Any]:
        uid = str(args.get("message_id", ""))
        mark_read = bool(args.get("mark_read", True))
        return await asyncio.to_thread(self._read_message_sync, uid, mark_read)

    async def send(self, args: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._send_sync,
            to=str(args.get("to", "")),
            subject=str(args.get("subject", "")),
            body=str(args.get("body", "")),
            in_reply_to=args.get("in_reply_to"),
        )
