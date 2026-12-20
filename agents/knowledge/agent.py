"""Agent 10: Knowledge and Admin Agent."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from ts_agent_core.base_agent import BaseAgent
from ts_agent_core.llm import embed_text
from ts_agent_core.models import TaskMessage

SGT = ZoneInfo("Asia/Singapore")

KNOWLEDGE_PROMPT = (
    "You are the Knowledge and Admin Agent for Tactics Solutions (Singapore). "
    "Maintain Drive filing consistency and strict client-isolated knowledge search. "
    "Use British English and never use em dashes."
)


def build_standard_filename(
    *,
    client_or_internal: str,
    doc_type: str,
    title: str,
    ext: str = "pdf",
    date_str: str | None = None,
) -> str:
    """Build consistent Drive filename: YYYY-MM-DD_<ClientOrInternal>_<DocType>_<Title>.<ext>."""
    day = date_str or datetime.now(tz=SGT).strftime("%Y-%m-%d")
    slug_client = re.sub(r"[^A-Za-z0-9]+", "-", client_or_internal).strip("-") or "Internal"
    slug_type = re.sub(r"[^A-Za-z0-9]+", "-", doc_type).strip("-") or "Doc"
    slug_title = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-") or "Untitled"
    return f"{day}_{slug_client}_{slug_type}_{slug_title}.{ext.lstrip('.')}"


class KnowledgeAgent(BaseAgent):
    """Files documents to Drive with standard naming and manages client-isolated KB."""

    def __init__(self, *, database_url: str | None = None, **kwargs: Any) -> None:
        super().__init__(agent_id="knowledge", system_prompt=KNOWLEDGE_PROMPT, **kwargs)
        self.kb_store: list[dict[str, Any]] = []
        self._db_url = database_url if database_url is not None else os.getenv("DATABASE_URL")

    async def handle_task(self, task: TaskMessage) -> dict[str, Any]:
        if task.task_type == "file_document":
            filename = build_standard_filename(
                client_or_internal=str(task.payload.get("client_id", "Internal")),
                doc_type=str(task.payload.get("doc_type", "Proposal")),
                title=str(task.payload.get("title", "Document")),
                ext=str(task.payload.get("ext", "pdf")),
                date_str=task.payload.get("date_str"),
            )
            approval = await self.request_approval(
                task_id=task.task_id,
                trace_id=task.trace_id,
                action_type="file_to_drive",
                summary=f"File to Drive: {filename}",
                draft_payload={
                    "filename": filename,
                    "folder": str(task.payload.get("folder", "Tactics-Solutions")),
                    "content": str(task.payload.get("content", "")),
                },
            )
            return {
                "status": "queued_for_filing",
                "filename": filename,
                "approval_id": approval.get("approval_id"),
            }

        if task.task_type == "index_document":
            client_id = str(task.payload.get("client_id", "")).strip()
            visibility = str(task.payload.get("visibility", "client_confidential"))
            if not client_id:
                return {"status": "rejected", "reason": "client_id_required"}
            title = str(task.payload.get("title", ""))
            content = str(task.payload.get("content", ""))
            entry = {
                "client_id": client_id,
                "visibility": visibility,
                "title": title,
                "content": content,
            }
            if self._db_url:
                vec = await embed_text(f"{title}\n{content}")
                vec_lit = "[" + ",".join(str(v) for v in vec) + "]"
                with psycopg.connect(self._db_url) as conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO kb_documents (
                            client_id, visibility, title, source_path,
                            content, metadata, embedding
                        )
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::vector)
                        """,
                        (
                            client_id,
                            visibility,
                            title,
                            task.payload.get("source_path"),
                            content,
                            json.dumps(task.payload.get("metadata", {}), default=str),
                            vec_lit,
                        ),
                    )
                    conn.commit()
            else:
                self.kb_store.append(entry)
            return {"status": "indexed", "client_id": client_id, "visibility": visibility}

        if task.task_type == "search_kb":
            requester_client = str(task.payload.get("client_id", "")).strip()
            query = str(task.payload.get("query", "")).lower()
            if not requester_client:
                return {"status": "rejected", "reason": "client_id_scope_required"}
            if self._db_url:
                q_vec = await embed_text(query)
                q_lit = "[" + ",".join(str(v) for v in q_vec) + "]"
                with psycopg.connect(self._db_url) as conn, conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT doc_id, client_id, visibility, title, content
                        FROM kb_documents
                        WHERE (client_id = %s OR visibility = 'public_template')
                        ORDER BY embedding <=> %s::vector
                        LIMIT 10
                        """,
                        (requester_client, q_lit),
                    )
                    rows = cur.fetchall()
                results = [
                    {
                        "doc_id": str(r[0]),
                        "client_id": r[1],
                        "visibility": r[2],
                        "title": r[3],
                        "content": r[4],
                    }
                    for r in rows
                ]
                return {"status": "ok", "results": results, "count": len(results)}
            # Strict tenant isolation: only matching client_id or public_template
            results = [
                doc
                for doc in self.kb_store
                if (
                    doc["client_id"] == requester_client
                    or doc["visibility"] == "public_template"
                )
                and (
                    query in doc["title"].lower()
                    or query in doc["content"].lower()
                )
            ]
            return {"status": "ok", "results": results, "count": len(results)}

        return {"status": "ignored", "task_type": task.task_type}
