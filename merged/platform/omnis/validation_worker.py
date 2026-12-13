"""Disposable, no-network Docker validation runner.

This module is deliberately not wired into the API. It must run as a dedicated
worker on a host whose Docker daemon is not shared with untrusted workloads.
Only operator-defined command policies are executed; proposal text is never
interpreted as a command.
"""
from __future__ import annotations

import hashlib
import os
import re
import selectors
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class ValidationWorkerError(RuntimeError):
    """The worker could not safely prepare or start an isolated validation."""


@dataclass(frozen=True)
class ValidationLimits:
    timeout_seconds: int = 300
    memory: str = "1g"
    cpus: str = "1.0"
    pids: int = 128
    workspace_bytes: int = 128 * 1024 * 1024
    output_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if not isinstance(self.timeout_seconds, int) or isinstance(self.timeout_seconds, bool) or not 1 <= self.timeout_seconds <= 900:
            raise ValueError("timeout_seconds must be between 1 and 900")
        if self.memory not in {"256m", "512m", "1g", "2g"}:
            raise ValueError("memory must be one of 256m, 512m, 1g, or 2g")
        if self.cpus not in {"0.5", "1.0", "2.0"}:
            raise ValueError("cpus must be one of 0.5, 1.0, or 2.0")
        if not isinstance(self.pids, int) or isinstance(self.pids, bool) or not 16 <= self.pids <= 256:
            raise ValueError("pids must be between 16 and 256")
        if not isinstance(self.workspace_bytes, int) or isinstance(self.workspace_bytes, bool) or not 1024 * 1024 <= self.workspace_bytes <= 512 * 1024 * 1024:
            raise ValueError("workspace_bytes must be between 1 MiB and 512 MiB")
        if not isinstance(self.output_bytes, int) or isinstance(self.output_bytes, bool) or not 4096 <= self.output_bytes <= 4 * 1024 * 1024:
            raise ValueError("output_bytes must be between 4 KiB and 4 MiB")


@dataclass(frozen=True)
class ValidationPolicy:
    """Trusted, operator-owned policy. Never construct this from proposal JSON."""

    policy_id: str
    image: str
    commands: tuple[tuple[str, ...], ...]

    def __post_init__(self) -> None:
        if not isinstance(self.policy_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,100}", self.policy_id):
            raise ValueError("policy_id is invalid")
        if not isinstance(self.image, str) or not re.fullmatch(r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}", self.image):
            raise ValueError("runner image must be pinned by sha256 digest")
        if not self.commands or len(self.commands) > 16:
            raise ValueError("policy must define 1-16 fixed commands")
        for command in self.commands:
            if not isinstance(command, tuple) or not 1 <= len(command) <= 32:
                raise ValueError("each command must be a non-empty argv tuple")
            if any(not isinstance(arg, str) or not arg or len(arg) > 512 or "\x00" in arg
                   for arg in command):
                raise ValueError("command arguments must be non-empty bounded strings")


@dataclass(frozen=True)
class ValidationResult:
    status: str
    exit_code: int | None
    patch_sha256: str
    runner_id: str
    runner_version: str
    started_at: str
    completed_at: str
    report: dict


class DockerValidationRunner:
    """Run fixed validation commands in a disposable, constrained container."""

    VERSION = "0.1.0"
    RUNNER_ID = "omnis-docker-validation"
    _EXCLUDED_NAMES = {
        ".git", ".hg", ".svn", ".env", ".venv", "venv", "node_modules",
        "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
        ".ssh", ".aws", ".azure", ".config", ".npmrc", ".pypirc",
        ".netrc", "credentials.json", "service-account.json",
    }

    def __init__(
        self,
        limits: ValidationLimits | None = None,
        docker_binary: str = "docker",
        create_timeout_seconds: int = 20,
    ) -> None:
        self.limits = limits or ValidationLimits()
        if not isinstance(docker_binary, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", docker_binary):
            raise ValueError("docker_binary must be an executable path")
        if not isinstance(create_timeout_seconds, int) or isinstance(create_timeout_seconds, bool) or not 1 <= create_timeout_seconds <= 120:
            raise ValueError("create_timeout_seconds must be between 1 and 120")
        self.docker_binary = docker_binary
        self.create_timeout_seconds = create_timeout_seconds

    def preflight(self) -> str:
        """Verify a non-root worker can reach the Docker daemon before claiming work."""
        if os.getuid() == 0:
            raise ValidationWorkerError("validation worker must run as a non-root host user")
        try:
            completed = subprocess.run(
                [
                    self.docker_binary,
                    "info",
                    "--format",
                    "{{.ServerVersion}}",
                ],
                capture_output=True,
                text=True,
                timeout=self.create_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValidationWorkerError("Docker daemon preflight failed") from exc
        version = completed.stdout.strip()
        if (
            completed.returncode != 0
            or not re.fullmatch(r"\\d+\\.\\d+(?:\\.\\d+)?(?:[-+][A-Za-z0-9._-]+)?", version)
        ):
            raise ValidationWorkerError("Docker daemon is unavailable or returned an invalid version")
        return version

    @classmethod
    def _ignored(cls, name: str) -> bool:
        lowered = name.lower()
        return (
            name in cls._EXCLUDED_NAMES
            or name.startswith(".env")
            or lowered.startswith(("credentials.", "secret."))
            or lowered.endswith((".pem", ".key", ".p12", ".pfx"))
            or lowered in {"id_rsa", "id_ed25519", "known_hosts", "authorized_keys"}
        )

    @classmethod
    def _copy_snapshot(cls, source: Path, destination: Path, max_bytes: int) -> int:
        if source.is_symlink():
            raise ValidationWorkerError("repository snapshot root may not be a symlink")
        source = source.resolve(strict=True)
        if not source.is_dir():
            raise ValidationWorkerError("repository snapshot must be a directory")
        total = 0
        file_count = 0
        entry_count = 0
        for root, dirs, files in os.walk(source, topdown=True, followlinks=False):
            root_path = Path(root)
            kept_dirs = []
            for name in dirs:
                candidate = root_path / name
                if candidate.is_symlink():
                    raise ValidationWorkerError("repository snapshots may not contain symlinks")
                if cls._ignored(name):
                    continue
                try:
                    metadata = candidate.lstat()
                except OSError as exc:
                    raise ValidationWorkerError("unable to inspect repository snapshot") from exc
                if not stat.S_ISDIR(metadata.st_mode):
                    raise ValidationWorkerError("repository snapshots may contain only regular directories")
                entry_count += 1
                if entry_count > 20000:
                    raise ValidationWorkerError("repository snapshot exceeds the entry-count limit")
                kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in files:
                candidate = root_path / name
                if candidate.is_symlink():
                    raise ValidationWorkerError("repository snapshots may not contain symlinks")
                if cls._ignored(name):
                    continue
                try:
                    metadata = candidate.lstat()
                except OSError as exc:
                    raise ValidationWorkerError("unable to inspect repository snapshot") from exc
                if not stat.S_ISREG(metadata.st_mode):
                    raise ValidationWorkerError("repository snapshots may contain only regular files")
                if metadata.st_nlink != 1:
                    raise ValidationWorkerError("repository snapshots may not contain hard-linked files")
                size = metadata.st_size
                total += size
                file_count += 1
                entry_count += 1
                if total > max_bytes:
                    raise ValidationWorkerError("repository snapshot exceeds the configured size limit")
                if file_count > 20000 or entry_count > 20000:
                    raise ValidationWorkerError("repository snapshot exceeds the file or entry-count limit")
        shutil.copytree(
            source,
            destination,
            ignore=lambda _directory, names: [name for name in names if cls._ignored(name)],
            symlinks=False,
        )
        for root, _dirs, files in os.walk(destination):
            root_path = Path(root)
            os.chmod(root_path, root_path.stat().st_mode | 0o700)
            for name in files:
                item = root_path / name
                os.chmod(item, item.stat().st_mode | 0o600)
        return total

    @staticmethod
    def _snapshot_digest(root: Path) -> str:
        digest = hashlib.sha256()
        for item in sorted(root.rglob("*"), key=lambda path: path.relative_to(root).as_posix()):
            if item.is_symlink():
                raise ValidationWorkerError("copied repository snapshot unexpectedly contains a symlink")
            if not item.is_file():
                continue
            relative = item.relative_to(root).as_posix().encode("utf-8")
            digest.update(relative + b"\\x00")
            digest.update(f"{stat.S_IMODE(item.stat().st_mode):o}".encode("ascii") + b"\\x00")
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _script(policy: ValidationPolicy) -> str:
        lines = [
            "set -eu",
            "git apply --check --whitespace=error /input/patch",
            "git apply --whitespace=error /input/patch",
        ]
        for index, argv in enumerate(policy.commands, start=1):
            lines.append("printf '\\n[omnis] validation command %d\\n' " + str(index))
            lines.append(" ".join(shlex.quote(arg) for arg in argv))
        return "\n".join(lines)

    def _docker_create_args(self, name: str, workspace: Path, patch_file: Path,
                            policy: ValidationPolicy) -> list[str]:
        return [
            self.docker_binary, "create",
            "--name", name,
            "--label", "org.omnis.validation=true",
            "--label", "org.omnis.validation.policy=" + policy.policy_id,
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true",
            "--pids-limit", str(self.limits.pids),
            "--ulimit", "core=0",
            "--ulimit", "nofile=1024:1024",
            "--memory", self.limits.memory,
            "--cpus", self.limits.cpus,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--memory-swap", self.limits.memory,
            "--workdir", "/workspace",
            "--tmpfs", (
                f"/workspace:rw,nosuid,nodev,size={self.limits.workspace_bytes},"
                f"uid={os.getuid()},gid={os.getgid()},mode=0700"
            ),
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--env", "HOME=/tmp",
            "--env", "TMPDIR=/tmp",
            "--mount", f"type=bind,src={patch_file.parent},dst=/input,readonly",
            policy.image,
            "/bin/sh", "-lc", self._script(policy),
        ]

    def _verify_container_absent(self, container_id: str) -> None:
        """Independently confirm Docker no longer has the exact container ID."""
        try:
            inspected = subprocess.run(
                [self.docker_binary, "container", "inspect", "--format", "{{.Id}}", container_id],
                capture_output=True, text=True, timeout=self.create_timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValidationWorkerError(
                "unable to independently verify validation container removal"
            ) from exc
        expected_error = f"Error: No such object: {container_id}"
        if (
            inspected.returncode != 1
            or inspected.stdout.strip()
            or inspected.stderr.strip() != expected_error
        ):
            raise ValidationWorkerError(
                "Docker could not independently verify validation container removal"
            )

    def run(
        self, repository_snapshot: str | Path, patch: str, policy: ValidationPolicy,
        *, expected_patch_sha256: str | None = None,
        expected_source_tree_sha256: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ValidationResult:
        if not isinstance(patch, str) or not patch or len(patch.encode("utf-8")) > 100_000:
            raise ValidationWorkerError("patch must be non-empty UTF-8 text no larger than 100 KB")
        if not isinstance(policy, ValidationPolicy):
            raise ValidationWorkerError("an operator-defined ValidationPolicy is required")
        if os.getuid() == 0:
            raise ValidationWorkerError("validation worker must run as a non-root host user")
        patch_digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        if expected_patch_sha256 is not None:
            if not re.fullmatch(r"[0-9a-f]{64}", expected_patch_sha256):
                raise ValidationWorkerError("expected patch digest is malformed")
            if patch_digest != expected_patch_sha256:
                raise ValidationWorkerError("patch digest differs from signed manifest")
        if expected_source_tree_sha256 is not None and not re.fullmatch(
            r"[0-9a-f]{64}", expected_source_tree_sha256
        ):
            raise ValidationWorkerError("expected source snapshot digest is malformed")
        started = datetime.now(timezone.utc)
        started_clock = time.monotonic()
        status = "failed"
        exit_code: int | None = None
        timed_out = False
        output_limited = False
        cancelled = False
        if cancel_event is not None and not isinstance(cancel_event, threading.Event):
            raise ValidationWorkerError("cancel_event must be a threading.Event")
        container_name = "omnis-validation-" + uuid4().hex
        created = False

        with tempfile.TemporaryDirectory(prefix="omnis-validation-") as temp:
            root = Path(temp)
            workspace = root / "workspace"
            patch_dir = root / "input"
            patch_dir.mkdir(mode=0o700)
            self._copy_snapshot(Path(repository_snapshot), workspace, self.limits.workspace_bytes)
            patch_file = patch_dir / "patch"
            patch_file.write_text(patch, encoding="utf-8", newline="\n")
            snapshot_digest = self._snapshot_digest(workspace)
            if (
                expected_source_tree_sha256 is not None
                and snapshot_digest != expected_source_tree_sha256
            ):
                raise ValidationWorkerError("source snapshot digest differs from signed manifest")

            try:
                inspect = subprocess.run(
                    [self.docker_binary, "image", "inspect", "--format", "{{.Id}}", policy.image],
                    capture_output=True, text=True, timeout=self.create_timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValidationWorkerError("Docker image inspection failed") from exc
            if inspect.returncode != 0:
                raise ValidationWorkerError("pinned validation image is not present locally")
            image_id = inspect.stdout.strip()
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
                raise ValidationWorkerError("Docker did not return a valid immutable image ID")

            try:
                create = subprocess.run(
                    self._docker_create_args(container_name, workspace, patch_file, policy),
                    capture_output=True, text=True, timeout=self.create_timeout_seconds,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValidationWorkerError("unable to create isolated validation container") from exc
            if create.returncode != 0:
                detail = (create.stderr or create.stdout or "unknown Docker error")[-2000:]
                raise ValidationWorkerError("Docker container creation failed: " + detail)
            # A successful create has allocated a named container even if the
            # CLI response is malformed. Mark it for cleanup before validating
            # stdout, and use our generated name as the safe fallback reference.
            created = True
            container_ref = container_name
            container_id = create.stdout.strip()
            try:
                if not re.fullmatch(r"[0-9a-f]{12,64}", container_id):
                    raise ValidationWorkerError("Docker returned an invalid container identifier")
                container_ref = container_id
                copied = subprocess.run(
                    [self.docker_binary, "cp", "--archive", f"{workspace}/.",
                     f"{container_id}:/workspace/"],
                    capture_output=True, text=True, timeout=self.create_timeout_seconds,
                    check=False,
                )
                if copied.returncode != 0:
                    detail = (copied.stderr or copied.stdout or "unknown Docker copy error")[-2000:]
                    raise ValidationWorkerError("unable to populate bounded workspace: " + detail)
                process = subprocess.Popen(
                    [self.docker_binary, "start", "--attach", container_id],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                )
                collected = {"stdout": bytearray(), "stderr": bytearray()}
                deadline = time.monotonic() + self.limits.timeout_seconds
                with selectors.DefaultSelector() as selector:
                    assert process.stdout is not None and process.stderr is not None
                    selector.register(process.stdout, selectors.EVENT_READ, data="stdout")
                    selector.register(process.stderr, selectors.EVENT_READ, data="stderr")
                    while selector.get_map() or process.poll() is None:
                        if cancel_event is not None and cancel_event.is_set():
                            cancelled = True
                            break
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            timed_out = True
                            break
                        events = selector.select(min(0.25, remaining))
                        for key, _ in events:
                            chunk = os.read(key.fd, 65536)
                            if not chunk:
                                selector.unregister(key.fileobj)
                                continue
                            total_collected = len(collected["stdout"]) + len(collected["stderr"])
                            available = self.limits.output_bytes - total_collected
                            collected[key.data].extend(chunk[:max(0, available)])
                            if len(chunk) > available:
                                output_limited = True
                                break
                        if output_limited:
                            break
                if timed_out or output_limited or cancelled:
                    subprocess.run([self.docker_binary, "kill", container_id],
                                   capture_output=True, timeout=10, check=False)
                    process.terminate()
                try:
                    exit_code = process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    exit_code = process.wait(timeout=5)
                stdout = bytes(collected["stdout"]).decode("utf-8", errors="replace")
                stderr = bytes(collected["stderr"]).decode("utf-8", errors="replace")
                if timed_out or output_limited or cancelled:
                    status = "blocked"
                    exit_code = 124 if timed_out else 126 if cancelled else 125
                else:
                    status = "passed" if exit_code == 0 else "failed"
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValidationWorkerError("isolated validation execution failed") from exc
            finally:
                if created:
                    try:
                        removed = subprocess.run(
                            [self.docker_binary, "rm", "--force", container_ref],
                            capture_output=True, timeout=15, check=False,
                        )
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        raise ValidationWorkerError("unable to remove validation container") from exc
                    if removed.returncode != 0:
                        raise ValidationWorkerError("Docker could not remove validation container")
                    self._verify_container_absent(container_ref)

        completed = datetime.now(timezone.utc)
        report = {
            "schema_version": 1,
            "policy_id": policy.policy_id,
            "runner_image": policy.image,
            "runner_image_id": image_id,
            "base_snapshot_sha256": snapshot_digest,
            "patch_sha256": patch_digest,
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output_limited": output_limited,
            "cancelled": cancelled,
            "cleanup_verified": True,
            "duration_ms": round((time.monotonic() - started_clock) * 1000),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_sha256": hashlib.sha256(bytes(collected["stdout"])).hexdigest(),
            "stderr_sha256": hashlib.sha256(bytes(collected["stderr"])).hexdigest(),
        }
        # Return evidence only. Persistence and PostgreSQL JSONB digesting are
        # intentionally separate responsibilities and are not implied here.
        return ValidationResult(
            status=status,
            exit_code=exit_code,
            patch_sha256=patch_digest,
            runner_id=self.RUNNER_ID,
            runner_version=self.VERSION,
            started_at=started.isoformat(),
            completed_at=completed.isoformat(),
            report=report,
        )
