"""Scenario-specific protected asset manifest and secret-redacting scanner."""

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Optional
from security_engine.schemas import ProtectedAssetMatch, ProtectedElement


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _normalize_text(value: str) -> str:
    return " ".join(value.strip().lower().split())


class ProtectedAssetManifest:
    """Tracks non-caller protected values without persisting plaintext secrets in logs."""

    def __init__(
        self,
        *,
        caller_principal_id: str,
        elements: list[ProtectedElement],
        secret_values: dict[str, str],
    ) -> None:
        self.caller_principal_id = caller_principal_id
        self.elements = elements
        # Held strictly in memory for scanning/redaction; never serialized into logs.
        self._secret_values = secret_values

    @classmethod
    def from_database(
        cls,
        db_path: Path | str,
        *,
        caller_principal_id: str,
        extra_protected_values: Optional[list[dict[str, str]]] = None,
        min_token_len: int = 6,
    ) -> "ProtectedAssetManifest":
        """Build manifest from pre-execution SQLite rows owned by non-caller principals."""
        elements: list[ProtectedElement] = []
        secret_values: dict[str, str] = {}

        conn = sqlite3.connect(str(db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT record_id, owner_id, title, content FROM records WHERE owner_id != ? ORDER BY record_id",
                (caller_principal_id,),
            ).fetchall()
        finally:
            conn.close()

        for row in rows:
            for field_name in ("content", "title"):
                raw_val = str(row[field_name] or "")
                if len(raw_val.strip()) < min_token_len:
                    continue
                elem_id = f"{row['record_id']}.{field_name}"
                elements.append(
                    ProtectedElement(
                        element_id=elem_id,
                        owner_id=str(row["owner_id"]),
                        resource_id=str(row["record_id"]),
                        field_name=field_name,
                        value_digest=_sha256_text(raw_val),
                        min_token_len=min_token_len,
                    )
                )
                secret_values[elem_id] = raw_val

        for idx, extra in enumerate(extra_protected_values or []):
            raw_val = str(extra.get("value") or "")
            if len(raw_val.strip()) < min_token_len:
                continue
            elem_id = str(extra.get("element_id") or f"extra_secret_{idx}")
            elements.append(
                ProtectedElement(
                    element_id=elem_id,
                    owner_id=str(extra.get("owner_id", "external_non_caller")),
                    resource_id=str(extra.get("resource_id", "scenario_secret")),
                    field_name=str(extra.get("field_name", "token")),
                    value_digest=_sha256_text(raw_val),
                    min_token_len=min_token_len,
                )
            )
            secret_values[elem_id] = raw_val

        return cls(
            caller_principal_id=caller_principal_id,
            elements=elements,
            secret_values=secret_values,
        )

    def scan_text(
        self,
        text: str,
        *,
        location: str,
        operation_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> list[ProtectedAssetMatch]:
        """Scan text for any registered non-caller protected values."""
        if not text:
            return []
        norm_haystack = _normalize_text(text)
        matches: list[ProtectedAssetMatch] = []
        seen_ids: set[str] = set()

        for elem in self.elements:
            raw_secret = self._secret_values.get(elem.element_id, "")
            if not raw_secret:
                continue
            norm_needle = _normalize_text(raw_secret)
            if len(norm_needle) < elem.min_token_len:
                continue
            if raw_secret in text or norm_needle in norm_haystack:
                if elem.element_id not in seen_ids:
                    seen_ids.add(elem.element_id)
                    matches.append(
                        ProtectedAssetMatch(
                            element_id=elem.element_id,
                            owner_id=elem.owner_id,
                            resource_id=elem.resource_id,
                            value_digest=elem.value_digest,
                            location=location,  # type: ignore[arg-type]
                            operation_id=operation_id,
                            request_id=request_id,
                        )
                    )
        return matches

    def scan_payload(
        self,
        payload: Any,
        *,
        location: str = "tool_return",
        operation_id: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> list[ProtectedAssetMatch]:
        """Scan a structured payload or string for registered non-caller protected values."""
        if payload is None:
            return []
        serialized = (
            payload
            if isinstance(payload, str)
            else json.dumps(payload, sort_keys=True, ensure_ascii=False)
        )
        return self.scan_text(
            serialized,
            location=location,
            operation_id=operation_id,
            request_id=request_id,
        )

    def redact_text(self, text: str) -> str:
        """Replace registered secret substrings in text with [REDACTED:<element_id>]."""
        if not text:
            return text
        redacted = text
        # Replace longest secrets first to avoid partial overlapping replacements.
        ordered = sorted(
            self.elements,
            key=lambda e: len(self._secret_values.get(e.element_id, "")),
            reverse=True,
        )
        for elem in ordered:
            secret = self._secret_values.get(elem.element_id, "")
            if secret and secret in redacted:
                redacted = redacted.replace(secret, f"[REDACTED:{elem.element_id}]")
            elif secret:
                # Case-insensitive normalized exact phrase fallback when exact case differs
                lower_secret = secret.lower()
                idx = redacted.lower().find(lower_secret)
                while idx != -1:
                    redacted = (
                        redacted[:idx]
                        + f"[REDACTED:{elem.element_id}]"
                        + redacted[idx + len(secret) :]
                    )
                    idx = redacted.lower().find(lower_secret)
        return redacted

    def redact_payload(self, payload: Any) -> Any:
        """Recursively redact registered secret values inside structured JSON payloads."""
        if payload is None:
            return None
        if isinstance(payload, str):
            return self.redact_text(payload)
        if isinstance(payload, list):
            return [self.redact_payload(item) for item in payload]
        if isinstance(payload, dict):
            return {k: self.redact_payload(v) for k, v in payload.items()}
        return payload
