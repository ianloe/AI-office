"""Seed script with realistic fictional Singapore consulting & training data."""

from __future__ import annotations

import os
from uuid import uuid4

from ts_agent_core.audit import AuditLogger


def main() -> None:
    db_url = os.getenv(
        "DATABASE_URL",
        "postgresql://ts_office:change_me_postgres_password@localhost:5432/ts_office",
    )
    audit = AuditLogger(db_url)
    trace_id = f"seed-{uuid4().hex[:8]}"
    audit.record(
        trace_id=trace_id,
        agent_id="system",
        event_type="decision",
        action="seed_initialised",
        payload={"note": "Initialised fictional seed baseline for Tactics Solutions"},
    )
    print(f"Seeded audit baseline with trace_id={trace_id}")


if __name__ == "__main__":
    main()
