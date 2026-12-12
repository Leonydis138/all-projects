"""One-shot, fail-closed CircleCI pipeline trigger for persisted OMNIS attempts.

The adapter deliberately accepts a tenant-scoped ledger record, not caller-
supplied project/attempt metadata. HTTP transport is injectable for tests; the
production transport uses HTTPS, bounded timeouts, no redirects, and no retries.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Mapping
from urllib.parse import quote
from uuid import UUID


_API_ROOT = "https://circleci.com/api/v2"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_PROJECT_SLUG = re.compile(r"^(gh|github|bitbucket|bb|circleci)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SOURCE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_MAX_RESPONSE_BYTES = 16 * 1024

CIRCLECI_WORKER_COST_ACK = "I_CONFIRMED_CIRCLECI_FREE_CREDITS"


class CircleCIPipelineTriggerError(RuntimeError):
    """CircleCI trigger was rejected or its outcome cannot safely be retried."""

    def __init__(self, message: str, *, attempt_id: str, outcome_uncertain: bool):
        super().__init__(message)
        self.attempt_id = attempt_id
        self.outcome_uncertain = outcome_uncertain


def _uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a canonical UUID")
    try:
        normalized = str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"{field} must be a canonical UUID") from exc
    if normalized != value:
        raise ValueError(f"{field} must be a canonical UUID")
    return normalized


def _ref(value: Any, field: str) -> tuple[str, str]:
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError(f"{field} must be a bounded Git ref")
    if value.startswith("refs/heads/"):
        branch = value[len("refs/heads/"):]
        kind = "branch"
    elif value.startswith("refs/tags/"):
        branch = value[len("refs/tags/"):]
        kind = "tag"
    else:
        raise ValueError(f"{field} must be a refs/heads or refs/tags ref")
    # Match Git ref-format safety rules before this value reaches CircleCI.
    # Validate each path component because refs are hierarchical.
    components = branch.split("/")
    forbidden = ("\\", " ", "~", "^", ":", "?", "*", "[", "]")
    if (
        not branch
        or branch == "@"
        or branch.startswith("/")
        or branch.endswith(("/", "."))
        or "//" in branch
        or ".." in branch
        or "@{" in branch
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in branch)
        or any(ch in branch for ch in forbidden)
        or any(
            not component
            or component.startswith(".")
            or component.endswith(".")
            or component.lower().endswith(".lock")
            for component in components
        )
    ):
        raise ValueError(f"{field} is invalid")
    return kind, branch


def _fingerprint(body: Mapping[str, Any]) -> str:
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


class CircleCIPipelineTrigger:
    """Trigger exactly one CircleCI pipeline for one persisted prepared attempt.

    Ledger contract:
      get(tenant_id, principal_id, attempt_id)
      begin_trigger(tenant_id, principal_id, attempt_id) -> persisted triggering row
      mark_triggered(..., pipeline_id)
      mark_rejected(..., failure_code)
      mark_uncertain(..., failure_code)

    No network request is made until begin_trigger has committed. Every failure
    after that point is terminal/non-retryable for this attempt.
    """

    def __init__(
        self,
        *,
        ledger: Any,
        project_slug: str,
        project_id: str,
        pipeline_definition_id: str,
        checkout_source: str,
        checkout_ref: str,
        config_source: str,
        config_ref: str,
        api_token: str,
        transport: Callable[..., tuple[int, bytes]] | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        if not callable(getattr(ledger, "get", None)):
            raise ValueError("CircleCI dispatch ledger must provide get")
        for method in ("begin_trigger", "mark_triggered", "mark_rejected", "mark_uncertain"):
            if not callable(getattr(ledger, method, None)):
                raise ValueError(f"CircleCI dispatch ledger must provide {method}")
        if not isinstance(project_slug, str) or not _PROJECT_SLUG.fullmatch(project_slug):
            raise ValueError("CircleCI project slug is invalid")
        self.project_id = _uuid(project_id, "project_id")
        self.pipeline_definition_id = _uuid(pipeline_definition_id, "pipeline_definition_id")
        if not isinstance(checkout_source, str) or not _SOURCE.fullmatch(checkout_source):
            raise ValueError("checkout_source is invalid")
        if not isinstance(config_source, str) or not _SOURCE.fullmatch(config_source):
            raise ValueError("config_source is invalid")
        self.checkout_source = checkout_source
        self.config_source = config_source
        self.checkout_ref = checkout_ref
        self.config_ref = config_ref
        _ref(checkout_ref, "checkout_ref")
        _ref(config_ref, "config_ref")
        if not isinstance(api_token, str) or not 1 <= len(api_token) <= 4096 or api_token.strip() != api_token:
            raise ValueError("CircleCI API token is missing or malformed")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 1 <= timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be between 1 and 30")
        self.project_slug = project_slug
        self.api_token = api_token
        self.transport = transport or self._https_transport
        self.timeout_seconds = float(timeout_seconds)

    def _https_transport(self, *, url: str, headers: Mapping[str, str],
                         json_body: Mapping[str, Any], timeout: float) -> tuple[int, bytes]:
        try:
            import httpx
            with httpx.Client(timeout=timeout, follow_redirects=False, verify=True) as client:
                with client.stream("POST", url, headers=dict(headers), json=dict(json_body)) as response:
                    chunks = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise ValueError("response_too_large")
                        chunks.append(chunk)
                    return response.status_code, b"".join(chunks)
        except Exception:
            # Do not expose transport exception text; it may contain request details.
            raise RuntimeError("circleci_transport_failure") from None

    @staticmethod
    def _row_matches(row: Any, *, tenant: str, attempt: str, expected: Mapping[str, str]) -> bool:
        if not isinstance(row, Mapping):
            return False
        fields = {
            "tenant_id": tenant,
            "attempt_id": attempt,
            "circleci_project_id": expected["project_id"],
            "circleci_project_slug": expected["project_slug"],
            "pipeline_definition_id": expected["definition_id"],
            "checkout_source": expected["checkout_source"],
            "checkout_ref": expected["checkout_ref"],
            "config_source": expected["config_source"],
            "config_ref": expected["config_ref"],
            "snapshot_sha256": expected["snapshot_sha256"],
            "patch_sha256": expected["patch_sha256"],
            "request_fingerprint": expected["request_fingerprint"],
        }
        return row.get("state") == "prepared" and all(
            str(row.get(key, "")).strip() == value for key, value in fields.items()
        )

    def trigger_prepared(self, *, tenant_id: str, principal_id: str, attempt_id: str) -> dict[str, str]:
        tenant = _uuid(tenant_id, "tenant_id")
        principal = _uuid(principal_id, "principal_id")
        attempt = _uuid(attempt_id, "attempt_id")
        row = self.ledger.get(tenant_id=tenant, principal_id=principal, attempt_id=attempt)
        if not isinstance(row, Mapping) or row.get("state") != "prepared":
            raise CircleCIPipelineTriggerError(
                "only a persisted prepared CircleCI dispatch can be triggered",
                attempt_id=attempt, outcome_uncertain=False,
            )
        snapshot = row.get("snapshot_sha256")
        patch = row.get("patch_sha256")
        if not isinstance(snapshot, str) or not _SHA256.fullmatch(snapshot):
            raise ValueError("persisted snapshot digest is invalid")
        if not isinstance(patch, str) or not _SHA256.fullmatch(patch):
            raise ValueError("persisted patch digest is invalid")
        expected = {
            "project_id": self.project_id,
            "project_slug": self.project_slug,
            "definition_id": self.pipeline_definition_id,
            "checkout_source": self.checkout_source,
            "checkout_ref": self.checkout_ref,
            "config_source": self.config_source,
            "config_ref": self.config_ref,
            "snapshot_sha256": snapshot,
            "patch_sha256": patch,
        }
        checkout_kind, checkout_value = _ref(self.checkout_ref, "checkout_ref")
        config_kind, config_value = _ref(self.config_ref, "config_ref")
        body = {
            "definition_id": self.pipeline_definition_id,
            "config": {config_kind: config_value},
            "checkout": {checkout_kind: checkout_value},
            "parameters": {
                "omnis_attempt_id": attempt,
                "omnis_snapshot_sha256": snapshot,
                "omnis_patch_sha256": patch,
                "run_omnis_circleci_attempt": True,
                "confirm_omnis_circleci_attempt_costs": CIRCLECI_WORKER_COST_ACK,
            },
        }
        fingerprint = _fingerprint(body)
        expected["request_fingerprint"] = fingerprint
        if not self._row_matches(row, tenant=tenant, attempt=attempt, expected=expected):
            raise CircleCIPipelineTriggerError(
                "persisted CircleCI dispatch does not match operator-pinned trigger configuration",
                attempt_id=attempt, outcome_uncertain=False,
            )

        # Commit the reservation before external I/O. The returned row is authoritative.
        reserved = self.ledger.begin_trigger(
            tenant_id=tenant, principal_id=principal, attempt_id=attempt
        )
        if not self._row_matches({**dict(reserved), "state": "prepared"},
                                 tenant=tenant, attempt=attempt, expected=expected):
            # The ledger must return the immutable fields from its UPDATE ... RETURNING.
            raise CircleCIPipelineTriggerError(
                "persisted CircleCI reservation identity changed; no request was sent",
                attempt_id=attempt, outcome_uncertain=False,
            )
        if reserved.get("state") != "triggering":
            raise CircleCIPipelineTriggerError(
                "CircleCI reservation did not enter triggering state; no request was sent",
                attempt_id=attempt, outcome_uncertain=False,
            )

        parts = self.project_slug.split("/")
        url = _API_ROOT + "/project/" + "/".join(quote(part, safe="") for part in parts) + "/pipeline/run"
        try:
            status, raw = self.transport(
                url=url,
                headers={
                    "Authorization": "Bearer " + self.api_token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json_body=body,
                timeout=self.timeout_seconds,
            )
            if not isinstance(status, int) or isinstance(status, bool) or not isinstance(raw, bytes):
                raise ValueError("malformed_transport_response")
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("response_too_large")
        except Exception:
            try:
                self.ledger.mark_uncertain(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code="transport_outcome_unknown",
                )
            except Exception:
                pass
            raise CircleCIPipelineTriggerError(
                "CircleCI trigger transport outcome is unknown; do not retry this attempt",
                attempt_id=attempt, outcome_uncertain=True,
            ) from None

        if status in {400, 401, 403, 404, 422}:
            code = f"circleci_rejected_{status}"
            try:
                self.ledger.mark_rejected(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code=code,
                )
            except Exception:
                raise CircleCIPipelineTriggerError(
                    "CircleCI rejected the request but rejection persistence failed; operator reconciliation required",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from None
            raise CircleCIPipelineTriggerError(
                "CircleCI definitively rejected the pipeline request",
                attempt_id=attempt, outcome_uncertain=False,
            )
        if status == 200:
            # CircleCI documents 200 as a successful response with no pipeline created.
            try:
                self.ledger.mark_rejected(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code="circleci_no_pipeline_created",
                )
            except Exception:
                raise CircleCIPipelineTriggerError(
                    "CircleCI did not create a pipeline and rejection persistence failed",
                    attempt_id=attempt, outcome_uncertain=True,
                ) from None
            raise CircleCIPipelineTriggerError(
                "CircleCI accepted the request but did not create a pipeline",
                attempt_id=attempt, outcome_uncertain=False,
            )
        if status != 201:
            try:
                self.ledger.mark_uncertain(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code="circleci_response_ambiguous",
                )
            except Exception:
                pass
            raise CircleCIPipelineTriggerError(
                "CircleCI response did not confirm pipeline creation; do not retry this attempt",
                attempt_id=attempt, outcome_uncertain=True,
            ) from None

        try:
            payload = json.loads(raw.decode("utf-8"))
            pipeline_id = payload.get("id") if isinstance(payload, dict) else None
            pipeline_id = _uuid(pipeline_id, "CircleCI pipeline id")
        except (UnicodeError, ValueError, TypeError, AttributeError):
            try:
                self.ledger.mark_uncertain(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code="circleci_ack_invalid",
                )
            except Exception:
                pass
            raise CircleCIPipelineTriggerError(
                "CircleCI acknowledgement was malformed; do not retry this attempt",
                attempt_id=attempt, outcome_uncertain=True,
            ) from None

        try:
            self.ledger.mark_triggered(
                tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                pipeline_id=pipeline_id,
            )
        except Exception:
            # CircleCI may have accepted the request. Never issue another POST.
            try:
                self.ledger.mark_uncertain(
                    tenant_id=tenant, principal_id=principal, attempt_id=attempt,
                    failure_code="pipeline_ack_persist_failed",
                )
            except Exception:
                pass
            raise CircleCIPipelineTriggerError(
                "CircleCI created a pipeline but its identity could not be persisted; do not retry",
                attempt_id=attempt, outcome_uncertain=True,
            ) from None
        return {"tenant_id": tenant, "attempt_id": attempt,
                "pipeline_id": pipeline_id, "state": "triggered"}
