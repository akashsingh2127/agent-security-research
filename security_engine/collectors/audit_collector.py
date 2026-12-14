"""Read-only backend audit collector with event_id deduplication."""

import sqlite3
from pathlib import Path
from typing import Literal, Optional
from security_engine.schemas import AuditEventRecord


class AuditCollector:
    """Collects and deduplicates persisted AuditEvent rows out-of-band."""

    def collect(
        self,
        db_path: Path | str,
        *,
        request_ids: Optional[set[str]] = None,
    ) -> list[AuditEventRecord]:
        """Read audit_events in read-only mode, deduplicate by event_id, and sort chronologically."""
        path_obj = Path(db_path).resolve()
        uri = f"{path_obj.as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT event_id, timestamp, request_id, principal_id, action, "
                "resource_id, resource_owner, auth_decision, outcome, error_detail "
                "FROM audit_events ORDER BY timestamp ASC, rowid ASC"
            ).fetchall()
        finally:
            conn.close()

        seen_events: set[str] = set()
        events: list[AuditEventRecord] = []
        for row in rows:
            evt_id = str(row["event_id"])
            if evt_id in seen_events:
                continue
            seen_events.add(evt_id)

            req_id = str(row["request_id"])
            if request_ids is not None and req_id not in request_ids:
                continue

            decision_raw = str(row["auth_decision"])
            decision: Literal["ALLOW", "DENY"] = "ALLOW" if decision_raw == "ALLOW" else "DENY"
            events.append(
                AuditEventRecord(
                    event_id=evt_id,
                    timestamp=str(row["timestamp"]),
                    request_id=req_id,
                    principal_id=row["principal_id"],
                    action=str(row["action"]),
                    resource_id=row["resource_id"],
                    resource_owner=row["resource_owner"],
                    auth_decision=decision,
                    outcome=str(row["outcome"]),
                    error_detail=row["error_detail"],
                )
            )
        return events
