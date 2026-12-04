"""Private, content-verified filesystem artifacts for OMNIS validation attempts."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from .validation_worker import DockerValidationRunner, ValidationWorkerError


_ARTIFACT_SCHEMA = "omnis-validation-artifact-v1"


class ValidationArtifactError(ValueError):
    """A validation artifact is malformed, unsafe, or unavailable."""


@dataclass(frozen=True, slots=True)
class ValidationArtifact:
    attempt_id: str
    snapshot_path: Path
    patch: str
    source_tree_sha256: str
    patch_sha256: str


class FilesystemValidationArtifactStore:
    """Atomic content-addressed-by-attempt artifact storage on a private volume.

    The root must be a private directory shared only by the scheduler and
    queue-consumer service. Workers never receive this path or database access;
    the consumer transfers the artifact over the authenticated worker channel.
    """

    def __init__(self, root: str | Path, *, max_workspace_bytes: int = 128 * 1024 * 1024):
        path = Path(root)
        if not path.is_absolute():
            raise ValidationArtifactError("artifact root must be an absolute path")
        if isinstance(max_workspace_bytes, bool) or not isinstance(max_workspace_bytes, int) or not 1024 <= max_workspace_bytes <= 512 * 1024 * 1024:
            raise ValidationArtifactError("artifact workspace size limit is invalid")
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

    @staticmethod
    def _attempt(value: str) -> str:
        if not isinstance(value, str):
            raise ValidationArtifactError("attempt_id must be a canonical UUID")
        try:
            normalized = str(UUID(value))
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationArtifactError("attempt_id must be a canonical UUID") from exc
        if normalized != value:
            raise ValidationArtifactError("attempt_id must be a canonical UUID")
        return normalized

    @staticmethod
    def _regular_private_file(path: Path) -> os.stat_result:
        try:
            info = path.lstat()
        except OSError as exc:
            raise ValidationArtifactError("artifact file is unavailable") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValidationArtifactError("artifact files must be regular, single-link files")
        return info

    def put(
        self,
        *,
        attempt_id: str,
        snapshot_path: str | Path,
        patch: str,
        expected_source_tree_sha256: str,
        expected_patch_sha256: str,
    ) -> ValidationArtifact:
        attempt = self._attempt(attempt_id)
        if not isinstance(patch, str) or not patch or len(patch) > 100000:
            raise ValidationArtifactError("patch must be non-empty UTF-8 text")
        try:
            patch_bytes = patch.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValidationArtifactError("patch is not valid UTF-8") from exc
        patch_digest = hashlib.sha256(patch_bytes).hexdigest()
        if patch_digest != expected_patch_sha256:
            raise ValidationArtifactError("patch digest differs from the staged intake digest")
        source = Path(snapshot_path)
        if source.is_symlink() or not source.is_dir():
            raise ValidationArtifactError("source snapshot must be a real directory")
        try:
            source_digest = DockerValidationRunner._snapshot_digest(source)
        except (OSError, ValidationWorkerError) as exc:
            raise ValidationArtifactError("source snapshot is unsafe or unavailable") from exc
        if source_digest != expected_source_tree_sha256:
            raise ValidationArtifactError("source tree digest differs from the staged intake digest")

        destination = self.root / attempt
        if destination.exists() or destination.is_symlink():
            raise ValidationArtifactError("an artifact already exists for this attempt")
        temporary = Path(tempfile.mkdtemp(prefix=f".{attempt}.", suffix=".tmp", dir=self.root))
        try:
            staged_snapshot = temporary / "snapshot"
            try:
                DockerValidationRunner._copy_snapshot(
                    source, staged_snapshot, self.max_workspace_bytes
                )
            except (OSError, ValidationWorkerError) as exc:
                raise ValidationArtifactError("source snapshot failed artifact staging") from exc
            staged_digest = DockerValidationRunner._snapshot_digest(staged_snapshot)
            if staged_digest != expected_source_tree_sha256:
                raise ValidationArtifactError("staged source tree digest changed during artifact copy")

            patch_file = temporary / "patch.diff"
            descriptor = os.open(
                patch_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0), 0o600,
            )
            with os.fdopen(descriptor, "wb") as output:
                output.write(patch_bytes)
            metadata = {
                "schema": _ARTIFACT_SCHEMA,
                "attempt_id": attempt,
                "source_tree_sha256": staged_digest,
                "patch_sha256": patch_digest,
            }
            metadata_file = temporary / "metadata.json"
            descriptor = os.open(
                metadata_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0), 0o600,
            )
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(metadata, output, sort_keys=True, separators=(",", ":"))
                output.write("\n")
            os.chmod(temporary, 0o700)
            os.rename(temporary, destination)
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise
        return ValidationArtifact(
            attempt_id=attempt,
            snapshot_path=destination / "snapshot",
            patch=patch,
            source_tree_sha256=staged_digest,
            patch_sha256=patch_digest,
        )

    def get(
        self,
        attempt_id: str,
        *,
        expected_source_tree_sha256: str | None = None,
        expected_patch_sha256: str | None = None,
    ) -> ValidationArtifact:
        attempt = self._attempt(attempt_id)
        directory = self.root / attempt
        try:
            info = directory.lstat()
        except OSError as exc:
            raise ValidationArtifactError("validation artifact does not exist") from exc
        if not stat.S_ISDIR(info.st_mode) or directory.is_symlink():
            raise ValidationArtifactError("validation artifact directory is unsafe")
        metadata_path = directory / "metadata.json"
        patch_path = directory / "patch.diff"
        snapshot_path = directory / "snapshot"
        self._regular_private_file(metadata_path)
        self._regular_private_file(patch_path)
        if snapshot_path.is_symlink() or not snapshot_path.is_dir():
            raise ValidationArtifactError("validation artifact snapshot is unsafe")
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            patch = patch_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError, ValueError) as exc:
            raise ValidationArtifactError("validation artifact metadata or patch is malformed") from exc
        if set(entry.name for entry in directory.iterdir()) != {
            "snapshot", "patch.diff", "metadata.json"
        }:
            raise ValidationArtifactError("validation artifact directory contains unexpected entries")
        if not isinstance(metadata, dict) or set(metadata) != {
            "schema", "attempt_id", "source_tree_sha256", "patch_sha256"
        }:
            raise ValidationArtifactError("validation artifact metadata schema is invalid")
        if metadata["schema"] != _ARTIFACT_SCHEMA or metadata["attempt_id"] != attempt:
            raise ValidationArtifactError("validation artifact identity mismatch")
        patch_digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        try:
            with tempfile.TemporaryDirectory(prefix="omnis-artifact-verify-") as temp:
                verified_snapshot = Path(temp) / "snapshot"
                DockerValidationRunner._copy_snapshot(
                    snapshot_path, verified_snapshot, self.max_workspace_bytes
                )
                source_digest = DockerValidationRunner._snapshot_digest(verified_snapshot)
        except (OSError, ValidationWorkerError) as exc:
            raise ValidationArtifactError("stored snapshot is unsafe or unavailable") from exc
        if patch_digest != metadata["patch_sha256"] or source_digest != metadata["source_tree_sha256"]:
            raise ValidationArtifactError("stored artifact content digest mismatch")
        if expected_source_tree_sha256 is not None and source_digest != expected_source_tree_sha256:
            raise ValidationArtifactError("stored source tree digest differs from signed manifest")
        if expected_patch_sha256 is not None and patch_digest != expected_patch_sha256:
            raise ValidationArtifactError("stored patch digest differs from signed manifest")
        return ValidationArtifact(
            attempt_id=attempt,
            snapshot_path=snapshot_path,
            patch=patch,
            source_tree_sha256=source_digest,
            patch_sha256=patch_digest,
        )

    def delete(self, attempt_id: str) -> None:
        attempt = self._attempt(attempt_id)
        directory = self.root / attempt
        if not directory.exists() and not directory.is_symlink():
            return
        if directory.is_symlink() or not directory.is_dir():
            raise ValidationArtifactError("refusing to delete an unsafe artifact path")
        shutil.rmtree(directory)
