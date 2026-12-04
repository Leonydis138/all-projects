from __future__ import annotations

import hashlib
import io
import tarfile
from uuid import uuid4

import pytest

import omnis.validation_remote_artifacts as remote
from omnis.validation_artifact_transfer import ArtifactTransferReceipt
from omnis.validation_artifacts import ValidationArtifactError
from omnis.validation_worker import DockerValidationRunner


def _archive(files: dict[str, bytes], modes: dict[str, int] | None = None) -> bytes:
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as bundle:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            item.mode = (modes or {}).get(name, 0o644)
            bundle.addfile(item, io.BytesIO(content))
    return output.getvalue()


class Backend:
    def __init__(self, objects):
        self.objects = objects
        self.calls = []

    def get(self, *, attempt_id, artifact_name, bearer_token):
        self.calls.append((attempt_id, artifact_name, bearer_token))
        content = self.objects[artifact_name]
        receipt = ArtifactTransferReceipt(
            attempt_id,
            artifact_name,
            hashlib.sha256(content).hexdigest(),
            len(content),
        )
        return receipt, content


def test_remote_store_downloads_both_objects_and_verifies_extracted_tree(monkeypatch, tmp_path):
    attempt = str(uuid4())
    source_files = {"src/main.py": b"print('omnis')\n", "README.md": b"worker fixture\n"}
    archive = _archive(source_files)
    patch = b"diff --git a/src/main.py b/src/main.py\n"
    backend = Backend({"snapshot.tar": archive, "patch.diff": patch})
    monkeypatch.setattr(remote, "HTTPSArtifactTransferBackend", lambda *args, **kwargs: backend)

    expected_tree = tmp_path / "expected"
    expected_tree.mkdir()
    (expected_tree / "src").mkdir()
    (expected_tree / "src/main.py").write_bytes(source_files["src/main.py"])
    (expected_tree / "README.md").write_bytes(source_files["README.md"])
    source_digest = DockerValidationRunner._snapshot_digest(expected_tree)
    patch_digest = hashlib.sha256(patch).hexdigest()
    credentials = []

    store = remote.RemoteValidationArtifactStore(
        base_url="https://artifacts.example",
        root=tmp_path / "private-worker-artifacts",
        credential_for_attempt=lambda value: credentials.append(value) or "short-lived-token",
    )
    artifact = store.get(
        attempt,
        expected_source_tree_sha256=source_digest,
        expected_patch_sha256=patch_digest,
    )

    assert artifact.attempt_id == attempt
    assert artifact.patch == patch.decode()
    assert artifact.source_tree_sha256 == source_digest
    assert artifact.patch_sha256 == patch_digest
    assert (artifact.snapshot_path / "src/main.py").read_bytes() == source_files["src/main.py"]
    assert credentials == [attempt]
    assert backend.calls == [
        (attempt, "snapshot.tar", "short-lived-token"),
        (attempt, "patch.diff", "short-lived-token"),
    ]
    store.delete(attempt)
    assert not (tmp_path / "private-worker-artifacts" / attempt).exists()


def test_remote_store_rejects_archive_with_path_traversal(monkeypatch, tmp_path):
    archive = _archive({"../outside.txt": b"escape"})
    patch = b"patch"
    backend = Backend({"snapshot.tar": archive, "patch.diff": patch})
    monkeypatch.setattr(remote, "HTTPSArtifactTransferBackend", lambda *args, **kwargs: backend)
    store = remote.RemoteValidationArtifactStore(
        base_url="https://artifacts.example",
        root=tmp_path / "private-worker-artifacts",
        credential_for_attempt=lambda _attempt: "token",
    )

    with pytest.raises(ValidationArtifactError, match="path"):
        store._extract_snapshot(archive, tmp_path / "extracted")
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_remote_store_rejects_links_and_special_files(monkeypatch, tmp_path, kind):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as bundle:
        item = tarfile.TarInfo("unsafe")
        if kind == "symlink":
            item.type = tarfile.SYMTYPE
            item.linkname = "../../outside"
        elif kind == "hardlink":
            item.type = tarfile.LNKTYPE
            item.linkname = "safe"
        else:
            item.type = tarfile.FIFOTYPE
        bundle.addfile(item)
    archive = output.getvalue()
    backend = Backend({"snapshot.tar": archive, "patch.diff": b"patch"})
    monkeypatch.setattr(remote, "HTTPSArtifactTransferBackend", lambda *args, **kwargs: backend)
    store = remote.RemoteValidationArtifactStore(
        base_url="https://artifacts.example",
        root=tmp_path / "private-worker-artifacts",
        credential_for_attempt=lambda _attempt: "token",
    )

    with pytest.raises(ValidationArtifactError, match="links or special files"):
        store._extract_snapshot(archive, tmp_path / "extracted")


def test_remote_store_rejects_snapshot_tree_digest_mismatch(monkeypatch, tmp_path):
    archive = _archive({"main.py": b"untrusted"})
    patch = b"patch"
    backend = Backend({"snapshot.tar": archive, "patch.diff": patch})
    monkeypatch.setattr(remote, "HTTPSArtifactTransferBackend", lambda *args, **kwargs: backend)
    expected = tmp_path / "expected"
    expected.mkdir()
    (expected / "main.py").write_bytes(b"trusted")
    store = remote.RemoteValidationArtifactStore(
        base_url="https://artifacts.example",
        root=tmp_path / "private-worker-artifacts",
        credential_for_attempt=lambda _attempt: "token",
    )

    with pytest.raises(ValidationArtifactError, match="differs from signed manifest"):
        store.get(
            str(uuid4()),
            expected_source_tree_sha256=DockerValidationRunner._snapshot_digest(expected),
            expected_patch_sha256=hashlib.sha256(patch).hexdigest(),
        )


def test_remote_store_rejects_symlinked_cache_parent(monkeypatch, tmp_path):
    target = tmp_path / "real-parent"
    target.mkdir()
    linked = tmp_path / "linked-parent"
    linked.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(remote, "HTTPSArtifactTransferBackend", lambda *args, **kwargs: Backend({}))
    with pytest.raises(ValidationArtifactError, match="symlink components"):
        remote.RemoteValidationArtifactStore(
            base_url="https://artifacts.example",
            root=linked / "worker-cache",
            credential_for_attempt=lambda _attempt: "token",
        )
