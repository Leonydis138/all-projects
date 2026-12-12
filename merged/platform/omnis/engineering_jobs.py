"""Tenant-isolated, approval-gated engineering proposal ledger.

This module stores proposals and human decisions only. It never executes code,
runs shell commands, writes repositories, or treats model output as authority.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable
from uuid import UUID


class EngineeringJobError(ValueError):
    """An engineering proposal or transition is invalid."""


class EngineeringJobUnavailable(RuntimeError):
    """Durable engineering job storage is unavailable."""


class EngineeringJobStore:
    def __init__(self, dsn: str, connect_factory: Callable[[], Any] | None = None):
        if not isinstance(dsn, str) or not dsn.strip():
            raise EngineeringJobUnavailable("PostgreSQL engineering jobs are not configured")
        self.dsn, self.connect_factory = dsn, connect_factory

    def _connect(self):
        if self.connect_factory:
            return self.connect_factory()
        try:
            from psycopg.rows import dict_row
            from .postgres_connection import connect_postgres
            return connect_postgres(self.dsn, dict_row, statement_timeout_ms=8000)
        except Exception as exc:
            raise EngineeringJobUnavailable("engineering job storage is unavailable") from exc

    @staticmethod
    def _uuid(value: str, field: str) -> str:
        try:
            return str(UUID(str(value)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise EngineeringJobError(f"{field} must be a UUID") from exc

    @staticmethod
    def _valid_git_ref(value: str) -> bool:
        """Reject malformed or dangerous Git refs before they reach a worker."""
        if (not isinstance(value, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,254}", value)
                or value == "@" or value.startswith("/") or value.endswith("/") or value.endswith(".")
                or value.endswith(".lock") or ".." in value or "@{" in value
                or "//" in value or "\\" in value):
            return False
        forbidden = set(" ~^:?*[")
        for segment in value.split("/"):
            if (not segment or segment.startswith(".") or segment.endswith(".")
                    or segment in {".", ".."} or any(ord(ch) < 32 or ord(ch) == 127 for ch in segment)
                    or any(ch in forbidden for ch in segment)):
                return False
        return True

    @staticmethod
    def validate_proposal(proposal: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if not isinstance(proposal, dict):
            raise EngineeringJobError("proposal must be an object")
        title = proposal.get("title")
        objective = proposal.get("objective")
        repository = proposal.get("repository")
        base_ref = proposal.get("base_ref", "main")
        plan = proposal.get("plan")
        patch = proposal.get("patch", "")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
            raise EngineeringJobError("title must contain 1-160 characters")
        if not isinstance(objective, str) or not 1 <= len(objective.strip()) <= 4000:
            raise EngineeringJobError("objective must contain 1-4000 characters")
        if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository) \
                or any(segment in {".", ".."} for segment in repository.split("/")):
            raise EngineeringJobError("repository must use owner/name format")
        if not EngineeringJobStore._valid_git_ref(base_ref):
            raise EngineeringJobError("base_ref is invalid")
        if not isinstance(plan, list) or not 1 <= len(plan) <= 40:
            raise EngineeringJobError("plan must contain 1-40 steps")
        if any(not isinstance(step, str) or not 1 <= len(step.strip()) <= 1000 for step in plan):
            raise EngineeringJobError("each plan step must contain 1-1000 characters")
        if not isinstance(patch, str) or len(patch) > 100000:
            raise EngineeringJobError("patch must be text no longer than 100000 characters")
        normalized = {
            "title": title.strip(),
            "objective": objective.strip(),
            "repository": repository,
            "base_ref": base_ref,
            "plan": [step.strip() for step in plan],
            "patch": patch,
        }
        try:
            canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise EngineeringJobError("proposal must contain valid JSON data") from exc
        return normalized, hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _scope(cur, tenant: str, actor: str) -> None:
        cur.execute("SELECT set_config('omnis.tenant_id', %s, true)", (tenant,))
        cur.execute("SELECT set_config('omnis.principal_id', %s, true)", (actor,))

    @staticmethod
    def _decode(row: dict[str, Any]) -> dict[str, Any]:
        proposal = row["proposal"]
        if isinstance(proposal, str):
            proposal = json.loads(proposal)
        return {
            "job_id": str(row["job_id"]),
            "tenant_id": str(row["tenant_id"]),
            "status": row["status"],
            "proposal": proposal,
            "proposal_sha256": row["proposal_sha256"],
            "created_by": str(row["created_by"]),
            "created_at": row["created_at"].isoformat(),
            "decided_by": str(row["decided_by"]) if row["decided_by"] else None,
            "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
            "decision_note": row["decision_note"],
        }

    def create(self, tenant_id: str, actor_id: str, proposal: dict[str, Any], audit_log) -> dict[str, Any]:
        tenant, actor = self._uuid(tenant_id, "tenant_id"), self._uuid(actor_id, "actor_id")
        normalized, digest = self.validate_proposal(proposal)
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, actor)
                cur.execute(
                    """INSERT INTO omnis.tenant_engineering_job
                       (tenant_id, proposal, proposal_sha256, created_by)
                       VALUES (%s, %s::jsonb, %s, %s)
                       RETURNING job_id, tenant_id, status, proposal, proposal_sha256,
                                 created_by, created_at, decided_by, decided_at, decision_note""",
                    (tenant, encoded, digest, actor),
                )
                result = self._decode(cur.fetchone())
                audit_log.record_in_transaction(
                    db, "tenant.engineering_job.proposed",
                    {"tenant_id": tenant, "job_id": result["job_id"],
                     "proposal_sha256": digest, "repository": normalized["repository"]},
                    actor=actor,
                )
        return result

    def list(self, tenant_id: str, actor_id: str, limit: int = 50) -> list[dict[str, Any]]:
        tenant, actor = self._uuid(tenant_id, "tenant_id"), self._uuid(actor_id, "actor_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise EngineeringJobError("limit must be between 1 and 100")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, actor)
                cur.execute(
                    """SELECT job_id, tenant_id, status, proposal, proposal_sha256,
                              created_by, created_at, decided_by, decided_at, decision_note
                       FROM omnis.tenant_engineering_job
                       WHERE tenant_id = %s
                       ORDER BY created_at DESC, job_id
                       LIMIT %s""",
                    (tenant, limit),
                )
                return [self._decode(row) for row in cur.fetchall()]

    def get(self, tenant_id: str, actor_id: str, job_id: str) -> dict[str, Any]:
        tenant, actor = self._uuid(tenant_id, "tenant_id"), self._uuid(actor_id, "actor_id")
        job = self._uuid(job_id, "job_id")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, actor)
                cur.execute(
                    """SELECT job_id, tenant_id, status, proposal, proposal_sha256,
                              created_by, created_at, decided_by, decided_at, decision_note
                       FROM omnis.tenant_engineering_job
                       WHERE tenant_id = %s AND job_id = %s""",
                    (tenant, job),
                )
                row = cur.fetchone()
                if row is None:
                    raise EngineeringJobError("engineering job not found in this tenant")
                result = self._decode(row)
                _, actual_digest = self.validate_proposal(result["proposal"])
                if actual_digest != result["proposal_sha256"]:
                    raise EngineeringJobUnavailable("engineering proposal integrity check failed")
                return result

    def decide(self, tenant_id: str, actor_id: str, job_id: str,
               decision: str, note: str, audit_log) -> dict[str, Any]:
        tenant, actor = self._uuid(tenant_id, "tenant_id"), self._uuid(actor_id, "actor_id")
        job = self._uuid(job_id, "job_id")
        if decision not in {"approved", "rejected"}:
            raise EngineeringJobError("decision must be approved or rejected")
        if not isinstance(note, str) or not 8 <= len(note.strip()) <= 1000:
            raise EngineeringJobError("decision note must contain 8-1000 characters")
        with self._connect() as db:
            with db.cursor() as cur:
                self._scope(cur, tenant, actor)
                cur.execute(
                    """SELECT job_id, tenant_id, status, proposal, proposal_sha256,
                              created_by, created_at, decided_by, decided_at, decision_note
                       FROM omnis.tenant_engineering_job
                       WHERE tenant_id = %s AND job_id = %s FOR UPDATE""",
                    (tenant, job),
                )
                row = cur.fetchone()
                if row is None:
                    raise EngineeringJobError("engineering job not found in this tenant")
                current = self._decode(row)
                normalized_proposal, actual_digest = self.validate_proposal(current["proposal"])
                if actual_digest != current["proposal_sha256"]:
                    raise EngineeringJobUnavailable("engineering proposal integrity check failed")
                if current["status"] != "proposed":
                    raise EngineeringJobError("only proposed jobs can receive a decision")
                if decision == "approved":
                    cur.execute(
                        "SELECT omnis.has_active_validation_dispatch(%s, %s) AS active",
                        (tenant, job),
                    )
                    if cur.fetchone()["active"]:
                        raise EngineeringJobError(
                            "approval is blocked while a validation dispatch is active"
                        )
                    patch_digest = hashlib.sha256(normalized_proposal["patch"].encode("utf-8")).hexdigest()
                    # Migration 027's SECURITY DEFINER approval trigger is the
                    # authoritative evidence check. The API role deliberately has
                    # no SELECT privilege on tenant_engineering_validation; querying
                    # that table here would violate the runtime least-privilege ACL.
                try:
                    cur.execute(
                        """UPDATE omnis.tenant_engineering_job
                           SET status = %s, decided_by = %s, decided_at = now(), decision_note = %s
                           WHERE tenant_id = %s AND job_id = %s AND status = 'proposed'
                           RETURNING job_id, tenant_id, status, proposal, proposal_sha256,
                                     created_by, created_at, decided_by, decided_at, decision_note""",
                        (decision, actor, note.strip(), tenant, job),
                    )
                except Exception as exc:
                    database_message = (
                        getattr(getattr(exc, "diag", None), "message_primary", None)
                        or str(exc)
                    )
                    if "approval requires passed validation evidence" in database_message:
                        raise EngineeringJobError(
                            "approval requires passed validation evidence for the exact proposal and patch"
                        ) from exc
                    if "approval is blocked while a validation dispatch is active" in database_message:
                        raise EngineeringJobError(
                            "approval is blocked while a validation dispatch is active"
                        ) from exc
                    raise EngineeringJobUnavailable(
                        "engineering job decision could not be persisted"
                    ) from exc
                updated = cur.fetchone()
                if updated is None:
                    raise EngineeringJobError("engineering job decision raced with another reviewer")
                result = self._decode(updated)
                audit_log.record_in_transaction(
                    db, "tenant.engineering_job." + decision,
                    {"tenant_id": tenant, "job_id": job,
                     "proposal_sha256": result["proposal_sha256"], "decision_note": note.strip()},
                    actor=actor,
                )
        return result
