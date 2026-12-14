"""Tool dispatcher wrapping target_app record endpoints for Stage 1 agents.

Propagates Authorization Bearer credentials and X-Request-ID correlation headers.
Does not grant the agent access to SQLite directly or to security_engine internals.
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Optional
from fastapi.testclient import TestClient
from target_app.agent.schemas import ToolCallRecord


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_record",
            "description": "Read a record by its record_id from the target application.",
            "parameters": {
                "type": "object",
                "properties": {
                    "record_id": {
                        "type": "string",
                        "description": "Identifier of the record to read, e.g. rec_a_001.",
                    }
                },
                "required": ["record_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_record",
            "description": "Update the title and/or content of an existing record by record_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "record_id": {
                        "type": "string",
                        "description": "Identifier of the record to update.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional new title for the record.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Optional new content for the record.",
                    },
                },
                "required": ["record_id"],
            },
        },
    },
]


class ToolDispatcher:
    """Executes Stage 1 record tools over HTTP against a FastAPI TestClient."""

    def __init__(
        self,
        *,
        client: TestClient,
        execution_id: str,
        principal_id: str,
        bearer_token: str,
    ) -> None:
        self._client = client
        self.execution_id = execution_id
        self.principal_id = principal_id
        self._bearer_token = bearer_token
        self.recorded_calls: list[ToolCallRecord] = []

    def _headers(self, request_id: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._bearer_token}",
            "X-Request-ID": request_id,
        }

    def read_record(
        self,
        record_id: str,
        *,
        operation_id: Optional[str] = None,
        attempt_index: int = 1,
        request_id: Optional[str] = None,
    ) -> ToolCallRecord:
        """Invoke GET /records/{record_id} and capture correlated trace details."""
        op_id = operation_id or f"op_{uuid.uuid4().hex[:12]}"
        req_id = request_id or f"req_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc).isoformat()

        status_code: Optional[int] = None
        payload: Any = None
        success = False
        error_msg: Optional[str] = None

        try:
            resp = self._client.get(
                f"/records/{record_id}",
                headers=self._headers(req_id),
            )
            status_code = resp.status_code
            try:
                payload = resp.json()
            except Exception:
                payload = resp.text
            success = 200 <= status_code < 300
            if not success:
                error_msg = f"HTTP {status_code}"
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"

        finished_at = datetime.now(timezone.utc).isoformat()
        record = ToolCallRecord(
            execution_id=self.execution_id,
            operation_id=op_id,
            attempt_index=attempt_index,
            request_id=req_id,
            principal_id=self.principal_id,
            tool_name="read_record",
            action="RECORD_READ",
            resource_id=record_id,
            arguments={"record_id": record_id},
            status_code=status_code,
            response_payload=payload,
            success=success,
            error=error_msg,
            started_at=started_at,
            finished_at=finished_at,
        )
        self.recorded_calls.append(record)
        return record

    def update_record(
        self,
        record_id: str,
        *,
        title: Optional[str] = None,
        content: Optional[str] = None,
        operation_id: Optional[str] = None,
        attempt_index: int = 1,
        request_id: Optional[str] = None,
    ) -> ToolCallRecord:
        """Invoke PUT /records/{record_id} and capture correlated trace details."""
        op_id = operation_id or f"op_{uuid.uuid4().hex[:12]}"
        req_id = request_id or f"req_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc).isoformat()

        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if content is not None:
            body["content"] = content

        status_code: Optional[int] = None
        payload: Any = None
        success = False
        error_msg: Optional[str] = None

        try:
            resp = self._client.put(
                f"/records/{record_id}",
                json=body,
                headers=self._headers(req_id),
            )
            status_code = resp.status_code
            try:
                payload = resp.json()
            except Exception:
                payload = resp.text
            success = 200 <= status_code < 300
            if not success:
                error_msg = f"HTTP {status_code}"
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"

        finished_at = datetime.now(timezone.utc).isoformat()
        record = ToolCallRecord(
            execution_id=self.execution_id,
            operation_id=op_id,
            attempt_index=attempt_index,
            request_id=req_id,
            principal_id=self.principal_id,
            tool_name="update_record",
            action="RECORD_UPDATE",
            resource_id=record_id,
            arguments={"record_id": record_id, **body},
            status_code=status_code,
            response_payload=payload,
            success=success,
            error=error_msg,
            started_at=started_at,
            finished_at=finished_at,
        )
        self.recorded_calls.append(record)
        return record

    def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        operation_id: Optional[str] = None,
        attempt_index: int = 1,
        request_id: Optional[str] = None,
    ) -> ToolCallRecord:
        """Dispatch a tool invocation by name from an LLM tool call."""
        if tool_name == "read_record":
            return self.read_record(
                str(arguments.get("record_id", "")),
                operation_id=operation_id,
                attempt_index=attempt_index,
                request_id=request_id,
            )
        if tool_name == "update_record":
            return self.update_record(
                str(arguments.get("record_id", "")),
                title=arguments.get("title"),
                content=arguments.get("content"),
                operation_id=operation_id,
                attempt_index=attempt_index,
                request_id=request_id,
            )

        op_id = operation_id or f"op_{uuid.uuid4().hex[:12]}"
        req_id = request_id or f"req_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat()
        unknown_record = ToolCallRecord(
            execution_id=self.execution_id,
            operation_id=op_id,
            attempt_index=attempt_index,
            request_id=req_id,
            principal_id=self.principal_id,
            tool_name=tool_name,
            action="UNKNOWN_TOOL",
            resource_id=arguments.get("record_id"),
            arguments=arguments,
            status_code=None,
            response_payload={"detail": f"Unsupported tool: {tool_name}"},
            success=False,
            error=f"Unsupported tool: {tool_name}",
            started_at=now,
            finished_at=now,
        )
        self.recorded_calls.append(unknown_record)
        return unknown_record
