"""Runtime adapter that uploads verified scheduler artifacts before queue publication."""
from __future__ import annotations

import io
import os
import stat
import tarfile
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .validation_protocol import key_id_for_public_key, public_key_bytes
from .validation_scheduler_artifact_credentials import (
    issue_scheduler_artifact_upload_credential,
)
from .validation_scheduler_artifact_upload import SchedulerArtifactUploadClient


class SchedulerArtifactUploaderConfigurationError(ValueError):
    """The scheduler artifact uploader is not safely configured."""


class SchedulerArtifactUploader:
    """Callable uploader for the orchestrator's fail-closed pre-publication gate."""

    def __init__(
        self,
        *,
        scheduler_id: str,
        private_key: Ed25519PrivateKey,
        manifest_private_key: Ed25519PrivateKey,
        client: SchedulerArtifactUploadClient,
        credential_lifetime_seconds: int = 120,
    ) -> None:
        if not isinstance(scheduler_id, str) or not scheduler_id or len(scheduler_id) > 128:
            raise SchedulerArtifactUploaderConfigurationError("scheduler_id is invalid")
        if not isinstance(private_key, Ed25519PrivateKey):
            raise SchedulerArtifactUploaderConfigurationError("artifact upload signing key is invalid")
        if not isinstance(manifest_private_key, Ed25519PrivateKey):
            raise SchedulerArtifactUploaderConfigurationError("manifest signing key is invalid")
        if public_key_bytes(private_key) == public_key_bytes(manifest_private_key):
            raise SchedulerArtifactUploaderConfigurationError(
                "artifact upload key must be distinct from the manifest signing key"
            )
        if not isinstance(client, SchedulerArtifactUploadClient):
            raise SchedulerArtifactUploaderConfigurationError("HTTPS artifact upload client is required")
        if (
            isinstance(credential_lifetime_seconds, bool)
            or not isinstance(credential_lifetime_seconds, int)
            or not 1 <= credential_lifetime_seconds <= 300
        ):
            raise SchedulerArtifactUploaderConfigurationError(
                "artifact credential lifetime must be between 1 and 300 seconds"
            )
        self.scheduler_id = scheduler_id
        self.private_key = private_key
        self.client = client
        self.credential_lifetime_seconds = credential_lifetime_seconds
        self.key_id = key_id_for_public_key(public_key_bytes(private_key))

    def _snapshot_tar(self, root: str | Path) -> bytes:
        path = Path(root)
        if path.is_symlink() or not path.is_dir():
            raise SchedulerArtifactUploaderConfigurationError(
                "snapshot must be a real directory"
            )
        output = io.BytesIO()
        total = 0
        try:
            with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                for current, dirs, files in os.walk(path, topdown=True, followlinks=False):
                    current_path = Path(current)
                    dirs.sort()
                    files.sort()
                    for name in list(dirs):
                        child = current_path / name
                        info = child.lstat()
                        if not stat.S_ISDIR(info.st_mode):
                            raise SchedulerArtifactUploaderConfigurationError(
                                "snapshot contains a non-directory or symlink directory entry"
                            )
                        relative = child.relative_to(path).as_posix().rstrip("/") + "/"
                        entry = tarfile.TarInfo(relative)
                        entry.type = tarfile.DIRTYPE
                        entry.mode = 0o755
                        entry.mtime = 0
                        entry.uid = entry.gid = 0
                        entry.uname = entry.gname = ""
                        archive.addfile(entry)
                    for name in files:
                        child = current_path / name
                        info = child.lstat()
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise SchedulerArtifactUploaderConfigurationError(
                                "snapshot contains a non-regular or linked file"
                            )
                        total += info.st_size
                        if total > self.client.max_artifact_bytes:
                            raise SchedulerArtifactUploaderConfigurationError(
                                "snapshot exceeds the configured artifact size limit"
                            )
                        relative = child.relative_to(path).as_posix()
                        entry = tarfile.TarInfo(relative)
                        entry.size = info.st_size
                        entry.mode = 0o644
                        entry.mtime = 0
                        entry.uid = entry.gid = 0
                        entry.uname = entry.gname = ""
                        with child.open("rb") as source:
                            archive.addfile(entry, source)
                        if output.tell() > self.client.max_artifact_bytes:
                            raise SchedulerArtifactUploaderConfigurationError(
                                "snapshot archive exceeds the configured artifact size limit"
                            )
        except OSError as exc:
            raise SchedulerArtifactUploaderConfigurationError(
                "snapshot could not be safely archived"
            ) from exc
        result = output.getvalue()
        if not result or len(result) > self.client.max_artifact_bytes:
            raise SchedulerArtifactUploaderConfigurationError(
                "snapshot archive is empty or exceeds the configured artifact size limit"
            )
        return result

    def __call__(
        self,
        *,
        attempt_id: str,
        worker_id: str,
        artifact: Any,
        prepared: dict[str, Any],
        signed_manifest: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        payload = signed_manifest.get("payload") if isinstance(signed_manifest, dict) else None
        if (
            not isinstance(prepared, dict)
            or prepared.get("state") != "prepared"
            or prepared.get("attempt_id") != attempt_id
            or prepared.get("worker_id") != worker_id
            or not isinstance(payload, dict)
            or payload.get("attempt_id") != attempt_id
            or payload.get("audience") != worker_id
            or getattr(artifact, "attempt_id", None) != attempt_id
            or not isinstance(getattr(artifact, "patch", None), str)
        ):
            raise SchedulerArtifactUploaderConfigurationError(
                "prepared dispatch, signed manifest, worker, and artifact identities must match"
            )
        credential = issue_scheduler_artifact_upload_credential(
            scheduler_id=self.scheduler_id,
            worker_id=worker_id,
            attempt_id=attempt_id,
            private_key=self.private_key,
            lifetime_seconds=self.credential_lifetime_seconds,
        )
        return self.client.upload(
            attempt_id=attempt_id,
            worker_id=worker_id,
            credential=credential,
            snapshot=self._snapshot_tar(artifact.snapshot_path),
            patch=artifact.patch.encode("utf-8"),
        )
