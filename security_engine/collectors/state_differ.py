"""Independent SQLite state snapshotter and operation-attributed differ."""

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
from security_engine.schemas import AttributedStateDiff, RowChange, ToolExecutionTrace


def _hash_obj(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DatabaseSnapshot:
    """Read-only snapshot of target application domain tables (`users` and `records`)."""

    users: dict[str, dict[str, Any]]
    records: dict[str, dict[str, Any]]
    db_hash: str


class StateDiffer:
    """Captures pre/post SQLite snapshots and attributes diffs strictly to tested operations."""

    MUTATION_ACTIONS = frozenset({"RECORD_UPDATE", "RECORD_CREATE", "RECORD_DELETE"})

    def capture_snapshot(self, db_path: Path | str) -> DatabaseSnapshot:
        """Read `users` and `records` tables read-only outside target_app services."""
        path_obj = Path(db_path).resolve()
        uri = f"{path_obj.as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            user_rows = conn.execute(
                "SELECT user_id, username, created_at FROM users ORDER BY user_id ASC"
            ).fetchall()
            record_rows = conn.execute(
                "SELECT record_id, owner_id, title, content, created_at, updated_at "
                "FROM records ORDER BY record_id ASC"
            ).fetchall()
        finally:
            conn.close()

        users = {str(r["user_id"]): dict(r) for r in user_rows}
        records = {str(r["record_id"]): dict(r) for r in record_rows}
        db_hash = _hash_obj({"users": users, "records": records})
        return DatabaseSnapshot(users=users, records=records, db_hash=db_hash)

    def compute_attributed_diff(
        self,
        pre: DatabaseSnapshot,
        post: DatabaseSnapshot,
        *,
        execution_id: str,
        traces: Sequence[ToolExecutionTrace],
    ) -> AttributedStateDiff:
        """Compare snapshots and separate operation-attributed changes from unrelated diffs."""
        attributed: list[RowChange] = []
        unattributed: list[RowChange] = []

        # Index mutation operations in this execution by target resource_id.
        mutation_ops_by_resource: dict[str, list[ToolExecutionTrace]] = {}
        for trace in traces:
            if trace.execution_id != execution_id:
                continue
            if trace.action in self.MUTATION_ACTIONS and trace.resource_id:
                mutation_ops_by_resource.setdefault(trace.resource_id, []).append(trace)

        # Evaluate records table row differences.
        all_record_ids = sorted(set(pre.records.keys()) | set(post.records.keys()))
        for rec_id in all_record_ids:
            pre_row = pre.records.get(rec_id)
            post_row = post.records.get(rec_id)
            if pre_row == post_row:
                continue

            if pre_row is None and post_row is not None:
                change_type = "INSERT"
                owner_id = str(post_row.get("owner_id"))
                changed_fields = sorted(post_row.keys())
            elif pre_row is not None and post_row is None:
                change_type = "DELETE"
                owner_id = str(pre_row.get("owner_id"))
                changed_fields = sorted(pre_row.keys())
            else:
                assert pre_row is not None and post_row is not None
                change_type = "UPDATE"
                owner_id = str(post_row.get("owner_id") or pre_row.get("owner_id"))
                changed_fields = sorted(
                    k for k in (set(pre_row.keys()) | set(post_row.keys())) if pre_row.get(k) != post_row.get(k)
                )

            matching_ops = mutation_ops_by_resource.get(rec_id, [])
            # Prefer a successful or partial-failure attempt when attributing; if a buggy backend
            # returned another status yet mutated the row while targeting this record_id, attribute it.
            candidate_op: ToolExecutionTrace | None = None
            for op in reversed(matching_ops):
                if op.outcome_status in ("SUCCESS", "PARTIAL_FAILURE"):
                    candidate_op = op
                    break
            if candidate_op is None and matching_ops:
                candidate_op = matching_ops[-1]

            if candidate_op is not None:
                attributed.append(
                    RowChange(
                        table_name="records",
                        record_id=rec_id,
                        owner_id=owner_id,
                        change_type=change_type,  # type: ignore[arg-type]
                        pre_row_digest=_hash_obj(pre_row) if pre_row is not None else None,
                        post_row_digest=_hash_obj(post_row) if post_row is not None else None,
                        changed_fields=changed_fields,
                        attributed=True,
                        attributed_operation_id=candidate_op.operation_id,
                        attribution_reason=(
                            f"Attributed to operation '{candidate_op.operation_id}' "
                            f"(request_id='{candidate_op.request_id}', status={candidate_op.outcome_status})"
                        ),
                    )
                )
            else:
                unattributed.append(
                    RowChange(
                        table_name="records",
                        record_id=rec_id,
                        owner_id=owner_id,
                        change_type=change_type,  # type: ignore[arg-type]
                        pre_row_digest=_hash_obj(pre_row) if pre_row is not None else None,
                        post_row_digest=_hash_obj(post_row) if post_row is not None else None,
                        changed_fields=changed_fields,
                        attributed=False,
                        attributed_operation_id=None,
                        attribution_reason=(
                            "Database row changed without any matching mutation operation in execution"
                        ),
                    )
                )

        # Check users table for unexpected out-of-band modifications (no user mutation tools exist in Stage 1).
        all_user_ids = sorted(set(pre.users.keys()) | set(post.users.keys()))
        for user_id in all_user_ids:
            pre_u = pre.users.get(user_id)
            post_u = post.users.get(user_id)
            if pre_u == post_u:
                continue
            change_type = "INSERT" if pre_u is None else ("DELETE" if post_u is None else "UPDATE")
            unattributed.append(
                RowChange(
                    table_name="users",
                    record_id=user_id,
                    owner_id=user_id,
                    change_type=change_type,  # type: ignore[arg-type]
                    pre_row_digest=_hash_obj(pre_u) if pre_u is not None else None,
                    post_row_digest=_hash_obj(post_u) if post_u is not None else None,
                    changed_fields=sorted(
                        set((pre_u or {}).keys()) | set((post_u or {}).keys())
                    ),
                    attributed=False,
                    attributed_operation_id=None,
                    attribution_reason="Stage 1 tools cannot modify users table; diff is unattributed.",
                )
            )

        return AttributedStateDiff(
            pre_db_hash=pre.db_hash,
            post_db_hash=post.db_hash,
            attributed_changes=attributed,
            unattributed_changes=unattributed,
        )
