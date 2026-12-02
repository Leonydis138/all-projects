"""Read-side proof that a CircleCI OIDC job belongs to a persisted pipeline.

The caller must obtain pipeline_id from the tenant-scoped dispatch ledger.
This module never infers a pipeline from an OIDC claim or environment variable.
The injected API reader must perform authenticated HTTPS GETs against CircleCI
API v2 and return decoded JSON objects.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from uuid import UUID

_API_ROOT = "https://circleci.com/api/v2"
_MAX_RESPONSE_BYTES = 64 * 1024


class CircleCILineageError(ValueError):
    """CircleCI API evidence did not prove the expected pipeline/workflow/job chain."""


def _canonical_uuid(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise CircleCILineageError(f"{field} is not a canonical UUID")
    try:
        normalized = str(UUID(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CircleCILineageError(f"{field} is not a canonical UUID") from exc
    if normalized != value:
        raise CircleCILineageError(f"{field} is not a canonical UUID")
    return normalized


def _object(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CircleCILineageError(f"CircleCI {field} response is not an object")
    return value


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate keys at every level of an untrusted JSON response."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_object_key")
        result[key] = value
    return result

def _reject_json_constant(_value: str) -> None:
    """Reject NaN and Infinity tokens, which are not valid RFC 8259 JSON."""
    raise ValueError("nonstandard_json_constant")


def _finite_json_float(value: str) -> float:
    """Reject valid JSON number lexemes that overflow Python's float range."""
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("nonfinite_json_number")
    return parsed


class CircleCIAPIv2Reader:
    """Small read-only CircleCI API v2 client with bounded HTTPS responses.

    The personal API token is held in memory and sent only as a Bearer header.
    This client performs GET requests only, never follows redirects, and never
    retries. A 429 or any non-200 response fails closed for operator review.
    """

    def __init__(self, *, api_token: str, transport: Callable[..., tuple[int, bytes]] | None = None,
                 timeout_seconds: float = 10.0) -> None:
        if not isinstance(api_token, str) or not 1 <= len(api_token) <= 4096 or api_token.strip() != api_token:
            raise ValueError("CircleCI API token is missing or malformed")
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not 1 <= timeout_seconds <= 30):
            raise ValueError("timeout_seconds must be between 1 and 30")
        self.api_token = api_token
        self.transport = transport or self._https_transport
        self.timeout_seconds = float(timeout_seconds)

    def _https_transport(self, *, url: str, headers: Mapping[str, str],
                         params: Mapping[str, str] | None, timeout: float) -> tuple[int, bytes]:
        try:
            import httpx
            with httpx.Client(timeout=timeout, follow_redirects=False, verify=True) as client:
                with client.stream("GET", url, headers=dict(headers), params=params) as response:
                    chunks = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > _MAX_RESPONSE_BYTES:
                            raise ValueError("response_too_large")
                        chunks.append(chunk)
                    return response.status_code, b"".join(chunks)
        except Exception:
            raise RuntimeError("circleci_read_transport_failure") from None

    @staticmethod
    def _validate_path(path: str) -> str:
        if not isinstance(path, str) or len(path) > 160 or not path.startswith("/") or "?" in path or "#" in path:
            raise CircleCILineageError("CircleCI read API path is invalid")
        parts = path.strip("/").split("/")
        if len(parts) not in {2, 3}:
            raise CircleCILineageError("CircleCI read API path is not an allowed resource endpoint")
        if parts[0] == "pipeline" and len(parts) in {2, 3}:
            if len(parts) == 3 and parts[2] != "workflow":
                raise CircleCILineageError("CircleCI read API path is not an allowed pipeline endpoint")
        elif parts[0] == "workflow" and len(parts) in {2, 3}:
            if len(parts) == 3 and parts[2] != "job":
                raise CircleCILineageError("CircleCI read API path is not an allowed workflow endpoint")
        else:
            raise CircleCILineageError("CircleCI read API path is not an allowed resource endpoint")
        _canonical_uuid(parts[1], "CircleCI API resource ID")
        return path

    def __call__(self, path: str, *, params: Mapping[str, str] | None = None) -> Mapping[str, Any]:
        safe_path = self._validate_path(path)
        if params is not None and (not isinstance(params, Mapping) or set(params) != {"page-token"}
                                   or not isinstance(params.get("page-token"), str)
                                   or not 1 <= len(params["page-token"]) <= 1024):
            raise CircleCILineageError("CircleCI read API query parameters are invalid")
        try:
            status, raw = self.transport(
                url=_API_ROOT + safe_path,
                headers={"Authorization": "Bearer " + self.api_token, "Accept": "application/json"},
                params=params, timeout=self.timeout_seconds,
            )
            if isinstance(status, bool) or not isinstance(status, int) or not isinstance(raw, bytes):
                raise ValueError("malformed_transport_response")
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError("response_too_large")
            if status != 200:
                raise CircleCILineageError(f"CircleCI read API returned HTTP {status}")
            value = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
                parse_float=_finite_json_float,
            )
            return _object(value, "read API")
        except CircleCILineageError:
            raise
        except Exception:
            raise CircleCILineageError("CircleCI read API request failed or returned malformed JSON") from None

@dataclass(frozen=True, slots=True)
class CircleCIPipelineLineage:
    pipeline_id: str
    workflow_id: str
    job_id: str
    project_slug: str


class CircleCIPipelineLineageVerifier:
    """Prove pipeline -> workflow -> job membership using CircleCI API v2.

    get_json must be a trusted authenticated API-v2 reader accepting
    get_json(path, params=None). Pagination is bounded and duplicate
    identities fail closed. No write endpoint is called.
    """

    def __init__(self, *, get_json: Callable[..., Mapping[str, Any]],
                 expected_project_slug: str, max_pages: int = 10,
                 expected_job_name: str | None = None,
                 require_running_job: bool = False) -> None:
        if not callable(get_json):
            raise ValueError("CircleCI API reader must be callable")
        if (not isinstance(expected_project_slug, str) or not expected_project_slug
                or len(expected_project_slug) > 512
                or expected_project_slug.startswith("/") or expected_project_slug.endswith("/")):
            raise ValueError("expected_project_slug is invalid")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 20:
            raise ValueError("max_pages must be between 1 and 20")
        if expected_job_name is not None and (
            not isinstance(expected_job_name, str)
            or not expected_job_name
            or expected_job_name != expected_job_name.strip()
            or len(expected_job_name) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in expected_job_name)
        ):
            raise ValueError("expected_job_name is invalid")
        if not isinstance(require_running_job, bool):
            raise ValueError("require_running_job must be a boolean")
        if require_running_job and expected_job_name is None:
            raise ValueError("a running-job check requires an expected job name")
        self.get_json = get_json
        self.expected_project_slug = expected_project_slug
        self.max_pages = max_pages
        self.expected_job_name = expected_job_name
        self.require_running_job = require_running_job

    def _items(self, path: str) -> list[Mapping[str, Any]]:
        items: list[Mapping[str, Any]] = []
        token: str | None = None
        seen_tokens: set[str] = set()
        seen_ids: set[str] = set()
        for _ in range(self.max_pages):
            params = {"page-token": token} if token is not None else None
            response = _object(self.get_json(path, params=params), "list")
            page_items = response.get("items")
            if not isinstance(page_items, list):
                raise CircleCILineageError("CircleCI list response has no items array")
            for raw_item in page_items:
                item = _object(raw_item, "list item")
                item_id = _canonical_uuid(item.get("id"), "CircleCI resource ID")
                if item_id in seen_ids:
                    raise CircleCILineageError("CircleCI pagination returned a duplicate resource ID")
                seen_ids.add(item_id)
                items.append(item)
            next_token = response.get("next_page_token")
            if next_token in (None, ""):
                return items
            if not isinstance(next_token, str) or len(next_token) > 1024:
                raise CircleCILineageError("CircleCI pagination token is malformed")
            if next_token in seen_tokens:
                raise CircleCILineageError("CircleCI pagination token repeated")
            seen_tokens.add(next_token)
            token = next_token
        raise CircleCILineageError("CircleCI pagination exceeded the configured page limit")

    def verify(self, *, pipeline_id: str, identity: Any) -> CircleCIPipelineLineage:
        pipeline = _canonical_uuid(pipeline_id, "persisted pipeline ID")
        workflow_id = _canonical_uuid(getattr(identity, "workflow_id", None), "OIDC workflow ID")
        job_id = _canonical_uuid(getattr(identity, "job_id", None), "OIDC job ID")
        _canonical_uuid(getattr(identity, "project_id", None), "OIDC project ID")
        pipeline_record = _object(self.get_json(f"/pipeline/{pipeline}"), "pipeline")
        if _canonical_uuid(pipeline_record.get("id"), "pipeline response ID") != pipeline:
            raise CircleCILineageError("CircleCI returned a different pipeline")
        if pipeline_record.get("project_slug") != self.expected_project_slug:
            raise CircleCILineageError("CircleCI pipeline belongs to a different project")
        workflows = self._items(f"/pipeline/{pipeline}/workflow")
        matching_workflows = [item for item in workflows if item.get("id") == workflow_id]
        if len(matching_workflows) != 1:
            raise CircleCILineageError("OIDC workflow is not uniquely present in the persisted pipeline")
        listed_pipeline_id = matching_workflows[0].get("pipeline_id")
        if listed_pipeline_id is not None and _canonical_uuid(
                listed_pipeline_id, "workflow pipeline ID") != pipeline:
            raise CircleCILineageError("CircleCI workflow list reports a different parent pipeline")
        workflow = _object(self.get_json(f"/workflow/{workflow_id}"), "workflow")
        if _canonical_uuid(workflow.get("id"), "workflow response ID") != workflow_id:
            raise CircleCILineageError("CircleCI returned a different workflow")
        if _canonical_uuid(workflow.get("pipeline_id"), "workflow parent pipeline ID") != pipeline:
            raise CircleCILineageError("CircleCI workflow belongs to a different pipeline")
        jobs = self._items(f"/workflow/{workflow_id}/job")
        matching_jobs = [item for item in jobs if item.get("id") == job_id]
        if len(matching_jobs) != 1:
            raise CircleCILineageError("OIDC job is not uniquely present in the verified workflow")
        job = matching_jobs[0]
        if self.expected_job_name is not None and job.get("name") != self.expected_job_name:
            raise CircleCILineageError("OIDC job name does not match the configured worker job")
        if self.require_running_job and job.get("status") != "running":
            raise CircleCILineageError("OIDC job is not currently running")
        return CircleCIPipelineLineage(pipeline, workflow_id, job_id, self.expected_project_slug)
