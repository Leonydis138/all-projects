from __future__ import annotations

import pytest

from omnis.validation_worker import (
    DockerValidationRunner,
    ValidationLimits,
    ValidationPolicy,
    ValidationWorkerError,
)


IMAGE = "ghcr.io/example/omnis-validator@sha256:" + ("a" * 64)


def policy(commands=(("python", "-m", "pytest", "-q"),)):
    return ValidationPolicy("python-tests-v1", IMAGE, commands)


def test_policy_requires_digest_pinned_image_and_fixed_argv():
    with pytest.raises(ValueError, match="pinned"):
        ValidationPolicy("python-tests-v1", "ghcr.io/example/validator:latest",
                         (("python", "-m", "pytest"),))
    with pytest.raises(ValueError, match="commands"):
        ValidationPolicy("python-tests-v1", IMAGE, ())
    with pytest.raises(ValueError, match="arguments"):
        ValidationPolicy("python-tests-v1", IMAGE, (("python", "\x00bad"),))


def test_policy_arguments_are_shell_quoted_not_interpreted():
    selected = policy((("echo", "safe; touch /tmp/should-not-exist"),))
    script = DockerValidationRunner._script(selected)
    assert "git apply --check --whitespace=error /input/patch" in script
    assert "'safe; touch /tmp/should-not-exist'" in script
    assert "network" not in script


def test_limits_enforce_hard_upper_bounds():
    with pytest.raises(ValueError, match="timeout_seconds"):
        ValidationLimits(timeout_seconds=901)
    with pytest.raises(ValueError, match="memory"):
        ValidationLimits(memory="8g")
    with pytest.raises(ValueError, match="pids"):
        ValidationLimits(pids=1000)


def test_snapshot_excludes_vcs_dependencies_and_secret_material(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    (source / "app.py").write_text("print('real source')", encoding="utf-8")
    (source / ".env").write_text("API_KEY=not-for-worker", encoding="utf-8")
    (source / ".env.local").write_text("TOKEN=not-for-worker", encoding="utf-8")
    (source / "private.pem").write_text("private key", encoding="utf-8")
    (source / ".git").mkdir()
    (source / ".git" / "config").write_text("remote = private", encoding="utf-8")
    (source / "node_modules").mkdir()
    (source / "node_modules" / "large.js").write_text("dependency", encoding="utf-8")

    copied = DockerValidationRunner._copy_snapshot(source, target, 1024)
    assert copied == len("print('real source')")
    assert (target / "app.py").read_text(encoding="utf-8") == "print('real source')"
    assert not (target / ".env").exists()
    assert not (target / ".env.local").exists()
    assert not (target / "private.pem").exists()
    assert not (target / ".git").exists()
    assert not (target / "node_modules").exists()


def test_snapshot_rejects_symlinks(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (source / "escape").symlink_to(outside)
    with pytest.raises(ValidationWorkerError, match="symlinks"):
        DockerValidationRunner._copy_snapshot(source, target, 1024)


def test_snapshot_rejects_oversized_workspace(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    (source / "large.bin").write_bytes(b"x" * 32)
    with pytest.raises(ValidationWorkerError, match="size limit"):
        DockerValidationRunner._copy_snapshot(source, target, 16)


def test_docker_args_enforce_isolation_and_do_not_mount_host_docker_socket(tmp_path):
    workspace = tmp_path / "workspace"
    patch_file = tmp_path / "input" / "patch"
    args = DockerValidationRunner()._docker_create_args(
        "omnis-validation-test", workspace, patch_file, policy()
    )
    joined = " ".join(args)
    for required in (
        "--network none", "--read-only", "--cap-drop ALL",
        "--security-opt no-new-privileges:true", "--pids-limit 128",
        "--ulimit core=0", "--ulimit nofile=1024:1024",
        "--memory 1g", "--memory-swap 1g", "--cpus 1.0",
        "dst=/input,readonly",
    ):
        assert required in joined
    workspace_mount = next(arg for arg in args if arg.startswith("/workspace:rw,nosuid,nodev,size="))
    assert "uid=" in workspace_mount and "gid=" in workspace_mount and "mode=0700" in workspace_mount
    assert "dst=/workspace" not in joined
    assert "/var/run/docker.sock" not in joined
    assert "--privileged" not in args


def test_run_rejects_empty_patch_before_touching_docker(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(ValidationWorkerError, match="patch"):
        DockerValidationRunner().run(source, "", policy())


def test_run_requires_operator_policy_not_proposal_payload(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(ValidationWorkerError, match="operator-defined"):
        DockerValidationRunner().run(source, "diff --git a/a b/a", {"commands": ["pytest"]})

def test_snapshot_digest_binds_paths_contents_and_executable_modes(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    app = source / "app.py"
    app.write_text("print('one')", encoding="utf-8")
    DockerValidationRunner._copy_snapshot(source, target, 1024)
    first = DockerValidationRunner._snapshot_digest(target)

    app.write_text("print('two')", encoding="utf-8")
    second_target = tmp_path / "snapshot-two"
    DockerValidationRunner._copy_snapshot(source, second_target, 1024)
    second = DockerValidationRunner._snapshot_digest(second_target)
    assert first != second

    app.chmod(0o755)
    third_target = tmp_path / "snapshot-three"
    DockerValidationRunner._copy_snapshot(source, third_target, 1024)
    third = DockerValidationRunner._snapshot_digest(third_target)
    assert second != third


def test_run_refuses_root_host_user(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 0)
    with pytest.raises(ValidationWorkerError, match="non-root"):
        DockerValidationRunner().run(source, "diff --git a/a b/a", policy())


def test_run_rejects_signed_patch_digest_mismatch_before_docker(monkeypatch, tmp_path):
    import hashlib

    source = tmp_path / "source"
    source.mkdir()
    patch = "diff --git a/app.py b/app.py\\n+trusted\\n"
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 1000)
    monkeypatch.setattr(
        "omnis.validation_worker.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Docker must not be invoked")),
    )
    with pytest.raises(ValidationWorkerError, match="patch digest differs"):
        DockerValidationRunner().run(
            source, patch, policy(),
            expected_patch_sha256="0" * 64,
        )


def test_run_rejects_signed_snapshot_digest_mismatch_before_docker(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('trusted')", encoding="utf-8")
    patch = "diff --git a/app.py b/app.py\\n+trusted\\n"
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 1000)
    monkeypatch.setattr(
        "omnis.validation_worker.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("Docker must not be invoked")),
    )
    with pytest.raises(ValidationWorkerError, match="source snapshot digest differs"):
        DockerValidationRunner().run(
            source, patch, policy(),
            expected_patch_sha256=__import__("hashlib").sha256(patch.encode()).hexdigest(),
            expected_source_tree_sha256="0" * 64,
        )


def test_snapshot_rejects_special_files_without_opening_them(tmp_path):
    import os

    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    os.mkfifo(source / "worker-pipe")
    with pytest.raises(ValidationWorkerError, match="regular files"):
        DockerValidationRunner._copy_snapshot(source, target, 1024)


def test_snapshot_rejects_hardlinked_files(tmp_path):
    import os

    source = tmp_path / "source"
    target = tmp_path / "snapshot"
    source.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("not an isolated copy", encoding="utf-8")
    os.link(outside, source / "linked.txt")
    with pytest.raises(ValidationWorkerError, match="hard-linked"):
        DockerValidationRunner._copy_snapshot(source, target, 1024)


def test_runner_cancels_active_container_and_verifies_removal(monkeypatch, tmp_path):
    import os
    import threading
    import subprocess
    from types import SimpleNamespace
    import hashlib

    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('safe')\\n", encoding="utf-8")
    patch = "diff --git a/app.py b/app.py\\n+print('validated')\\n"
    calls = []
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 1000)

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1:3] == ["image", "inspect"]:
            return SimpleNamespace(returncode=0, stdout="sha256:" + "b" * 64, stderr="")
        if args[1] == "create":
            return SimpleNamespace(returncode=0, stdout="a" * 64, stderr="")
        if args[1:3] == ["container", "inspect"]:
            return SimpleNamespace(
                returncode=1, stdout="", stderr="Error: No such object: " + args[-1]
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            self.returncode = None
            out_r, out_w = os.pipe()
            err_r, err_w = os.pipe()
            os.close(out_w)
            os.close(err_w)
            self.stdout = os.fdopen(out_r, "rb", buffering=0)
            self.stderr = os.fdopen(err_r, "rb", buffering=0)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    monkeypatch.setattr("omnis.validation_worker.subprocess.run", fake_run)
    monkeypatch.setattr("omnis.validation_worker.subprocess.Popen", FakeProcess)
    cancel = threading.Event()
    cancel.set()

    result = DockerValidationRunner().run(
        source,
        patch,
        policy(),
        expected_patch_sha256=hashlib.sha256(patch.encode()).hexdigest(),
        expected_source_tree_sha256=DockerValidationRunner._snapshot_digest(source),
        cancel_event=cancel,
    )

    assert result.status == "blocked"
    assert result.exit_code == 126
    assert result.report["cancelled"] is True
    assert any(args[1:3] == ["kill", "a" * 64] for args in calls)
    assert any(args[1:3] == ["rm", "--force"] for args in calls)
    assert any(args[1:3] == ["container", "inspect"] for args in calls)
    assert result.report["cleanup_verified"] is True


@pytest.mark.parametrize(
    "returncode,stdout,stderr",
    [
        (0, "a" * 64, ""),
        (1, "", "Cannot connect to the Docker daemon"),
        (1, "unexpected", "Error: No such object: container-id"),
        (2, "", "Error: No such object: container-id"),
    ],
)
def test_container_teardown_verification_fails_closed(
    monkeypatch, returncode, stdout, stderr
):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "omnis.validation_worker.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=stderr
        ),
    )
    with pytest.raises(ValidationWorkerError, match="independently verify"):
        DockerValidationRunner()._verify_container_absent("container-id")


def test_container_teardown_verification_accepts_only_exact_absence(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "omnis.validation_worker.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="Error: No such object: container-id"
        ),
    )
    DockerValidationRunner()._verify_container_absent("container-id")



def test_successful_create_with_malformed_id_still_cleans_up_by_generated_name(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    import hashlib

    source = tmp_path / "source"
    source.mkdir()
    (source / "app.py").write_text("print('safe')\\n", encoding="utf-8")
    patch = "diff --git a/app.py b/app.py\\n+print('validated')\\n"
    calls = []
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 1000)

    def fake_run(args, **kwargs):
        calls.append(args)
        if args[1:3] == ["image", "inspect"]:
            return SimpleNamespace(
                returncode=0, stdout="sha256:" + "b" * 64, stderr=""
            )
        if args[1] == "create":
            return SimpleNamespace(returncode=0, stdout="malformed-container-id", stderr="")
        if args[1:3] == ["rm", "--force"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if args[1:3] == ["container", "inspect"]:
            target = args[-1]
            return SimpleNamespace(
                returncode=1, stdout="", stderr="Error: No such object: " + target
            )
        raise AssertionError("unexpected Docker command: " + " ".join(args))

    monkeypatch.setattr("omnis.validation_worker.subprocess.run", fake_run)

    with pytest.raises(ValidationWorkerError, match="invalid container identifier"):
        DockerValidationRunner().run(
            source,
            patch,
            policy(),
            expected_patch_sha256=hashlib.sha256(patch.encode()).hexdigest(),
            expected_source_tree_sha256=DockerValidationRunner._snapshot_digest(source),
        )

    create_args = next(args for args in calls if args[1] == "create")
    generated_name = create_args[create_args.index("--name") + 1]
    assert any(args[1:3] == ["rm", "--force"] and args[-1] == generated_name for args in calls)
    assert any(args[1:3] == ["container", "inspect"] and args[-1] == generated_name for args in calls)


def test_docker_preflight_requires_non_root_worker_user(monkeypatch):
    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 0)
    with pytest.raises(ValidationWorkerError, match="non-root"):
        DockerValidationRunner().preflight()


def test_docker_preflight_accepts_server_version_before_claim(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 10001)
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="28.0.1\\n", stderr="")

    monkeypatch.setattr("omnis.validation_worker.subprocess.run", fake_run)
    assert DockerValidationRunner().preflight() == "28.0.1"
    assert calls == [["docker", "info", "--format", "{{.ServerVersion}}"]]


def test_docker_preflight_fails_closed_when_daemon_is_unavailable(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("omnis.validation_worker.os.getuid", lambda: 10001)
    monkeypatch.setattr(
        "omnis.validation_worker.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"
        ),
    )
    with pytest.raises(ValidationWorkerError, match="Docker daemon is unavailable"):
        DockerValidationRunner().preflight()
