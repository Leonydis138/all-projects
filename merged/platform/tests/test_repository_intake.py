"""Security tests for immutable GitHub repository snapshot intake."""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
from email.message import Message
from urllib.error import HTTPError

import pytest

from omnis.repository_intake import (
    GitHubArchiveProvider,
    RepositoryIntakeError,
    ValidationRepositorySnapshotIntake,
)
from omnis.validation_worker import DockerValidationRunner


COMMIT = "a" * 40


class FakeArchiveProvider:
    def __init__(self, archive, commit=COMMIT):
        self.archive = archive
        self.commit = commit
        self.calls = []

    def resolve_commit(self, repository, base_ref):
        self.calls.append(("resolve", repository, base_ref))
        return self.commit

    def download_archive(self, repository, commit_sha):
        self.calls.append(("download", repository, commit_sha))
        return self.archive


def make_tar(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        root = tarfile.TarInfo("owner-repo-root/")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        for name, kind, value in entries:
            info = tarfile.TarInfo("owner-repo-root/" + name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                archive.addfile(info)
            elif kind == "hardlink":
                info.type = tarfile.LNKTYPE
                info.linkname = "owner-repo-root/app.py"
                archive.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                archive.addfile(info)
            else:
                if isinstance(value, tuple):
                    data, mode = value
                    info.mode = mode
                else:
                    data = value
                    info.mode = 0o644
                info.type = tarfile.REGTYPE
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def intake(provider, **kwargs):
    return ValidationRepositorySnapshotIntake(
        provider=provider,
        allowed_repositories={"owner/repo"},
        **kwargs,
    )


def test_stages_immutable_commit_and_matches_worker_normalized_tree_digest(tmp_path):
    archive = make_tar([
        ("app.py", "file", b"print('trusted')\n"),
        (".git", "dir", None),
        (".git/config", "file", b"ignored"),
        (".env", "file", b"secret=ignored"),
        ("src", "dir", None),
        ("src/lib.py", "file", b"VALUE = 42\n"),
    ])
    provider = FakeArchiveProvider(archive)
    patch = "diff --git a/app.py b/app.py\n+print('validated')\n"
    staged = intake(provider).stage(repository="owner/repo", base_ref="main", patch=patch)
    try:
        assert staged.base_commit_sha == COMMIT
        assert staged.repository == "owner/repo"
        assert staged.patch_sha256 == hashlib.sha256(patch.encode()).hexdigest()
        copied = tmp_path / "worker-copy"
        DockerValidationRunner._copy_snapshot(staged.snapshot_path, copied, 1024 * 1024)
        assert staged.source_tree_sha256 == DockerValidationRunner._snapshot_digest(copied)
        assert (staged.snapshot_path / "app.py").read_text(encoding="utf-8") == "print('trusted')\n"
        assert not (staged.snapshot_path / ".git").exists()
        assert not (staged.snapshot_path / ".env").exists()
        assert provider.calls == [
            ("resolve", "owner/repo", "main"),
            ("download", "owner/repo", COMMIT),
        ]
    finally:
        path = staged.snapshot_path
        staged.close()
        assert not path.exists()


def test_unallowlisted_repository_and_invalid_ref_fail_before_network():
    provider = FakeArchiveProvider(b"not-used")
    service = intake(provider)
    with pytest.raises(RepositoryIntakeError, match="allowlist"):
        service.stage(repository="attacker/repo", base_ref="main", patch="patch")
    with pytest.raises(RepositoryIntakeError, match="base ref"):
        service.stage(repository="owner/repo", base_ref="../main", patch="patch")
    assert provider.calls == []


def test_rejects_provider_commit_that_is_not_a_full_sha():
    provider = FakeArchiveProvider(b"unused", commit="main")
    with pytest.raises(RepositoryIntakeError, match="commit SHA"):
        intake(provider).stage(repository="owner/repo", base_ref="main", patch="patch")


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_rejects_links_and_special_archive_entries(kind):
    archive = make_tar([("unsafe", kind, None)])
    with pytest.raises(RepositoryIntakeError, match="symlink, hardlink, or special"):
        intake(FakeArchiveProvider(archive)).stage(
            repository="owner/repo", base_ref="main", patch="patch"
        )


def test_rejects_archive_path_traversal_and_multiple_roots():
    traversal = make_tar([("../escape", "file", b"no")])
    with pytest.raises(RepositoryIntakeError, match="path traversal"):
        intake(FakeArchiveProvider(traversal)).stage(
            repository="owner/repo", base_ref="main", patch="patch"
        )

    multi = io.BytesIO()
    with tarfile.open(fileobj=multi, mode="w:gz") as archive:
        for name in ("root-one/", "root-two/"):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
    with pytest.raises(RepositoryIntakeError, match="exactly one top-level"):
        intake(FakeArchiveProvider(multi.getvalue())).stage(
            repository="owner/repo", base_ref="main", patch="patch"
        )


def test_rejects_workspace_and_archive_size_overruns():
    oversized_workspace = make_tar([("large.bin", "file", b"x" * 2048)])
    with pytest.raises(RepositoryIntakeError, match="workspace size"):
        intake(FakeArchiveProvider(oversized_workspace), max_workspace_bytes=1024).stage(
            repository="owner/repo", base_ref="main", patch="patch"
        )

    large_payload = b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(64))
    large_archive = make_tar([("random.bin", "file", large_payload)])
    with pytest.raises(RepositoryIntakeError, match="archive is empty or exceeds"):
        intake(FakeArchiveProvider(large_archive), max_archive_bytes=1024).stage(
            repository="owner/repo", base_ref="main", patch="patch"
        )


class FakeResponse:
    def __init__(self, body, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}

    def read(self, limit=-1):
        return self.body if limit < 0 else self.body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class RedirectOpener:
    def __init__(self, archive, location):
        self.archive = archive
        self.location = location
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        if len(self.requests) == 1:
            headers = Message()
            headers["Location"] = self.location
            raise HTTPError(request.full_url, 302, "Found", headers, io.BytesIO())
        return FakeResponse(self.archive)


def test_github_archive_redirect_never_forwards_installation_token():
    archive = make_tar([("app.py", "file", b"pass")])
    location = f"https://codeload.github.com/owner/repo/legacy.tar.gz/{COMMIT}"
    opener = RedirectOpener(archive, location)
    provider = GitHubArchiveProvider(token="short-lived-token", opener=opener)
    assert provider.download_archive("owner/repo", COMMIT) == archive
    assert opener.requests[0].headers.get("Authorization") == "Bearer short-lived-token"
    assert opener.requests[1].headers.get("Authorization") is None


def test_github_archive_rejects_untrusted_redirect_host():
    opener = RedirectOpener(b"unused", f"https://attacker.invalid/owner/repo/archive/{COMMIT}")
    provider = GitHubArchiveProvider(token="short-lived-token", opener=opener)
    with pytest.raises(RepositoryIntakeError, match="redirect target"):
        provider.download_archive("owner/repo", COMMIT)
    assert len(opener.requests) == 1


class SingleResponseOpener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        return self.response


def test_github_commit_resolution_uses_authenticated_api_and_full_sha():
    opener = SingleResponseOpener(FakeResponse(json.dumps({"sha": COMMIT}).encode()))
    provider = GitHubArchiveProvider(token="installation-token", opener=opener)
    assert provider.resolve_commit("owner/repo", "feature/immutable-intake") == COMMIT
    request = opener.requests[0]
    assert request.full_url.endswith("/commits/feature%2Fimmutable-intake")
    assert request.headers.get("Authorization") == "Bearer installation-token"


def test_github_commit_resolution_rejects_abbreviated_sha():
    opener = SingleResponseOpener(FakeResponse(json.dumps({"sha": "abc123"}).encode()))
    provider = GitHubArchiveProvider(opener=opener)
    with pytest.raises(RepositoryIntakeError, match="full immutable commit SHA"):
        provider.resolve_commit("owner/repo", "main")


def test_intake_preserves_owner_executable_bit_for_fixed_validation_commands(tmp_path):
    archive = make_tar([("scripts/check.sh", "file", (b"#!/bin/sh\\nexit 0\\n", 0o755))])
    staged = intake(FakeArchiveProvider(archive)).stage(
        repository="owner/repo", base_ref="main", patch="patch"
    )
    try:
        source_mode = staged.snapshot_path.joinpath("scripts/check.sh").stat().st_mode & 0o777
        copied = tmp_path / "worker-copy"
        DockerValidationRunner._copy_snapshot(staged.snapshot_path, copied, 1024 * 1024)
        copied_mode = copied.joinpath("scripts/check.sh").stat().st_mode & 0o777
        assert source_mode == 0o700
        assert copied_mode == source_mode
        assert staged.source_tree_sha256 == DockerValidationRunner._snapshot_digest(copied)
    finally:
        staged.close()
