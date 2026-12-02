"""Read-side proof that a CircleCI OIDC job belongs to a persisted pipeline.

The caller must obtain pipeline_id from the tenant-scoped dispatch ledger.
This module never infers a pipeline from an OIDC claim or environment variable.
The injected API reader must perform authenticated HTTPS GETs against CircleCI
API v2 and return decoded JSON objects.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping
from uuid import UUID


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
                 expected_project_slug: str, max_pages: int = 10) -> None:
        if not callable(get_json):
            raise ValueError("CircleCI API reader must be callable")
        if (not isinstance(expected_project_slug, str) or not expected_project_slug
                or len(expected_project_slug) > 512
                or expected_project_slug.startswith("/") or expected_project_slug.endswith("/")):
            raise ValueError("expected_project_slug is invalid")
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or not 1 <= max_pages <= 20:
            raise ValueError("max_pages must be between 1 and 20")
        self.get_json = get_json
        self.expected_project_slug = expected_project_slug
        self.max_pages = max_pages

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
        return CircleCIPipelineLineage(pipeline, workflow_id, job_id, self.expected_project_slug)
