"""Collector-side persistence for cryptographically verified worker results."""
from __future__ import annotations
import json
from datetime import datetime
from typing import Any, Callable, Mapping
from uuid import UUID
from .validation_protocol import ValidationProtocolError, canonical_json, sha256_hex, verify_result

class ValidationEvidenceError(ValueError):
    """A verified validation result cannot be safely persisted."""

class PostgresValidationEvidenceCollector:
    """Persist verified results using a dedicated, tenant-scoped collector DSN."""
    def __init__(self, dsn: str, *, trusted_scheduler_keys: Mapping[str, bytes],
                 trusted_worker_keys: Mapping[str, bytes], trusted_worker_ids: Mapping[str, str],
                 allowed_profiles: Mapping[str, Mapping[str, str]], expected_audience: str | Mapping[str, str], collector_principal_id: str,
                 connect_factory: Callable[[], Any] | None = None) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("collector DSN must be a non-empty PostgreSQL connection string")
        if isinstance(expected_audience, str):
            if not expected_audience.strip():
                raise ValueError("expected_audience is required")
        elif not isinstance(expected_audience, Mapping) or not expected_audience:
            raise ValueError("expected_audience must be a worker audience or trusted key-to-worker mapping")
        self.dsn = dsn
        self.trusted_scheduler_keys = trusted_scheduler_keys
        self.trusted_worker_keys = trusted_worker_keys
        self.trusted_worker_ids = trusted_worker_ids
        self.allowed_profiles = allowed_profiles
        self.expected_audience = expected_audience
        self.collector_principal_id = self._uuid(collector_principal_id, "collector_principal_id")
        self._connect_factory = connect_factory

    def _connect(self):
        if self._connect_factory is not None:
            return self._connect_factory()
        from psycopg.rows import dict_row
        from .postgres_connection import connect_postgres
        return connect_postgres(self.dsn, dict_row, statement_timeout_ms=10_000)

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValidationEvidenceError(f"{field} must be a UUID") from exc

    def record_verified_result(self, *, manifest_document: dict[str, Any],
                               result_document: dict[str, Any], tenant_id: str,
                               job_id: str, audit_log) -> dict[str, Any]:
        """Verify both signatures, then append one immutable result per attempt."""
        tenant = self._uuid(tenant_id, "tenant_id")
        job = self._uuid(job_id, "job_id")
        actor = self.collector_principal_id
        manifest = manifest_document.get("payload") if isinstance(manifest_document, dict) else None
        if not isinstance(manifest, dict):
            raise ValidationEvidenceError("signed manifest payload is required")
        try:
            verified = verify_result(
                result_document, self.trusted_worker_keys,
                manifest_document=manifest_document,
                trusted_scheduler_keys=self.trusted_scheduler_keys,
                trusted_worker_ids=self.trusted_worker_ids,
                expected_audience=self.expected_audience,
                allowed_profiles=self.allowed_profiles,
            )
        except ValidationProtocolError as exc:
            raise ValidationEvidenceError("worker result or scheduler manifest verification failed") from exc
        if manifest["tenant_id"] != tenant or manifest["job_id"] != job:
            raise ValidationEvidenceError("signed manifest tenant/job binding does not match the persistence request")
        status = verified["status"] if verified["status"] in {"passed", "failed", "blocked"} else "blocked"
        started = datetime.fromisoformat(verified["started_at"].replace("Z", "+00:00"))
        completed = datetime.fromisoformat(verified["completed_at"].replace("Z", "+00:00"))
        report = {
            "schema": "omnis-verified-validation-evidence-v1",
            "manifest_document": manifest_document,
            "result_document": result_document,
            "manifest_sha256": sha256_hex(canonical_json(manifest_document)),
            "result_sha256": sha256_hex(canonical_json(result_document)),
            "verification": {"signature_verified": True, "worker_identity_verified": True,
                             "manifest_binding_verified": True, "profile_allowlist_verified": True,
                             "audience_verified": True},
        }
        report_json = json.dumps(report, sort_keys=True, separators=(",", ":"),
                                 ensure_ascii=False, allow_nan=False)
        if len(report_json.encode("utf-8")) > 262_144:
            raise ValidationEvidenceError("signed validation evidence exceeds the database report limit")
        with self._connect() as db:
            with db.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant,))
                cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor,))
                lock_key = f"omnis.validation-evidence:{tenant}:{verified['attempt_id']}"
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,))
                manifest_digest = report["manifest_sha256"]
                cur.execute(
                    """SELECT state, worker_id, manifest_sha256, job_id
                       FROM omnis.tenant_validation_dispatch
                       WHERE tenant_id=%s AND attempt_id=%s
                       FOR UPDATE""",
                    (tenant, verified["attempt_id"]),
                )
                dispatch = cur.fetchone()
                if dispatch is None:
                    raise ValidationEvidenceError("validation attempt has no durable dispatch record")
                if (str(dispatch["job_id"]) != job
                        or dispatch["worker_id"] != verified["worker_id"]
                        or dispatch["manifest_sha256"].strip() != manifest_digest):
                    raise ValidationEvidenceError("worker result does not match the persisted dispatch identity")
                cur.execute(
                    """SELECT validation_id, job_id, proposal_sha256, patch_sha256, status, runner_id, runner_version, report
                       FROM omnis.tenant_engineering_validation
                       WHERE tenant_id = %s
                         AND report->>'schema' = 'omnis-verified-validation-evidence-v1'
                         AND report->'result_document'->'payload'->>'attempt_id' = %s
                       LIMIT 1""", (tenant, verified["attempt_id"]))
                existing = cur.fetchone()
                if dispatch["state"] in {"passed", "failed", "blocked"} and existing is not None:
                    stored_report = existing["report"]
                    if isinstance(stored_report, str):
                        stored_report = json.loads(stored_report)
                    if (str(existing["job_id"]) != job
                            or existing["proposal_sha256"].strip() != manifest["proposal_sha256"]
                            or existing["patch_sha256"].strip() != manifest["patch_sha256"]
                            or existing["runner_id"] != verified["worker_id"]
                            or existing["runner_version"] != manifest["profile_version"]
                            or stored_report != report):
                        raise ValidationEvidenceError("attempt_id is already bound to different validation evidence")
                    if dispatch["state"] != existing["status"]:
                        raise ValidationEvidenceError("dispatch terminal state does not match stored validation evidence")
                    return {"validation_id": str(existing["validation_id"]), "tenant_id": tenant,
                            "job_id": job, "attempt_id": verified["attempt_id"],
                            "status": existing["status"], "idempotent_replay": True}
                if dispatch["state"] != "running":
                    raise ValidationEvidenceError("worker result is not collectable from the dispatch's current state")
                cur.execute(
                    """INSERT INTO omnis.tenant_engineering_validation
                       (tenant_id, job_id, proposal_sha256, patch_sha256, status, runner_id,
                        runner_version, actor_id, started_at, completed_at, report, report_sha256)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
                         encode(public.digest(convert_to((%s::jsonb)::text, 'UTF8'), 'sha256'), 'hex'))
                       RETURNING validation_id""",
                    (tenant, job, manifest["proposal_sha256"], manifest["patch_sha256"],
                     status, verified["worker_id"], manifest["profile_version"], actor,
                     started, completed, report_json, report_json))
                validation_id = str(cur.fetchone()["validation_id"])
                audit_log.record_in_transaction(
                    db, "tenant.engineering.validation.verified",
                    {"tenant_id": tenant, "job_id": job, "validation_id": validation_id,
                     "attempt_id": verified["attempt_id"], "proposal_sha256": manifest["proposal_sha256"],
                     "patch_sha256": manifest["patch_sha256"], "result_sha256": report["result_sha256"],
                     "status": status, "worker_id": verified["worker_id"]}, actor=actor)
                cur.execute(
                    """UPDATE omnis.tenant_validation_dispatch
                       SET state=%s, completed_at=%s
                       WHERE tenant_id=%s AND attempt_id=%s AND state='running'
                       RETURNING dispatch_id""",
                    (status, completed, tenant, verified["attempt_id"]),
                )
                if cur.fetchone() is None:
                    raise ValidationEvidenceError("dispatch state changed before evidence could be committed")
        return {"validation_id": validation_id, "tenant_id": tenant, "job_id": job,
                "attempt_id": verified["attempt_id"], "status": status, "idempotent_replay": False}
