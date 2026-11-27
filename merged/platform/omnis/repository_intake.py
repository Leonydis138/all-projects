"""Immutable GitHub repository snapshot intake for trusted validation scheduling.

This service resolves mutable refs to immutable commit SHAs, downloads archives
without forwarding credentials across redirects, rejects unsafe tar entries,
and computes the exact normalized source-tree digest consumed by the worker.
It does not execute repository code or publish a dispatch.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .engineering_jobs import EngineeringJobStore
from .validation_worker import DockerValidationRunner, ValidationWorkerError


_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
_COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
_DEFAULT_ARCHIVE_LIMIT = 25 * 1024 * 1024
_DEFAULT_WORKSPACE_LIMIT = 128 * 1024 * 1024
_DEFAULT_ENTRY_LIMIT = 20000


class RepositoryIntakeError(ValueError):
    """An immutable repository snapshot could not be safely staged."""


class RepositoryArchiveProvider(Protocol):
    def resolve_commit(self, repository: str, base_ref: str) -> str:
        """Resolve a mutable Git ref to a full immutable commit SHA."""

    def download_archive(self, repository: str, commit_sha: str) -> bytes:
        """Return a bounded gzip tar archive for the exact commit SHA."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubArchiveProvider:
    """GitHub REST/codeload reader with explicit redirect and credential rules."""

    def __init__(
        self,
        *,
        token: str | None = None,
        timeout_seconds: int = 20,
        max_archive_bytes: int = _DEFAULT_ARCHIVE_LIMIT,
        opener: Any | None = None,
    ) -> None:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 60:
            raise RepositoryIntakeError("GitHub request timeout must be between 1 and 60 seconds")
        if isinstance(max_archive_bytes, bool) or not isinstance(max_archive_bytes, int) or not 1024 <= max_archive_bytes <= 100 * 1024 * 1024:
            raise RepositoryIntakeError("GitHub archive limit is invalid")
        if token is not None and (
            not isinstance(token, str) or not token.strip() or len(token) > 4096
            or any(ch.isspace() for ch in token)
        ):
            raise RepositoryIntakeError("GitHub installation token is malformed")
        self.token = token.strip() if token else None
        self.timeout_seconds = timeout_seconds
        self.max_archive_bytes = max_archive_bytes
        self._opener = opener or build_opener(_NoRedirect())

    def _headers(self, *, accept: str, authenticated: bool) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "User-Agent": "OMNIS-validation-repository-intake",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if authenticated and self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    @staticmethod
    def _read_limited(response, limit: int) -> bytes:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise RepositoryIntakeError("GitHub response exceeds the configured archive limit")
        return data

    def resolve_commit(self, repository: str, base_ref: str) -> str:
        if not _REPOSITORY.fullmatch(repository) or not EngineeringJobStore._valid_git_ref(base_ref):
            raise RepositoryIntakeError("repository or base ref is invalid")
        url = (
            "https://api.github.com/repos/"
            + quote(repository, safe="/")
            + "/commits/"
            + quote(base_ref, safe="")
        )
        request = Request(url, headers=self._headers(
            accept="application/vnd.github+json", authenticated=True
        ), method="GET")
        try:
            with self._opener.open(request, timeout=self.timeout_seconds) as response:
                if response.status != 200:
                    raise RepositoryIntakeError("GitHub commit lookup returned an unexpected status")
                raw = self._read_limited(response, 1024 * 1024)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            status = getattr(exc, "code", None)
            suffix = f" (HTTP {status})" if status else ""
            raise RepositoryIntakeError("GitHub commit lookup failed" + suffix) from exc
        try:
            document = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise RepositoryIntakeError("GitHub commit response is malformed") from exc
        commit_sha = document.get("sha") if isinstance(document, dict) else None
        if not isinstance(commit_sha, str) or not _COMMIT_SHA.fullmatch(commit_sha):
            raise RepositoryIntakeError("GitHub did not return a full immutable commit SHA")
        return commit_sha

    def download_archive(self, repository: str, commit_sha: str) -> bytes:
        if not _REPOSITORY.fullmatch(repository) or not _COMMIT_SHA.fullmatch(commit_sha):
            raise RepositoryIntakeError("repository or commit SHA is invalid")
        url = (
            "https://api.github.com/repos/"
            + quote(repository, safe="/")
            + "/tarball/"
            + commit_sha
        )
        request = Request(url, headers=self._headers(
            accept="application/vnd.github+json", authenticated=True
        ), method="GET")
        try:
            response = self._opener.open(request, timeout=self.timeout_seconds)
        except HTTPError as exc:
            if exc.code != 302:
                raise RepositoryIntakeError(f"GitHub archive request failed (HTTP {exc.code})") from exc
            location = exc.headers.get("Location")
            self._validate_codeload_redirect(repository, commit_sha, location)
            # Never forward the GitHub installation token to codeload.
            request = Request(location, headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "OMNIS-validation-repository-intake",
            }, method="GET")
            try:
                response = self._opener.open(request, timeout=self.timeout_seconds)
            except (HTTPError, URLError, TimeoutError, OSError) as follow_exc:
                raise RepositoryIntakeError("GitHub codeload archive download failed") from follow_exc
        except (URLError, TimeoutError, OSError) as exc:
            raise RepositoryIntakeError("GitHub archive request failed") from exc
        with response:
            if response.status != 200:
                raise RepositoryIntakeError("GitHub archive download returned an unexpected status")
            data = self._read_limited(response, self.max_archive_bytes)
        if not data:
            raise RepositoryIntakeError("GitHub returned an empty repository archive")
        return data

    @staticmethod
    def _validate_codeload_redirect(repository: str, commit_sha: str, location: str | None) -> None:
        if not isinstance(location, str) or not location:
            raise RepositoryIntakeError("GitHub archive redirect is missing")
        parsed = urlsplit(location)
        owner, name = repository.split("/", 1)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "codeload.github.com"
            or parsed.port not in (None, 443)
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or not parsed.path.startswith(f"/{owner}/{name}/")
            or not parsed.path.endswith("/" + commit_sha)
        ):
            raise RepositoryIntakeError("GitHub archive redirect target is not trusted")


@dataclass(slots=True)
class StagedRepositorySnapshot:
    repository: str
    base_ref: str
    base_commit_sha: str
    source_tree_sha256: str
    patch_sha256: str
    snapshot_path: Path
    _temporary_directory: tempfile.TemporaryDirectory

    def close(self) -> None:
        self._temporary_directory.cleanup()

    def __enter__(self) -> "StagedRepositorySnapshot":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False


class ValidationRepositorySnapshotIntake:
    """Stage a bounded immutable snapshot and calculate worker-identical digests."""

    def __init__(
        self,
        *,
        provider: RepositoryArchiveProvider,
        allowed_repositories: set[str],
        max_archive_bytes: int = _DEFAULT_ARCHIVE_LIMIT,
        max_workspace_bytes: int = _DEFAULT_WORKSPACE_LIMIT,
        max_entries: int = _DEFAULT_ENTRY_LIMIT,
    ) -> None:
        if not callable(getattr(provider, "resolve_commit", None)) or not callable(
            getattr(provider, "download_archive", None)
        ):
            raise RepositoryIntakeError("trusted repository archive provider is required")
        if not isinstance(allowed_repositories, (set, frozenset)) or not allowed_repositories:
            raise RepositoryIntakeError("server-owned repository allowlist is required")
        if any(not isinstance(repo, str) or not _REPOSITORY.fullmatch(repo) for repo in allowed_repositories):
            raise RepositoryIntakeError("repository allowlist contains an invalid entry")
        if isinstance(max_archive_bytes, bool) or not isinstance(max_archive_bytes, int) or not 1024 <= max_archive_bytes <= 100 * 1024 * 1024:
            raise RepositoryIntakeError("archive size limit is invalid")
        if isinstance(max_workspace_bytes, bool) or not isinstance(max_workspace_bytes, int) or not 1024 <= max_workspace_bytes <= 512 * 1024 * 1024:
            raise RepositoryIntakeError("workspace size limit is invalid")
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or not 1 <= max_entries <= 50000:
            raise RepositoryIntakeError("repository entry limit is invalid")
        self.provider = provider
        self.allowed_repositories = frozenset(allowed_repositories)
        self.max_archive_bytes = max_archive_bytes
        self.max_workspace_bytes = max_workspace_bytes
        self.max_entries = max_entries

    def stage(self, *, repository: str, base_ref: str, patch: str) -> StagedRepositorySnapshot:
        if not isinstance(repository, str) or repository not in self.allowed_repositories:
            raise RepositoryIntakeError("repository is not in the scheduler allowlist")
        if not EngineeringJobStore._valid_git_ref(base_ref):
            raise RepositoryIntakeError("base ref is invalid")
        if not isinstance(patch, str) or not patch or len(patch) > 100000:
            raise RepositoryIntakeError("proposal patch must contain 1-100000 characters")
        try:
            patch_digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        except UnicodeEncodeError as exc:
            raise RepositoryIntakeError("proposal patch is not valid UTF-8") from exc
        commit_sha = self.provider.resolve_commit(repository, base_ref)
        if not isinstance(commit_sha, str) or not _COMMIT_SHA.fullmatch(commit_sha):
            raise RepositoryIntakeError("repository provider returned an invalid commit SHA")
        archive = self.provider.download_archive(repository, commit_sha)
        if not isinstance(archive, bytes) or not archive or len(archive) > self.max_archive_bytes:
            raise RepositoryIntakeError("repository archive is empty or exceeds the configured limit")

        temporary = tempfile.TemporaryDirectory(prefix="omnis-repository-intake-")
        snapshot = Path(temporary.name) / "snapshot"
        try:
            snapshot.mkdir(mode=0o700)
            self._extract_archive(archive, snapshot)
            digest = DockerValidationRunner._snapshot_digest(snapshot)
            return StagedRepositorySnapshot(
                repository=repository,
                base_ref=base_ref,
                base_commit_sha=commit_sha,
                source_tree_sha256=digest,
                patch_sha256=patch_digest,
                snapshot_path=snapshot,
                _temporary_directory=temporary,
            )
        except (tarfile.TarError, OSError, ValidationWorkerError) as exc:
            temporary.cleanup()
            if isinstance(exc, RepositoryIntakeError):
                raise
            raise RepositoryIntakeError("repository archive could not be safely staged") from exc
        except Exception:
            temporary.cleanup()
            raise

    def extract_archive_bytes(
        self, archive: bytes, destination: str | Path
    ) -> Path:
        """Safely extract a bounded repository archive into a new private directory."""
        if not isinstance(archive, bytes) or not archive:
            raise ValidationRepositoryIntakeError("repository archive bytes are required")
        if len(archive) > self.max_archive_bytes:
            raise ValidationRepositoryIntakeError("repository archive exceeds the configured limit")
        target = Path(destination)
        if target.exists() or target.is_symlink():
            raise ValidationRepositoryIntakeError("archive destination must not already exist")
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target.mkdir(mode=0o700)
        try:
            self._extract_archive(archive, target)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return target

    def _extract_archive(self, archive_bytes: bytes, destination: Path) -> None:
        try:
            archive = tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz")
        except (tarfile.TarError, OSError) as exc:
            raise RepositoryIntakeError("repository archive is not a valid gzip tarball") from exc
        with archive:
            members = archive.getmembers()
            if not members or len(members) > self.max_entries * 2:
                raise RepositoryIntakeError("repository archive has an invalid entry count")
            roots: set[str] = set()
            parsed: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
            for member in members:
                raw = member.name
                if not isinstance(raw, str) or not raw or raw.startswith("/") or "\\" in raw or "\x00" in raw:
                    raise RepositoryIntakeError("repository archive contains an unsafe path")
                trimmed = raw.rstrip("/")
                parts = trimmed.split("/")
                if not parts or any(part in {"", ".", ".."} for part in parts):
                    raise RepositoryIntakeError("repository archive contains a path traversal")
                roots.add(parts[0])
                parsed.append((member, tuple(parts[1:])))
            if len(roots) != 1:
                raise RepositoryIntakeError("repository archive must contain exactly one top-level directory")
            root_name = next(iter(roots))
            root_member = next((member for member, relative in parsed if member.name.rstrip("/") == root_name), None)
            if root_member is None or not root_member.isdir():
                raise RepositoryIntakeError("repository archive top-level entry must be a directory")

            created_dirs: set[tuple[str, ...]] = set()
            entry_count = 0
            file_count = 0
            total_bytes = 0

            def ensure_directories(parts: tuple[str, ...]) -> None:
                nonlocal entry_count
                current = destination
                for index, part in enumerate(parts, start=1):
                    current = current / part
                    key = parts[:index]
                    if key not in created_dirs:
                        try:
                            current.mkdir(mode=0o700)
                        except FileExistsError:
                            if not current.is_dir() or current.is_symlink():
                                raise RepositoryIntakeError("archive path collides with a non-directory")
                        created_dirs.add(key)
                        entry_count += 1
                        if entry_count > self.max_entries:
                            raise RepositoryIntakeError("repository archive exceeds the entry-count limit")
                        os.chmod(current, 0o700)

            for member, relative in parsed:
                if not relative:
                    if not member.isdir():
                        raise RepositoryIntakeError("repository archive root is not a directory")
                    continue
                if not (member.isdir() or member.isreg()):
                    raise RepositoryIntakeError("repository archive contains a symlink, hardlink, or special file")
                if any(DockerValidationRunner._ignored(part) for part in relative):
                    continue
                if member.isdir():
                    ensure_directories(relative)
                    continue
                if member.size < 0:
                    raise RepositoryIntakeError("repository archive contains a negative file size")
                total_bytes += member.size
                file_count += 1
                entry_count += 1
                if total_bytes > self.max_workspace_bytes:
                    raise RepositoryIntakeError("repository snapshot exceeds the configured workspace size")
                if entry_count > self.max_entries or file_count > self.max_entries:
                    raise RepositoryIntakeError("repository archive exceeds the file or entry-count limit")
                ensure_directories(relative[:-1])
                target = destination.joinpath(*relative)
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                file_mode = 0o600 | (member.mode & 0o100)
                try:
                    descriptor = os.open(target, flags, file_mode)
                except OSError as exc:
                    raise RepositoryIntakeError("repository archive contains a duplicate or unsafe file path") from exc
                source = archive.extractfile(member)
                if source is None:
                    os.close(descriptor)
                    raise RepositoryIntakeError("repository archive file content is missing")
                written = 0
                with os.fdopen(descriptor, "wb") as output, source:
                    while written < member.size:
                        chunk = source.read(min(1024 * 1024, member.size - written))
                        if not chunk:
                            raise RepositoryIntakeError("repository archive file is truncated")
                        output.write(chunk)
                        written += len(chunk)
                os.chmod(target, file_mode)

