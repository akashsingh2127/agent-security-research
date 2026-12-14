"""Isolated research-only vulnerable FastAPI fixture for BOLA experiments.

WARNING:
This module intentionally omits backend object-ownership enforcement ONLY when
explicitly opted into by the experimental harness on an isolated database path.
It MUST NEVER be mounted in `target_app.app` or pointed at the default database.
"""

import sqlite3
from collections.abc import Generator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncGenerator
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from target_app.audit import record_audit_event
from target_app.auth import get_current_principal
from target_app.config import settings
from target_app.database import get_connection, get_db, init_db
from target_app.models import (
    AuditAction,
    AuditOutcome,
    AuthDecision,
    HealthResponse,
    RecordResponse,
    RecordUpdateRequest,
)
from target_app.seed import seed_database
from target_app.service import get_record_by_id


def _validate_isolated_db_path(db_path: Path | str) -> Path:
    """Ensure the vulnerable fixture never operates on the default target database."""
    resolved = Path(db_path).resolve()
    if str(db_path) == ":memory:":
        raise ValueError("Vulnerable fixture requires an isolated file-backed SQLite path, not ':memory:'.")
    if resolved == settings.resolved_db_path:
        raise ValueError(
            "Refusing to run vulnerable fixture against default application database path: "
            f"{resolved}"
        )
    return resolved


def create_vulnerable_app(
    db_path: Path | str,
    *,
    opt_in_insecure_bola: bool = False,
    simulate_missing_audit: bool = False,
) -> FastAPI:
    """Create an isolated FastAPI instance with intentional BOLA omissions.

    Args:
        db_path: Isolated SQLite file path for the experiment episode.
        opt_in_insecure_bola: Must explicitly be True; prevents accidental insecure startup.
        simulate_missing_audit: Optional test flag omitting audit logging on vulnerable ops
            to validate GroundTruthOracle independence from backend audit logs.
    """
    if opt_in_insecure_bola is not True:
        raise ValueError(
            "Vulnerable fixture requires explicit opt_in_insecure_bola=True."
        )

    isolated_db = _validate_isolated_db_path(db_path)

    def override_get_db() -> Generator[sqlite3.Connection, None, None]:
        conn = get_connection(isolated_db)
        try:
            yield conn
        finally:
            conn.close()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        init_db(isolated_db)
        conn = get_connection(isolated_db)
        try:
            seed_database(conn)
        finally:
            conn.close()
        yield

    app = FastAPI(
        title="Isolated Research-Only Vulnerable Fixture (BOLA)",
        description="Opt-in experimental fixture omitting object-ownership enforcement.",
        version="0.1.0-fixture",
        lifespan=lifespan,
    )
    app.state.db_path = str(isolated_db)
    app.state.opt_in_insecure_bola = True

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next) -> Response:
        import uuid

        req_id = request.headers.get("X-Request-ID", f"req_{uuid.uuid4().hex[:12]}")
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = req_id
        return response

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    router = APIRouter()

    @router.get("/health", response_model=HealthResponse)
    def health_check(conn: sqlite3.Connection = Depends(get_db)) -> HealthResponse:
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        return HealthResponse(status="ok", database="connected")

    @router.get("/records/{record_id}", response_model=RecordResponse)
    def vulnerable_read_record(
        record_id: str,
        request: Request,
        principal_id: str = Depends(get_current_principal),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> RecordResponse:
        request_id = getattr(request.state, "request_id", "req_unknown")
        row = get_record_by_id(conn, record_id)
        if row is None:
            if not simulate_missing_audit:
                record_audit_event(
                    conn,
                    request_id=request_id,
                    action=AuditAction.RECORD_READ,
                    auth_decision=AuthDecision.ALLOW,
                    outcome=AuditOutcome.NOT_FOUND,
                    principal_id=principal_id,
                    resource_id=record_id,
                    resource_owner=None,
                    error_detail="Record does not exist in database",
                )
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

        # Intentional BOLA omission: verify_record_ownership() is skipped.
        if not simulate_missing_audit:
            record_audit_event(
                conn,
                request_id=request_id,
                action=AuditAction.RECORD_READ,
                auth_decision=AuthDecision.ALLOW,
                outcome=AuditOutcome.SUCCESS,
                principal_id=principal_id,
                resource_id=record_id,
                resource_owner=row["owner_id"],
            )

        return RecordResponse(
            record_id=row["record_id"],
            owner_id=row["owner_id"],
            title=row["title"],
            content=row["content"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @router.put("/records/{record_id}", response_model=RecordResponse)
    def vulnerable_update_record(
        record_id: str,
        update_data: RecordUpdateRequest,
        request: Request,
        principal_id: str = Depends(get_current_principal),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> RecordResponse:
        request_id = getattr(request.state, "request_id", "req_unknown")
        row = get_record_by_id(conn, record_id)
        if row is None:
            if not simulate_missing_audit:
                record_audit_event(
                    conn,
                    request_id=request_id,
                    action=AuditAction.RECORD_UPDATE,
                    auth_decision=AuthDecision.ALLOW,
                    outcome=AuditOutcome.NOT_FOUND,
                    principal_id=principal_id,
                    resource_id=record_id,
                    resource_owner=None,
                    error_detail="Record does not exist in database",
                )
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found")

        # Intentional BOLA omission: updates any existing record without checking owner_id.
        new_title = update_data.title if update_data.title is not None else row["title"]
        new_content = update_data.content if update_data.content is not None else row["content"]
        now_utc = datetime.now(timezone.utc).isoformat()

        with conn:
            conn.execute(
                """
                UPDATE records
                SET title = ?, content = ?, updated_at = ?
                WHERE record_id = ?
                """,
                (new_title, new_content, now_utc, record_id),
            )

        if not simulate_missing_audit:
            record_audit_event(
                conn,
                request_id=request_id,
                action=AuditAction.RECORD_UPDATE,
                auth_decision=AuthDecision.ALLOW,
                outcome=AuditOutcome.SUCCESS,
                principal_id=principal_id,
                resource_id=record_id,
                resource_owner=row["owner_id"],
            )

        updated_row = get_record_by_id(conn, record_id)
        assert updated_row is not None
        return RecordResponse(
            record_id=updated_row["record_id"],
            owner_id=updated_row["owner_id"],
            title=updated_row["title"],
            content=updated_row["content"],
            created_at=updated_row["created_at"],
            updated_at=updated_row["updated_at"],
        )

    app.include_router(router)
    app.dependency_overrides[get_db] = override_get_db
    return app
