"""Tenant-scoped authorization of CircleCI OIDC identities for OMNIS attempts.

The dispatch ledger supplies the expected pipeline UUID. OIDC claims never
select a tenant, principal, attempt, or pipeline. CircleCI API lineage must
prove that the signed workflow and job belong to that persisted pipeline.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping
from uuid import UUID

from .circleci_lineage import CircleCIPipelineLineageVerifier, CircleCILineageError


class CircleCIAttemptAuthorizationError(ValueError):
    """A CircleCI workload identity is not authorized for this OMNIS attempt."""


class CircleCIAttemptAuthorizationUnavailable(RuntimeError):
    """The trusted database or CircleCI lineage service could not authorize the attempt."""


def _uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise CircleCIAttemptAuthorizationError(f"{field} is not a canonical UUID")
    try:
        normalized = str(UUID(value))
    except (TypeError, ValueError, AttributeError):
        raise CircleCIAttemptAuthorizationError(f"{field} is not a canonical UUID") from None
    if normalized != value:
        raise CircleCIAttemptAuthorizationError(f"{field} is not a canonical UUID")
    return normalized


class PostgresCircleCIAttemptAuthorizer:
    """Authorize one verified identity against the tenant/principal persisted on its dispatch.

    The caller constructs this object per request only after the trusted scope
    resolver returns the active principal for the persisted attempt. Project
    and worker identity remain pinned by server-side configuration.
    """

    def __init__(
        self,
        *,
        ledger: Any,
        get_json: Callable[..., Mapping[str, Any]],
        tenant_id: str,
        principal_id: str,
        worker_id: str,
        expected_job_name: str,
        expected_project_slug: str | None = None,
        max_pages: int = 10,
    ) -> None:
        if not callable(getattr(ledger, "get", None)):
            raise ValueError("CircleCI dispatch ledger must provide get")
        self.tenant_id = _uuid(tenant_id, "tenant_id")
        self.principal_id = _uuid(principal_id, "principal_id")
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise ValueError("worker_id is invalid")
        if (not isinstance(expected_job_name, str) or not expected_job_name
                or expected_job_name != expected_job_name.strip()
                or len(expected_job_name) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in expected_job_name)):
            raise ValueError("expected_job_name is invalid")
        self.ledger = ledger
        self.get_json = get_json
        self.worker_id = worker_id
        if expected_project_slug is not None and (
            not isinstance(expected_project_slug, str)
            or not expected_project_slug
            or len(expected_project_slug) > 512
            or expected_project_slug.startswith("/")
            or expected_project_slug.endswith("/")
        ):
            raise ValueError("expected_project_slug is invalid")
        self.expected_job_name = expected_job_name
        self.expected_project_slug = expected_project_slug
        self.max_pages = max_pages

    def __call__(self, identity: Any, attempt_id: str) -> str | None:
        attempt = _uuid(attempt_id, "attempt_id")
        try:
            try:
                row = self.ledger.get(
                    tenant_id=self.tenant_id,
                    principal_id=self.principal_id,
                    attempt_id=attempt,
                )
            except Exception:
                raise CircleCIAttemptAuthorizationUnavailable(
                    "CircleCI attempt authorization lookup is unavailable"
                ) from None
            if not isinstance(row, Mapping):
                raise CircleCIAttemptAuthorizationError("dispatch record is malformed")
            if row.get("tenant_id") != self.tenant_id or row.get("attempt_id") != attempt:
                raise CircleCIAttemptAuthorizationError("dispatch record scope does not match")
            if row.get("principal_id") != self.principal_id:
                raise CircleCIAttemptAuthorizationError("dispatch principal scope does not match")
            assigned_worker = row.get("worker_id")
            if not isinstance(assigned_worker, str) or assigned_worker != self.worker_id:
                raise CircleCIAttemptAuthorizationError(
                    "dispatch worker does not match the configured trusted identity"
                )
            if row.get("state") != "triggered":
                raise CircleCIAttemptAuthorizationError("attempt has no confirmed CircleCI pipeline")
            if row.get("parent_attempt_state") not in {"published", "running"}:
                raise CircleCIAttemptAuthorizationError(
                    "parent validation attempt is terminal, abandoned, or not active"
                )
            project_id = _uuid(row.get("circleci_project_id"), "persisted CircleCI project ID")
            pipeline_id = _uuid(row.get("circleci_pipeline_id"), "persisted CircleCI pipeline ID")
            identity_project = _uuid(getattr(identity, "project_id", None), "OIDC project ID")
            if identity_project != project_id:
                raise CircleCIAttemptAuthorizationError("OIDC project does not match the persisted dispatch")
            project_slug = row.get("circleci_project_slug")
            if not isinstance(project_slug, str) or not project_slug:
                raise CircleCIAttemptAuthorizationError("persisted CircleCI project slug is invalid")
            if self.expected_project_slug is not None and project_slug != self.expected_project_slug:
                raise CircleCIAttemptAuthorizationError(
                    "persisted CircleCI project slug does not match configured project"
                )
            verifier = CircleCIPipelineLineageVerifier(
                get_json=self.get_json,
                expected_project_slug=project_slug,
                max_pages=self.max_pages,
                expected_job_name=self.expected_job_name,
                require_running_job=True,
            )
            verifier.verify(pipeline_id=pipeline_id, identity=identity)
            return self.worker_id
        except (CircleCIAttemptAuthorizationError, CircleCIAttemptAuthorizationUnavailable):
            raise
        except CircleCILineageError as exc:
            raise CircleCIAttemptAuthorizationError(
                "CircleCI pipeline/workflow/job lineage was not proven"
            ) from exc
        except Exception:
            raise CircleCIAttemptAuthorizationUnavailable(
                "CircleCI attempt authorization is unavailable"
            ) from None
