"""Tenant-scoped PostgreSQL adapter for CircleCI per-attempt dispatch records."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID

from .circleci_pipeline_trigger import CIRCLECI_WORKER_COST_ACK, _fingerprint, _ref


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PROJECT_SLUG = re.compile(r"^(gh|github|bitbucket|bb|circleci)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SOURCE = re.compile(r"^(?:github\\.com|bitbucket\\.org)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class CircleCIPipelineDispatchLedgerError(ValueError):
    """Malformed or conflicting CircleCI dispatch ledger operation."""


class PostgresCircleCIPipelineDispatchLedger:
    """PostgreSQL persistence using the isolated scheduler role and forced RLS."""

    def __init__(self, dsn: str, *, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise CircleCIPipelineDispatchLedgerError("CircleCI dispatch ledger DSN is required")
        self.dsn = dsn
        self.connect_factory = connect_factory

    def _connect(self):
        if self.connect_factory is not None:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=5000)
        except Exception:
            raise RuntimeError("CircleCI dispatch ledger is unavailable") from None

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        if not isinstance(value, str):
            raise CircleCIPipelineDispatchLedgerError(f"{field} must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError):
            raise CircleCIPipelineDispatchLedgerError(f"{field} must be a canonical UUID") from None
        if normalized != value:
            raise CircleCIPipelineDispatchLedgerError(f"{field} must be a canonical UUID")
        return normalized

    @staticmethod
    def _scope(cur, tenant_id: str, principal_id: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant_id,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (principal_id,))

    @staticmethod
    def _dict(row: Any) -> dict[str, Any]:
        if not isinstance(row, dict):
            raise CircleCIPipelineDispatchLedgerError("database returned an invalid dispatch record")
        for key in ("dispatch_id", "tenant_id", "principal_id", "attempt_id", "circleci_project_id",
                    "pipeline_definition_id", "circleci_pipeline_id"):
            if row.get(key) is not None:
                row[key] = str(row[key])
        if row.get("snapshot_sha256") is not None:
            row["snapshot_sha256"] = str(row["snapshot_sha256"]).strip()
        if row.get("patch_sha256") is not None:
            row["patch_sha256"] = str(row["patch_sha256"]).strip()
        if row.get("request_fingerprint") is not None:
            row["request_fingerprint"] = str(row["request_fingerprint"]).strip()
        return row

    @staticmethod
    def _request_body(*, attempt_id: str, snapshot_sha256: str, patch_sha256: str,
                      definition_id: str, checkout_ref: str, config_ref: str) -> dict[str, Any]:
        checkout_kind, checkout_value = _ref(checkout_ref, "checkout_ref")
        config_kind, config_value = _ref(config_ref, "config_ref")
        return {
            "definition_id": definition_id,
            "config": {config_kind: config_value},
            "checkout": {checkout_kind: checkout_value},
            "parameters": {
                "omnis_attempt_id": attempt_id,
                "omnis_snapshot_sha256": snapshot_sha256,
                "omnis_patch_sha256": patch_sha256,
                "run_omnis_circleci_attempt": True,
                "confirm_omnis_circleci_attempt_costs": CIRCLECI_WORKER_COST_ACK,
            },
        }

    def prepare(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                project_id: str, project_slug: str, pipeline_definition_id: str,
                checkout_source: str, checkout_ref: str, config_source: str,
                config_ref: str, snapshot_sha256: str, patch_sha256: str) -> dict[str, Any]:
        """Insert the immutable prepared mapping; duplicate tenant/attempt fails closed."""
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        project = self._uuid(project_id, "project_id")
        definition = self._uuid(pipeline_definition_id, "pipeline_definition_id")
        if not isinstance(project_slug, str) or not _PROJECT_SLUG.fullmatch(project_slug):
            raise CircleCIPipelineDispatchLedgerError("CircleCI project slug is invalid")
        for value, field in ((checkout_source, "checkout_source"), (config_source, "config_source")):
            if not isinstance(value, str) or not _SOURCE.fullmatch(value):
                raise CircleCIPipelineDispatchLedgerError(f"{field} is invalid")
        for value, field in ((snapshot_sha256, "snapshot_sha256"), (patch_sha256, "patch_sha256")):
            if not isinstance(value, str) or not _SHA256.fullmatch(value):
                raise CircleCIPipelineDispatchLedgerError(f"{field} must be lowercase SHA-256 hex")
        body = self._request_body(
            attempt_id=attempt, snapshot_sha256=snapshot_sha256,
            patch_sha256=patch_sha256, definition_id=definition,
            checkout_ref=checkout_ref, config_ref=config_ref,
        )
        fingerprint = _fingerprint(body)
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """INSERT INTO omnis.tenant_circleci_pipeline_dispatch
                       (tenant_id, principal_id, attempt_id, circleci_project_id, circleci_project_slug,
                        pipeline_definition_id, checkout_source, checkout_ref,
                        config_source, config_ref, snapshot_sha256, patch_sha256,
                        request_fingerprint)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING dispatch_id, tenant_id, principal_id, attempt_id, circleci_project_id,
                         circleci_project_slug, pipeline_definition_id, checkout_source,
                         checkout_ref, config_source, config_ref, snapshot_sha256,
                         patch_sha256, request_fingerprint, state, circleci_pipeline_id,
                         failure_code, created_at, triggering_at, triggered_at""",
                    (tenant, principal, attempt, project, project_slug, definition, checkout_source,
                     checkout_ref, config_source, config_ref, snapshot_sha256,
                     patch_sha256, fingerprint),
                )
                row = cur.fetchone()
        return self._dict(row)

    def get(self, *, tenant_id: str, principal_id: str, attempt_id: str) -> dict[str, Any]:
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    """SELECT dispatch.dispatch_id, dispatch.tenant_id, dispatch.principal_id, dispatch.attempt_id,
                         dispatch.circleci_project_id, dispatch.circleci_project_slug,
                         dispatch.pipeline_definition_id, dispatch.checkout_source,
                         dispatch.checkout_ref, dispatch.config_source, dispatch.config_ref,
                         dispatch.snapshot_sha256, dispatch.patch_sha256,
                         dispatch.request_fingerprint, dispatch.state,
                         dispatch.circleci_pipeline_id, dispatch.failure_code,
                         dispatch.created_at, dispatch.triggering_at, dispatch.triggered_at,
                         parent.worker_id, parent.state AS parent_attempt_state
                       FROM omnis.tenant_circleci_pipeline_dispatch AS dispatch
                       JOIN omnis.tenant_validation_dispatch AS parent
                         ON parent.tenant_id = dispatch.tenant_id
                        AND parent.attempt_id = dispatch.attempt_id
                       WHERE dispatch.tenant_id=%s AND dispatch.attempt_id=%s""",
                    (tenant, attempt),
                )
                row = cur.fetchone()
                if row is None:
                    raise CircleCIPipelineDispatchLedgerError("CircleCI dispatch attempt does not exist")
        return self._dict(row)

    def _transition(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                    expected_state: str, next_state: str, timestamp_column: str,
                    pipeline_id: str | None = None, failure_code: str | None = None) -> dict[str, Any]:
        tenant = self._uuid(tenant_id, "tenant_id")
        principal = self._uuid(principal_id, "principal_id")
        attempt = self._uuid(attempt_id, "attempt_id")
        if timestamp_column not in {None, "triggering_at", "triggered_at"}:
            raise CircleCIPipelineDispatchLedgerError("invalid CircleCI dispatch timestamp column")
        if failure_code is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", failure_code):
            raise CircleCIPipelineDispatchLedgerError("failure_code is invalid")
        pipeline = self._uuid(pipeline_id, "pipeline_id") if pipeline_id is not None else None
        now = datetime.now(timezone.utc)
        assignments = ["state=%s"]
        params: list[Any] = [next_state]
        if timestamp_column is not None:
            assignments.append(f"{timestamp_column}=%s")
            params.append(now)
        if pipeline is not None:
            assignments.append("circleci_pipeline_id=%s")
            params.append(pipeline)
        if failure_code is not None:
            assignments.append("failure_code=%s")
            params.append(failure_code)
        params.extend([tenant, attempt, expected_state])
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, principal)
                cur.execute(
                    f"""UPDATE omnis.tenant_circleci_pipeline_dispatch
                        SET {", ".join(assignments)}
                        WHERE tenant_id=%s AND attempt_id=%s AND state=%s
                        RETURNING dispatch_id, tenant_id, principal_id, attempt_id, circleci_project_id,
                          circleci_project_slug, pipeline_definition_id, checkout_source,
                          checkout_ref, config_source, config_ref, snapshot_sha256,
                          patch_sha256, request_fingerprint, state, circleci_pipeline_id,
                          failure_code, created_at, triggering_at, triggered_at""",
                    tuple(params),
                )
                row = cur.fetchone()
                if row is None:
                    raise CircleCIPipelineDispatchLedgerError(
                        f"CircleCI dispatch transition conflict: expected {expected_state}"
                    )
        return self._dict(row)

    def begin_trigger(self, *, tenant_id: str, principal_id: str, attempt_id: str):
        return self._transition(
            tenant_id=tenant_id, principal_id=principal_id, attempt_id=attempt_id,
            expected_state="prepared", next_state="triggering", timestamp_column="triggering_at",
        )

    def mark_triggered(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                       pipeline_id: str):
        return self._transition(
            tenant_id=tenant_id, principal_id=principal_id, attempt_id=attempt_id,
            expected_state="triggering", next_state="triggered", timestamp_column="triggered_at",
            pipeline_id=pipeline_id,
        )

    def mark_rejected(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                      failure_code: str):
        return self._transition(
            tenant_id=tenant_id, principal_id=principal_id, attempt_id=attempt_id,
            expected_state="triggering", next_state="rejected", timestamp_column=None,
            failure_code=failure_code,
        )

    def mark_uncertain(self, *, tenant_id: str, principal_id: str, attempt_id: str,
                       failure_code: str):
        return self._transition(
            tenant_id=tenant_id, principal_id=principal_id, attempt_id=attempt_id,
            expected_state="triggering", next_state="uncertain", timestamp_column=None,
            failure_code=failure_code,
        )
