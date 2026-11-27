"""Tests for private, immutable-by-digest validation artifact storage."""
from __future__ import annotations

import hashlib
import os
from uuid import uuid4

import pytest

from omnis.validation_artifacts import (
    FilesystemValidationArtifactStore,
    ValidationArtifactError,
)
from omnis.validation_worker import DockerValidationRunner


def source_snapshot(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('trusted')\n", encoding="utf-8")
    return source


def test_artifact_store_put_get_and_delete_round_trip(tmp_path):
    source = source_snapshot(tmp_path)
    patch = "diff --git a/app.py b/app.py\n+print('validated')\n"
    attempt_id = str(uuid4())
    source_digest = DockerValidationRunner._snapshot_digest(source)
    patch_digest = hashlib.sha256(patch.encode()).hexdigest()
    store = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    stored = store.put(
        attempt_id=attempt_id,
        snapshot_path=source,
        patch=patch,
        expected_source_tree_sha256=source_digest,
        expected_patch_sha256=patch_digest,
    )
    loaded = store.get(attempt_id)
    assert stored.attempt_id == attempt_id
    assert loaded.patch == patch
    assert loaded.source_tree_sha256 == source_digest
    assert loaded.patch_sha256 == patch_digest
    assert loaded.snapshot_path.joinpath("app.py").read_text(encoding="utf-8") == "print('trusted')\n"
    store.delete(attempt_id)
    with pytest.raises(ValidationArtifactError, match="does not exist"):
        store.get(attempt_id)


def test_artifact_store_rejects_digest_mismatch_and_duplicate_attempt(tmp_path):
    source = source_snapshot(tmp_path)
    patch = "diff --git a/app.py b/app.py\n+print('validated')\n"
    attempt_id = str(uuid4())
    source_digest = DockerValidationRunner._snapshot_digest(source)
    patch_digest = hashlib.sha256(patch.encode()).hexdigest()
    store = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    with pytest.raises(ValidationArtifactError, match="patch digest"):
        store.put(
            attempt_id=attempt_id, snapshot_path=source, patch=patch,
            expected_source_tree_sha256=source_digest,
            expected_patch_sha256="0" * 64,
        )
    store.put(
        attempt_id=attempt_id, snapshot_path=source, patch=patch,
        expected_source_tree_sha256=source_digest,
        expected_patch_sha256=patch_digest,
    )
    with pytest.raises(ValidationArtifactError, match="already exists"):
        store.put(
            attempt_id=attempt_id, snapshot_path=source, patch=patch,
            expected_source_tree_sha256=source_digest,
            expected_patch_sha256=patch_digest,
        )


def test_artifact_store_detects_tampered_patch_and_snapshot(tmp_path):
    source = source_snapshot(tmp_path)
    patch = "diff --git a/app.py b/app.py\n+print('validated')\n"
    attempt_id = str(uuid4())
    source_digest = DockerValidationRunner._snapshot_digest(source)
    patch_digest = hashlib.sha256(patch.encode()).hexdigest()
    store = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    store.put(
        attempt_id=attempt_id, snapshot_path=source, patch=patch,
        expected_source_tree_sha256=source_digest,
        expected_patch_sha256=patch_digest,
    )
    artifact_dir = tmp_path / "private-artifacts" / attempt_id
    (artifact_dir / "patch.diff").write_text(patch + "#tampered", encoding="utf-8")
    with pytest.raises(ValidationArtifactError, match="content digest mismatch"):
        store.get(attempt_id)
    (artifact_dir / "patch.diff").write_text(patch, encoding="utf-8")
    (artifact_dir / "snapshot" / "app.py").write_text("print('tampered')\n", encoding="utf-8")
    with pytest.raises(ValidationArtifactError, match="content digest mismatch"):
        store.get(attempt_id)


def test_artifact_store_rejects_symlink_root_and_noncanonical_attempt(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "artifact-link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValidationArtifactError, match="symlink"):
        FilesystemValidationArtifactStore(link)
    store = FilesystemValidationArtifactStore(tmp_path / "private-artifacts")
    with pytest.raises(ValidationArtifactError, match="canonical UUID"):
        store.get("../outside")
