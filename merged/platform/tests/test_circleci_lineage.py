from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from omnis.circleci_lineage import (
    CircleCIAPIv2Reader,
    CircleCILineageError,
    CircleCIPipelineLineageVerifier,
)

PIPELINE = str(uuid4())
WORKFLOW = str(uuid4())
JOB = str(uuid4())
OTHER = str(uuid4())
PROJECT_SLUG = "gh/Leonydis138/all-projects"


class FakeCircleCI:
    def __init__(self, *, project_slug=PROJECT_SLUG, workflow_pipeline=PIPELINE,
                 include_workflow=True, include_job=True, job_name="omnis-validation-worker",
                 job_status="running", pages=None):
        self.calls = []
        self.project_slug = project_slug
        self.workflow_pipeline = workflow_pipeline
        self.include_workflow = include_workflow
        self.include_job = include_job
        self.job_name = job_name
        self.job_status = job_status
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
            items = ([{"id": JOB, "name": self.job_name, "status": self.job_status}]
                     if self.include_job else [{"id": OTHER, "name": "other", "status": "running"}])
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


def test_rejects_job_name_that_is_not_pinned_for_credential_exchange():
    api = FakeCircleCI(job_name="unrelated-build")
    verifier = CircleCIPipelineLineageVerifier(
        get_json=api,
        expected_project_slug=PROJECT_SLUG,
        expected_job_name="omnis-validation-worker",
        require_running_job=True,
    )
    with pytest.raises(CircleCILineageError, match="job name"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_rejects_completed_job_for_credential_exchange():
    api = FakeCircleCI(job_status="success")
    verifier = CircleCIPipelineLineageVerifier(
        get_json=api,
        expected_project_slug=PROJECT_SLUG,
        expected_job_name="omnis-validation-worker",
        require_running_job=True,
    )
    with pytest.raises(CircleCILineageError, match="not currently running"):
        verifier.verify(pipeline_id=PIPELINE, identity=identity())


def test_running_job_requirement_cannot_be_configured_without_a_name():
    with pytest.raises(ValueError, match="requires an expected job name"):
        CircleCIPipelineLineageVerifier(
            get_json=FakeCircleCI(),
            expected_project_slug=PROJECT_SLUG,
            require_running_job=True,
        )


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


class FakeReadTransport:
    def __init__(self, status=200, payload=None):
        import json
        self.status = status
        self.payload = json.dumps(payload if payload is not None else {"id": PIPELINE}).encode()
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return self.status, self.payload


def test_read_api_client_uses_bearer_header_and_only_get_transport():
    transport = FakeReadTransport(payload={"id": PIPELINE, "project_slug": PROJECT_SLUG})
    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=transport)
    assert reader(f"/pipeline/{PIPELINE}")["id"] == PIPELINE
    request = transport.calls[0]
    assert request["url"] == f"https://circleci.com/api/v2/pipeline/{PIPELINE}"
    assert request["headers"]["Authorization"] == "Bearer test-api-token"
    assert request["params"] is None
    assert "test-api-token" not in request["url"]


def test_read_api_client_allows_only_expected_read_endpoints():
    transport = FakeReadTransport()
    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=transport)
    with pytest.raises(CircleCILineageError, match="not an allowed"):
        reader("/project/gh/org/repo/pipeline/run")
    with pytest.raises(CircleCILineageError, match="not an allowed"):
        reader(f"/workflow/{WORKFLOW}/cancel")
    assert transport.calls == []


def test_read_api_client_fails_closed_on_rate_limit_and_malformed_json():
    rate_limited = CircleCIAPIv2Reader(
        api_token="test-api-token", transport=FakeReadTransport(status=429)
    )
    with pytest.raises(CircleCILineageError, match="HTTP 429"):
        rate_limited(f"/pipeline/{PIPELINE}")
    class BadJsonTransport:
        def __call__(self, **kwargs):
            return 200, b"{not-json"
    malformed = CircleCIAPIv2Reader(api_token="test-api-token", transport=BadJsonTransport())
    with pytest.raises(CircleCILineageError, match="malformed JSON"):
        malformed(f"/pipeline/{PIPELINE}")


@pytest.mark.parametrize(
    "raw",
    [
        b'{"id":"first","id":"second"}',
        b'{"items":[{"id":"first","id":"second"}]}',
    ],
)
def test_read_api_client_rejects_duplicate_json_object_keys_at_every_level(raw):
    class RawJsonTransport:
        def __call__(self, **kwargs):
            return 200, raw

    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=RawJsonTransport())
    with pytest.raises(CircleCILineageError, match="malformed JSON"):
        reader(f"/pipeline/{PIPELINE}")


@pytest.mark.parametrize(
    "constant",
    [b"NaN", b"Infinity", b"-Infinity"],
)
def test_read_api_client_rejects_nonstandard_json_numeric_constants(constant):
    class NonstandardJsonTransport:
        def __call__(self, **kwargs):
            return 200, b'{"id":"' + PIPELINE.encode() + b'","nested":{"value":' + constant + b"}}"

    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=NonstandardJsonTransport())
    with pytest.raises(CircleCILineageError, match="malformed JSON"):
        reader(f"/pipeline/{PIPELINE}")



@pytest.mark.parametrize(
    "raw",
    [
        b'{"nested":{"value":1e999}}',
        b'{"nested":{"value":-1e999}}',
    ],
)
def test_read_api_client_rejects_exponent_values_that_overflow_to_infinity(raw):
    class OverflowJsonTransport:
        def __call__(self, **kwargs):
            return 200, raw

    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=OverflowJsonTransport())
    with pytest.raises(CircleCILineageError, match="malformed JSON"):
        reader(f"/pipeline/{PIPELINE}")


def test_read_api_client_accepts_finite_exponent_values():
    class FiniteJsonTransport:
        def __call__(self, **kwargs):
            return 200, b'{"nested":{"value":1e308}}'

    reader = CircleCIAPIv2Reader(api_token="test-api-token", transport=FiniteJsonTransport())
    assert reader(f"/pipeline/{PIPELINE}")["nested"]["value"] == 1e308
