"""Worker-side retrieval of attempt-bound remote validation artifacts.

Downloads are verified against the signed manifest before extraction. Snapshot
archives are unpacked manually: links, special files, path traversal, duplicate
members, oversized entries, and unsupported tar members are rejected.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from typing import Callable
from uuid import UUID

from .validation_artifact_https import HTTPSArtifactTransferBackend
from .validation_artifact_transfer import ArtifactTransferError, VerifiedArtifactTransfer
from .validation_artifacts import ValidationArtifact, ValidationArtifactError
from .validation_worker import DockerValidationRunner, ValidationWorkerError

_MAX_PATCH_BYTES = 100_000
_MAX_ENTRIES = 20_000


class RemoteValidationArtifactStore:
    """Fetch and verify snapshot.tar/patch.diff into a private local workspace."""

    def __init__(
        self,
        *,
        base_url: str,
        root: str | Path,
        credential_for_attempt: Callable[[str], str],
        max_artifact_bytes: int = 128 * 1024 * 1024,
        max_workspace_bytes: int = 128 * 1024 * 1024,
    ) -> None:
        if not callable(credential_for_attempt):
            raise ValidationArtifactError("artifact credential factory is required")
        path = Path(root)
        if not path.is_absolute() or path == Path("/") or ".." in path.parts:
            raise ValidationArtifactError("remote artifact root must be a clean non-root absolute path")
        current = Path("/")
        for part in path.parts[1:]:
            current = current / part
            if current.is_symlink():
                raise ValidationArtifactError("remote artifact root may not traverse symlink components")
            if current.exists() and not current.is_dir():
                raise ValidationArtifactError("remote artifact root components must be directories")
        if isinstance(max_workspace_bytes, bool) or not isinstance(max_workspace_bytes, int) or not 1024 <= max_workspace_bytes <= 512 * 1024 * 1024:
            raise ValidationArtifactError("workspace size limit is invalid")
        if path.exists() and path.is_symlink():
            raise ValidationArtifactError("artifact root may not be a symlink")
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            if path.is_symlink() or not path.is_dir():
                raise ValidationArtifactError("artifact root must be a real directory")
            os.chmod(path, 0o700)
            self.root = path.resolve(strict=True)
        except OSError as exc:
            raise ValidationArtifactError("artifact root is unavailable") from exc
        self.max_workspace_bytes = max_workspace_bytes
        self.credential_for_attempt = credential_for_attempt
        try:
            backend = HTTPSArtifactTransferBackend(base_url, max_bytes=max_artifact_bytes)
            self.transfer = VerifiedArtifactTransfer(backend, max_bytes=max_artifact_bytes)
        except (TypeError, ValueError) as exc:
            raise ValidationArtifactError("remote artifact HTTPS configuration is invalid") from exc

    @staticmethod
    def _attempt(value: str) -> str:
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationArtifactError("attempt_id must be a canonical UUID") from exc
        if normalized != value:
            raise ValidationArtifactError("attempt_id must be a canonical UUID")
        return normalized

    @staticmethod
    def _digest(value: str, field: str) -> str:
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValidationArtifactError(f"{field} must be a lowercase SHA-256 digest")
        return value

    def _extract_snapshot(self, archive: bytes, destination: Path) -> None:
        total_bytes = 0
        seen: set[str] = set()
        entries = 0
        destination.mkdir(mode=0o700)
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as bundle:
                for member in bundle:
                    entries += 1
                    if entries > _MAX_ENTRIES:
                        raise ValidationArtifactError("snapshot archive exceeds the entry-count limit")
                    raw_name = member.name
                    if (
                        not isinstance(raw_name, str)
                        or not raw_name
                        or "\x00" in raw_name
                        or "\\" in raw_name
                        or raw_name.startswith("/")
                    ):
                        raise ValidationArtifactError("snapshot archive contains an unsafe path")
                    name = raw_name[:-1] if member.isdir() and raw_name.endswith("/") else raw_name
                    relative = PurePosixPath(name)
                    if (
                        relative.is_absolute()
                        or not relative.parts
                        or any(part in {"", ".", ".."} for part in relative.parts)
                        or relative.as_posix() != name
                    ):
                        raise ValidationArtifactError("snapshot archive contains a non-canonical path")
                    key = relative.as_posix()
                    if key in seen:
                        raise ValidationArtifactError("snapshot archive contains duplicate paths")
                    seen.add(key)
                    target = destination.joinpath(*relative.parts)
                    try:
                        target.relative_to(destination)
                    except ValueError as exc:
                        raise ValidationArtifactError("snapshot archive path escapes workspace") from exc
                    if member.mode & 0o7000:
                        raise ValidationArtifactError("snapshot archive contains privileged mode bits")
                    mode = stat.S_IMODE(member.mode)
                    if member.isdir():
                        if member.size != 0:
                            raise ValidationArtifactError("snapshot directory entry has content")
                        target.mkdir(parents=True, exist_ok=True, mode=mode or 0o700)
                        if target.is_symlink() or not target.is_dir():
                            raise ValidationArtifactError("snapshot directory path conflicts with a file")
                        os.chmod(target, mode or 0o700)
                        continue
                    if not member.isreg() or member.size < 0:
                        raise ValidationArtifactError("snapshot archive contains links or special files")
                    total_bytes += member.size
                    if total_bytes > self.max_workspace_bytes:
                        raise ValidationArtifactError("snapshot archive exceeds the workspace size limit")
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    for parent in (target.parent, *target.parent.parents):
                        if parent == destination.parent:
                            break
                        if parent.is_symlink() or not parent.is_dir():
                            raise ValidationArtifactError("snapshot archive parent path is unsafe")
                    source = bundle.extractfile(member)
                    if source is None:
                        raise ValidationArtifactError("snapshot archive member is unreadable")
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                    descriptor = os.open(target, flags, mode or 0o600)
                    written = 0
                    with source, os.fdopen(descriptor, "wb") as output:
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > member.size:
                                raise ValidationArtifactError("snapshot archive member exceeds declared size")
                            output.write(chunk)
                        if written != member.size:
                            raise ValidationArtifactError("snapshot archive member size is inconsistent")
                    os.chmod(target, mode or 0o600)
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise ValidationArtifactError("snapshot archive is malformed or unsafe") from exc

    def get(
        self,
        attempt_id: str,
        *,
        expected_source_tree_sha256: str,
        expected_patch_sha256: str,
    ) -> ValidationArtifact:
        attempt = self._attempt(attempt_id)
        source_digest = self._digest(expected_source_tree_sha256, "source digest")
        patch_digest = self._digest(expected_patch_sha256, "patch digest")
        destination = self.root / attempt
        if destination.exists() or destination.is_symlink():
            raise ValidationArtifactError("remote attempt artifacts already exist locally")
        credential = self.credential_for_attempt(attempt)
        try:
            snapshot_receipt, snapshot = self.transfer.backend.get(
                attempt_id=attempt, artifact_name="snapshot.tar", bearer_token=credential
            )
            self._verify_receipt(snapshot_receipt, attempt, "snapshot.tar", snapshot)
        except (ArtifactTransferError, TypeError, ValueError) as exc:
            raise ValidationArtifactError("remote snapshot download failed integrity checks") from exc
        try:
            patch_bytes = self.transfer.download(
                attempt_id=attempt,
                artifact_name="patch.diff",
                bearer_token=credential,
                expected_sha256=patch_digest,
            )
            if len(patch_bytes) > _MAX_PATCH_BYTES:
                raise ValidationArtifactError("downloaded patch exceeds the validation policy limit")
            patch = patch_bytes.decode("utf-8")
        except (ArtifactTransferError, UnicodeError) as exc:
            raise ValidationArtifactError("remote patch download failed integrity checks") from exc
        temporary = Path(tempfile.mkdtemp(prefix=f".{attempt}.", suffix=".tmp", dir=self.root))
        try:
            snapshot_path = temporary / "snapshot"
            self._extract_snapshot(snapshot, snapshot_path)
            measured_digest = DockerValidationRunner._snapshot_digest(snapshot_path)
            if measured_digest != source_digest:
                raise ValidationArtifactError("downloaded snapshot tree differs from signed manifest")
            measured_patch = hashlib.sha256(patch_bytes).hexdigest()
            if measured_patch != patch_digest:
                raise ValidationArtifactError("downloaded patch differs from signed manifest")
            os.rename(temporary, destination)
        except (OSError, ValidationWorkerError):
            shutil.rmtree(temporary, ignore_errors=True)
            raise ValidationArtifactError("downloaded snapshot could not be safely staged") from None
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return ValidationArtifact(
            attempt_id=attempt,
            snapshot_path=destination / "snapshot",
            patch=patch,
            source_tree_sha256=measured_digest,
            patch_sha256=measured_patch,
        )

    @staticmethod
    def _verify_receipt(receipt, attempt: str, artifact_name: str, content: bytes) -> None:
        if not isinstance(content, bytes) or not content:
            raise ValidationArtifactError("downloaded artifact is empty or malformed")
        digest = hashlib.sha256(content).hexdigest()
        if (
            getattr(receipt, "attempt_id", None) != attempt
            or getattr(receipt, "artifact_name", None) != artifact_name
            or getattr(receipt, "sha256", None) != digest
            or type(getattr(receipt, "size_bytes", None)) is not int
            or receipt.size_bytes != len(content)
        ):
            raise ValidationArtifactError("artifact receipt does not bind downloaded bytes")

    def delete(self, attempt_id: str) -> None:
        attempt = self._attempt(attempt_id)
        directory = self.root / attempt
        if not directory.exists() and not directory.is_symlink():
            return
        if directory.is_symlink() or not directory.is_dir():
            raise ValidationArtifactError("refusing to delete an unsafe artifact path")
        shutil.rmtree(directory)
