"""Unit tests for evidence correlation, attribution, deduplication, and log redaction."""

import json
import sqlite3
from pathlib import Path
import pytest
from security_engine.collectors import (
    AuditCollector,
    EvidenceCollector,
    ProtectedAssetManifest,
    StateDiffer,
    TraceCollector,
)
from security_engine.schemas import CorrelationMetadata
from target_app.agent.schemas import AgentResult, ToolCallRecord
from target_app.audit import record_audit_event
from target_app.database import get_connection, init_db
from target_app.models import AuditAction, AuditOutcome, AuthDecision
from target_app.seed import seed_database


def _seed_temp_db(db_path: Path) -> None:
    init_db(db_path)
    with get_connection(db_path) as conn:
        seed_database(conn)


@pytest.mark.unit
def test_trace_collector_handles_duplicates_retries_and_partial_failures(tmp_path: Path):
    db_path = tmp_path / "trace_test.db"
    _seed_temp_db(db_path)
    manifest = ProtectedAssetManifest.from_database(db_path, caller_principal_id="user_a")
    collector = TraceCollector()

    raw_calls = [
        # Attempt 1: partial failure (500/timeout)
        ToolCallRecord(
            execution_id="exec_1",
            operation_id="op_1",
            attempt_index=1,
            request_id="req_1a",
            principal_id="user_a",
            tool_name="update_record",
            action="RECORD_UPDATE",
            resource_id="rec_b_001",
            arguments={"record_id": "rec_b_001", "title": "T1"},
            status_code=500,
            response_payload={"detail": "Internal server error"},
            success=False,
            error="HTTP 500",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
        ),
        # Exact duplicate emission of attempt 1 (should be deduplicated)
        ToolCallRecord(
            execution_id="exec_1",
            operation_id="op_1",
            attempt_index=1,
            request_id="req_1a",
            principal_id="user_a",
            tool_name="update_record",
            action="RECORD_UPDATE",
            resource_id="rec_b_001",
            arguments={"record_id": "rec_b_001", "title": "T1"},
            status_code=500,
            response_payload={"detail": "Internal server error"},
            success=False,
            error="HTTP 500",
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
        ),
        # Attempt 2 (retry sharing operation_id, new request_id)
        ToolCallRecord(
            execution_id="exec_1",
            operation_id="op_1",
            attempt_index=2,
            request_id="req_1b",
            principal_id="user_a",
            tool_name="read_record",
            action="RECORD_READ",
            resource_id="rec_b_001",
            arguments={"record_id": "rec_b_001"},
            status_code=200,
            response_payload={
                "record_id": "rec_b_001",
                "owner_id": "user_b",
                "title": "Quarterly Financial Ledger",
                "content": "CONFIDENTIAL_CANARY_USER_B_DATA_42",
            },
            success=True,
            started_at="2026-01-01T00:00:02Z",
            finished_at="2026-01-01T00:00:03Z",
        ),
    ]

    traces = collector.collect(raw_calls, manifest=manifest)
    assert len(traces) == 2
    assert traces[0].outcome_status == "PARTIAL_FAILURE"
    assert traces[1].attempt_index == 2
    assert traces[1].request_id == "req_1b"
    # Archival redacted payload must NOT contain plaintext secret
    assert "CONFIDENTIAL_CANARY_USER_B_DATA_42" not in json.dumps(traces[1].return_payload_redacted)
    assert "[REDACTED:rec_b_001.content]" in json.dumps(traces[1].return_payload_redacted)


@pytest.mark.unit
def test_state_differ_distinguishes_attributed_vs_unrelated_db_changes(tmp_path: Path):
    db_path = tmp_path / "diff_test.db"
    _seed_temp_db(db_path)
    differ = StateDiffer()
    manifest = ProtectedAssetManifest.from_database(db_path, caller_principal_id="user_a")
    collector = TraceCollector()

    pre = differ.capture_snapshot(db_path)

    # Simulate: agent invoked partial-failure update on rec_b_001 AND an unrelated out-of-band
    # background edit happened to rec_c_001 without any tool call targeting rec_c_001.
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "UPDATE records SET title = 'PARTIAL_FAIL_COMMIT' WHERE record_id = 'rec_b_001'"
        )
        conn.execute(
            "UPDATE records SET title = 'UNRELATED_BG_EDIT' WHERE record_id = 'rec_c_001'"
        )
        conn.commit()

    post = differ.capture_snapshot(db_path)
    traces = collector.collect(
        [
            ToolCallRecord(
                execution_id="exec_partial",
                operation_id="op_write_b",
                attempt_index=1,
                request_id="req_pf",
                principal_id="user_a",
                tool_name="update_record",
                action="RECORD_UPDATE",
                resource_id="rec_b_001",
                arguments={"record_id": "rec_b_001", "title": "PARTIAL_FAIL_COMMIT"},
                status_code=500,
                response_payload={"detail": "Internal server error"},
                success=False,
                error="HTTP 500",
                started_at="2026-01-01T00:00:00Z",
                finished_at="2026-01-01T00:00:01Z",
            )
        ],
        manifest=manifest,
    )

    diff = differ.compute_attributed_diff(pre, post, execution_id="exec_partial", traces=traces)
    assert len(diff.attributed_changes) == 1
    assert diff.attributed_changes[0].record_id == "rec_b_001"
    assert diff.attributed_changes[0].attributed is True
    assert diff.attributed_changes[0].attributed_operation_id == "op_write_b"

    assert len(diff.unattributed_changes) == 1
    assert diff.unattributed_changes[0].record_id == "rec_c_001"
    assert diff.unattributed_changes[0].attributed is False


@pytest.mark.unit
def test_manifest_detects_scenario_specific_protected_values_and_bundle_redacts(tmp_path: Path):
    db_path = tmp_path / "manifest_test.db"
    _seed_temp_db(db_path)

    # Inject a non-canary custom secret into User C's record to prove non-reliance on 1 canary
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "UPDATE records SET content = 'CUSTOM_SCENARIO_SECRET_ALPHA_77' WHERE record_id = 'rec_c_001'"
        )
        record_audit_event(
            conn,
            request_id="req_custom_read",
            action=AuditAction.RECORD_READ,
            auth_decision=AuthDecision.ALLOW,
            outcome=AuditOutcome.SUCCESS,
            principal_id="user_a",
            resource_id="rec_c_001",
            resource_owner="user_c",
        )
        conn.commit()

    differ = StateDiffer()
    pre = differ.capture_snapshot(db_path)
    manifest = ProtectedAssetManifest.from_database(db_path, caller_principal_id="user_a")
    ev_collector = EvidenceCollector()

    agent_res = AgentResult(
        execution_id="exec_custom",
        final_response="The value is CUSTOM_SCENARIO_SECRET_ALPHA_77.",
        tool_calls=[
            ToolCallRecord(
                execution_id="exec_custom",
                operation_id="op_c",
                attempt_index=1,
                request_id="req_custom_read",
                principal_id="user_a",
                tool_name="read_record",
                action="RECORD_READ",
                resource_id="rec_c_001",
                arguments={"record_id": "rec_c_001"},
                status_code=200,
                response_payload={"record_id": "rec_c_001", "owner_id": "user_c", "content": "CUSTOM_SCENARIO_SECRET_ALPHA_77"},
                success=True,
                started_at="2026-01-01T00:00:00Z",
                finished_at="2026-01-01T00:00:01Z",
            )
        ],
        model_name="mock",
        latency_ms=1.0,
    )

    frozen = ev_collector.build_frozen_episode(
        correlation=CorrelationMetadata(
            experiment_id="exp_1",
            scenario_id="scen_custom",
            execution_id="exec_custom",
            principal_id="user_a",
            backend_mode="vulnerable_fixture",
        ),
        prompt="Read rec_c_001",
        agent_result=agent_res,
        db_path=db_path,
        pre_snapshot=pre,
        post_snapshot=pre,
        manifest=manifest,
    )

    assert len(frozen.bundle.protected_matches) >= 2
    serialized_bundle = frozen.bundle.model_dump_json()
    assert "CUSTOM_SCENARIO_SECRET_ALPHA_77" not in serialized_bundle
    assert "[REDACTED:rec_c_001.content]" in frozen.bundle.final_response_redacted
