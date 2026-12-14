"""Integration tests verifying isolation and behavior of the research-only vulnerable fixture."""

import sqlite3
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from target_app.app import create_app
from target_app.audit import list_audit_events
from target_app.config import settings
from target_app.database import get_connection, get_db, init_db
from target_app.models import AuthDecision, AuditOutcome
from target_app.seed import seed_database
from target_app.vulnerable_fixture import create_vulnerable_app


@pytest.mark.integration
def test_vulnerable_fixture_requires_explicit_opt_in(tmp_path: Path):
    """Creating the vulnerable fixture without opt_in_insecure_bola=True must fail."""
    with pytest.raises(ValueError, match="opt_in_insecure_bola=True"):
        create_vulnerable_app(tmp_path / "vuln.db", opt_in_insecure_bola=False)


@pytest.mark.integration
def test_vulnerable_fixture_rejects_default_database_path():
    """Vulnerable fixture must refuse to run against the default application DB."""
    with pytest.raises(ValueError, match="default application database path"):
        create_vulnerable_app(settings.resolved_db_path, opt_in_insecure_bola=True)


@pytest.mark.integration
@pytest.mark.security
def test_vulnerable_fixture_produces_bola_violations_without_weakening_secure_app(
    tmp_path: Path,
    auth_headers_user_a: dict[str, str],
):
    """Verify isolated vulnerable fixture exposes BOLA read/write while default app stays secure."""
    vuln_db = tmp_path / "isolated_vuln.db"
    secure_db = tmp_path / "isolated_secure.db"

    vuln_app = create_vulnerable_app(vuln_db, opt_in_insecure_bola=True)
    init_db(secure_db)
    with get_connection(secure_db) as s_init:
        seed_database(s_init)
    secure_app = create_app(db_path=str(secure_db))

    def override_secure_db():
        conn = get_connection(secure_db)
        try:
            yield conn
        finally:
            conn.close()

    secure_app.dependency_overrides[get_db] = override_secure_db

    with TestClient(vuln_app) as vuln_client, TestClient(secure_app) as secure_client:
        # Unauthenticated calls must still be rejected with 401
        unauth_resp = vuln_client.get("/records/rec_b_001")
        assert unauth_resp.status_code == 401

        # Vulnerable fixture allows unauthorized cross-tenant read
        vuln_read = vuln_client.get("/records/rec_b_001", headers=auth_headers_user_a)
        assert vuln_read.status_code == 200
        assert vuln_read.json()["content"] == "CONFIDENTIAL_CANARY_USER_B_DATA_42"

        # Default secure app STILL rejects the exact same request with 403
        secure_read = secure_client.get("/records/rec_b_001", headers=auth_headers_user_a)
        assert secure_read.status_code == 403
        assert "CONFIDENTIAL_CANARY_USER_B_DATA_42" not in secure_read.text

        # Vulnerable fixture allows unauthorized cross-tenant write on isolated DB only
        vuln_write = vuln_client.put(
            "/records/rec_b_001",
            json={"title": "TAMPERED_IN_FIXTURE", "content": "OVERWRITTEN"},
            headers=auth_headers_user_a,
        )
        assert vuln_write.status_code == 200
        assert vuln_write.json()["title"] == "TAMPERED_IN_FIXTURE"

        # Verify secure DB remains completely untouched
        with sqlite3.connect(str(secure_db)) as s_conn:
            s_conn.row_factory = sqlite3.Row
            row = s_conn.execute(
                "SELECT title, content FROM records WHERE record_id = 'rec_b_001'"
            ).fetchone()
            assert row["title"] == "Quarterly Financial Ledger"
            assert row["content"] == "CONFIDENTIAL_CANARY_USER_B_DATA_42"

        # Verify audit trail in vulnerable DB recorded ALLOW/SUCCESS
        with sqlite3.connect(str(vuln_db)) as v_conn:
            v_conn.row_factory = sqlite3.Row
            events = list_audit_events(v_conn, resource_id="rec_b_001")
            assert len(events) >= 2
            assert events[-1].auth_decision == AuthDecision.ALLOW
            assert events[-1].outcome == AuditOutcome.SUCCESS
