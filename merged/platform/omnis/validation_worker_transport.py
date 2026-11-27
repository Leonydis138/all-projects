"""Pinned mutual-TLS transport from the queue consumer to a remote worker."""
from __future__ import annotations

import hashlib
import json
import re
import ssl
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit

import httpx

from .validation_artifacts import ValidationArtifact
from .validation_dispatch_publisher import parse_validation_dispatch_message
from .validation_worker import DockerValidationRunner, ValidationWorkerError


_MAX_RESPONSE_BYTES = 1_048_576


class ValidationWorkerTransportError(RuntimeError):
    """A remote worker transport or response could not be trusted."""


class HTTPSValidationWorkerTransport:
    """Deliver one immutable artifact to one pinned mTLS worker endpoint.

    The endpoint URL and worker ID are operator-owned configuration. TLS server
    verification binds the configured endpoint to its certificate; the client
    certificate authenticates the queue-consumer service to the worker. The
    worker separately claims the dispatch with its own short-lived credential
    and submits signed results to the collector.
    """

    def __init__(
        self,
        *,
        worker_id: str,
        endpoint: str,
        ca_bundle: str | Path,
        client_certificate: str | Path,
        client_private_key: str | Path,
        timeout_seconds: int = 900,
        max_archive_bytes: int = 25 * 1024 * 1024,
        max_workspace_bytes: int = 128 * 1024 * 1024,
        max_entries: int = 20_000,
        client: httpx.Client | None = None,
    ) -> None:
        if not isinstance(worker_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", worker_id
        ):
            raise ValueError("worker_id is invalid")
        parsed = urlsplit(endpoint) if isinstance(endpoint, str) else None
        if (
            parsed is None or parsed.scheme != "https" or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        ):
            raise ValueError("worker endpoint must be a pinned HTTPS URL without credentials or query")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 1800:
            raise ValueError("worker transport timeout must be between 1 and 1800 seconds")
        if isinstance(max_archive_bytes, bool) or not isinstance(max_archive_bytes, int) or not 1024 <= max_archive_bytes <= 100 * 1024 * 1024:
            raise ValueError("worker archive limit is invalid")
        if isinstance(max_workspace_bytes, bool) or not isinstance(max_workspace_bytes, int) or not 1024 <= max_workspace_bytes <= 512 * 1024 * 1024:
            raise ValueError("worker workspace limit is invalid")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or not 1 <= max_entries <= 50_000:
            raise ValueError("worker entry limit is invalid")
        self.worker_id = worker_id
        self.endpoint = endpoint
        self.max_archive_bytes = max_archive_bytes
        self.max_workspace_bytes = max_workspace_bytes
        self.max_entries = max_entries
        self._owns_client = client is None
        if client is not None:
            self._client = client
        else:
            context = ssl.create_default_context(cafile=str(ca_bundle))
            context.check_hostname = True
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_cert_chain(
                certfile=str(client_certificate), keyfile=str(client_private_key)
            )
            self._client = httpx.Client(
                verify=context,
                follow_redirects=False,
                trust_env=False,
                timeout=httpx.Timeout(
                    connect=10.0, read=float(timeout_seconds),
                    write=float(timeout_seconds), pool=10.0,
                ),
            )

    def _archive(self, artifact: ValidationArtifact):
        root = Path(artifact.snapshot_path)
        if root.is_symlink() or not root.is_dir():
            raise ValidationWorkerTransportError("attempt snapshot is not a real directory")
        try:
            before = DockerValidationRunner._snapshot_digest(root)
        except (OSError, ValidationWorkerError) as exc:
            raise ValidationWorkerTransportError("attempt snapshot failed integrity validation") from exc
        if before != artifact.source_tree_sha256:
            raise ValidationWorkerTransportError("attempt snapshot digest changed before transport")
        patch_digest = hashlib.sha256(artifact.patch.encode("utf-8")).hexdigest()
        if patch_digest != artifact.patch_sha256:
            raise ValidationWorkerTransportError("attempt patch digest changed before transport")

        output = tempfile.TemporaryFile(mode="w+b")
        try:
            with tarfile.open(fileobj=output, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
                root_info = tarfile.TarInfo("snapshot/")
                root_info.type = tarfile.DIRTYPE
                root_info.mode = 0o700
                root_info.uid = root_info.gid = 0
                root_info.uname = root_info.gname = ""
                root_info.mtime = 0
                archive.addfile(root_info)

                entries = sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix())
                if len(entries) > self.max_entries:
                    raise ValidationWorkerTransportError("attempt snapshot exceeds the archive entry limit")
                total_bytes = 0
                for path in entries:
                    info = path.lstat()
                    relative = path.relative_to(root)
                    parts = relative.parts
                    if not parts or any(part in {"", ".", ".."} for part in parts):
                        raise ValidationWorkerTransportError("attempt snapshot contains an unsafe path")
                    if stat.S_ISLNK(info.st_mode):
                        raise ValidationWorkerTransportError("attempt snapshot contains a link")
                    arcname = "snapshot/" + relative.as_posix()
                    if stat.S_ISDIR(info.st_mode):
                        directory = tarfile.TarInfo(arcname.rstrip("/") + "/")
                        directory.type = tarfile.DIRTYPE
                        directory.mode = 0o700
                        directory.uid = directory.gid = 0
                        directory.uname = directory.gname = ""
                        directory.mtime = 0
                        archive.addfile(directory)
                    elif stat.S_ISREG(info.st_mode):
                        if info.st_nlink != 1:
                            raise ValidationWorkerTransportError("attempt snapshot contains a hard link")
                        total_bytes += info.st_size
                        if total_bytes > self.max_workspace_bytes:
                            raise ValidationWorkerTransportError("attempt snapshot exceeds the workspace limit")
                        file_info = tarfile.TarInfo(arcname)
                        file_info.type = tarfile.REGTYPE
                        file_info.size = info.st_size
                        file_info.mode = stat.S_IMODE(info.st_mode)
                        file_info.uid = file_info.gid = 0
                        file_info.uname = file_info.gname = ""
                        file_info.mtime = 0
                        with path.open("rb") as source:
                            archive.addfile(file_info, source)
                    else:
                        raise ValidationWorkerTransportError("attempt snapshot contains a special file")
            output.seek(0, 2)
            if output.tell() > self.max_archive_bytes:
                raise ValidationWorkerTransportError("compressed attempt archive exceeds the transport limit")
            output.seek(0)
            try:
                after = DockerValidationRunner._snapshot_digest(root)
            except (OSError, ValidationWorkerError) as exc:
                raise ValidationWorkerTransportError("attempt snapshot changed during transport packaging") from exc
            if after != before:
                raise ValidationWorkerTransportError("attempt snapshot changed during transport packaging")
            return output
        except Exception:
            output.close()
            raise

    def execute(
        self, *, queue_message: Mapping[str, str], artifact: ValidationArtifact
    ) -> Mapping[str, Any]:
        """Send one envelope and artifact; return only a bounded worker receipt."""
        try:
            message = parse_validation_dispatch_message(queue_message).to_dict()
        except Exception as exc:
            raise ValidationWorkerTransportError("queue envelope is invalid") from exc
        if message["worker_id"] != self.worker_id:
            raise ValidationWorkerTransportError("queue envelope targets another worker")
        if artifact.attempt_id != message["attempt_id"]:
            raise ValidationWorkerTransportError("artifact attempt does not match queue envelope")
        archive = self._archive(artifact)
        try:
            data = {
                "queue_message": json.dumps(
                    message, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                ),
                "patch": artifact.patch,
            }
            files = {
                "snapshot_archive": ("snapshot.tar.gz", archive, "application/gzip")
            }
            try:
                with self._client.stream(
                    "POST", self.endpoint, data=data, files=files
                ) as response:
                    if response.status_code != 200:
                        raise ValidationWorkerTransportError(
                            f"worker endpoint returned HTTP {response.status_code}"
                        )
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > _MAX_RESPONSE_BYTES:
                            raise ValidationWorkerTransportError(
                                "worker receipt exceeds the response limit"
                            )
            except httpx.HTTPError as exc:
                raise ValidationWorkerTransportError("authenticated worker request failed") from exc
            try:
                receipt = json.loads(
                    bytes(body),
                    object_pairs_hook=self._unique_object,
                )
            except (ValueError, UnicodeError, TypeError) as exc:
                raise ValidationWorkerTransportError("worker receipt is malformed") from exc
            if (
                not isinstance(receipt, dict)
                or receipt.get("attempt_id") != message["attempt_id"]
                or receipt.get("worker_id") != self.worker_id
                or receipt.get("collector_status") not in {"passed", "failed", "blocked"}
            ):
                raise ValidationWorkerTransportError("worker receipt does not confirm signed result collection")
            return receipt
        finally:
            archive.close()

    @staticmethod
    def _unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
