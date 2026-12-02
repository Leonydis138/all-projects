from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from omnis.circleci_lineage import CircleCILineageError, CircleCIPipelineLineageVerifier

PIPELINE = str(uuid4())
WORKFLOW = str(uuid4())
JOB = str(uuid4())
OTHER = str(uuid4())
PROJECT_SLUG = "gh/Leonydis138/all-projects"


class FakeCircleCI:
    def __init__(self, *, project_slug=PROJECT_SLUG, workflow_pipeline=PIPELINE,
                 include_workflow=True, include_job=True, pages=None):
        self.calls = []
        self.project_slug = project_slug
        self.workflow_pipeline = workflow_pipeline
        self.include_workflow = include_workflow
        self.include_job = include_job
        self.pages = pages

    def __call__(self, path, *, params=None):
        self.calls.append((path, params))
        if path == f"/pipeline/{PIPELINE}":
            return {"id": PIPELINE, "project_slug": self.project_slug}
        if path == f"/pipeline/{PIPELINE}/workflow":
            if self.pages is not None:
                token = (params or {}).get("page-token")
                return self.pages[token]
            items = ([{"id": WORKFLOW, "pipeline_id": self.workflow_pipeline}]
                     if self.include_workflow else [{"id": OTHER, "pipeline_id": PIPELINE}])
            return {"items": items, "next_page_token": None}
        if path == f"/workflow/{WORKFLOW}":
            return {"id": WORKFLOW, "pipeline_id": self.workflow_pipeline}
        if path == f"/workflow/{WORKFLOW}/job":
            items = [{"id": JOB}] if self.include_job else [{"id": OTHER}]
            return {"items": items, "next_page_token": None}
        raise AssertionError(f"unexpected CircleCI API path: {path}")


def identity():
    return SimpleNamespace(project_id=str(uuid4()), workflow_id=WORKFLOW, job_id=JOB)


def test_verifies_exact_pipeline_workflow_job_chain():
    api = FakeCircleCI()
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    result = verifier.verify(pipeline_id=PIPELINE, identity=identity())
    assert result.pipeline_id == PIPELINE
    assert result.workflow_id == WORKFLOW
    assert result.job_id == JOB
    assert result.project_slug == PROJECT_SLUG
    assert [path for path, _ in api.calls] == [
        f"/pipeline/{PIPELINE}", f"/pipeline/{PIPELINE}/workflow",
        f"/workflow/{WORKFLOW}", f"/workflow/{WORKFLOW}/job",
    ]


def test_rejects_pipeline_from_different_project():
    api = FakeCircleCI(project_slug="gh/attacker/fork")
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="different project"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_workflow_not_in_persisted_pipeline():
    api = FakeCircleCI(include_workflow=False)
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="not uniquely present"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_workflow_with_different_parent_pipeline():
    api = FakeCircleCI(workflow_pipeline=OTHER)
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="different parent pipeline"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_job_not_in_verified_workflow():
    api = FakeCircleCI(include_job=False)
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="not uniquely present"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_follows_bounded_pagination_and_checks_second_page():
    api = FakeCircleCI(pages={
        None: {"items": [{"id": OTHER}], "next_page_token": "page-2"},
        "page-2": {"items": [{"id": WORKFLOW, "pipeline_id": PIPELINE}], "next_page_token": None},
    })
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    result = verifier.verify(pipeline_id=PIPELINE, identity=identity())
    assert result.workflow_id == WORKFLOW
    assert api.calls[2] == (f"/pipeline/{PIPELINE}/workflow", {"page-token": "page-2"})


def test_rejects_repeated_pagination_token():
    api = FakeCircleCI(pages={
        None: {"items": [], "next_page_token": "repeat"},
        "repeat": {"items": [], "next_page_token": "repeat"},
    })
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="repeated"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_pagination_overflow():
    api = FakeCircleCI(pages={
        None: {"items": [], "next_page_token": "p2"},
        "p2": {"items": [], "next_page_token": "p3"},
    })
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG, max_pages=2)
    with pytest.raises(CircleCILineageError, match="page limit"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_noncanonical_pipeline_uuid_before_api_call():
    api = FakeCircleCI()
    verifier = CircleCIPipelineLineageVerifier(get_json=api, expected_project_slug=PROJECT_SLUG)
    with pytest.raises(CircleCILineageError, match="canonical UUID"):
        verifier.verify(pipeline_id=PIPELINE.upper(), identity=identity())
    assert api.calls == []
