#!/usr/bin/env python3
"""Validate the optional OMNIS isolated-worker Compose overlay."""
from __future__ import annotations

from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "merged" / "platform"


def load_yaml(path: Path) -> dict:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise SystemExit(f"{path} must contain a YAML mapping")
    return value


base = load_yaml(PLATFORM / "docker-compose.production.yml")
overlay = load_yaml(PLATFORM / "docker-compose.validation.yml")
worker_compose = load_yaml(PLATFORM / "docker-compose.worker.yml")
base_services = base.get("services", {})
services = overlay.get("services", {})
worker_services = worker_compose.get("services", {})

assert base_services["omnis"]["image"] == "omnis-platform:local"
assert base_services["omnis"]["env_file"] == [".env.production"]
assert "edge-private" not in base_services["omnis"].get("networks", {})
assert base_services["caddy"]["networks"] == {"app-private": {}}

expected = {
    "circleci-credential-exchange": (
        "omnis.circleci_credential_exchange_app:app",
        ".env.validation/circleci-credential-exchange.env",
    ),
    "circleci-worker-claim": (
        "omnis.circleci_worker_claim_app:app",
        ".env.validation/circleci-worker-claim.env",
    ),
    "validation-worker-claim": (
        "omnis.validation_worker_claim_app:app",
        ".env.validation/validation-worker-claim.env",
    ),
    "validation-worker-result": (
        "omnis.validation_worker_result_app:app",
        ".env.validation/validation-worker-result.env",
    ),
    "validation-artifact": (
        "omnis.validation_artifact_app:app",
        ".env.validation/validation-artifact.env",
    ),
    "validation-scheduler-artifact-upload": (
        "omnis.validation_scheduler_artifact_upload_app:app",
        ".env.validation/scheduler-artifact-upload.env",
    ),
}

for name, (target, env_file) in expected.items():
    service = services[name]
    assert service["image"] == "omnis-platform:local", name
    assert service["profiles"] == ["validation-services"], name
    assert service["env_file"] == [{"path": env_file, "required": False}], name
    assert service["networks"] == ["edge-private"], name
    assert service.get("ports") is None, f"{name} must not publish a host port"
    assert service.get("read_only") is True, name
    assert "ALL" in service.get("cap_drop", []), name
    assert "no-new-privileges:true" in service.get("security_opt", []), name
    command = service["command"]
    assert target in command, name
    assert "--forwarded-allow-ips" in command, name
    assert command[command.index("--forwarded-allow-ips") + 1] == (
        "${OMNIS_CADDY_EDGE_IP:-172.31.240.2}"
    ), name

edge = overlay["networks"]["edge-private"]
assert edge["ipam"]["config"][0]["subnet"] == (
    "${OMNIS_EDGE_SUBNET:-172.31.240.0/24}"
)
caddy = services["caddy"]
assert caddy["profiles"] == ["validation-services"]
assert caddy["networks"]["edge-private"]["ipv4_address"] == (
    "${OMNIS_CADDY_EDGE_IP:-172.31.240.2}"
)
assert "app-private" in caddy["networks"]
assert "./Caddyfile.validation:/etc/caddy/Caddyfile:ro" in caddy["volumes"]
assert "validation-scheduler-artifact-upload" in caddy["depends_on"]
assert caddy["healthcheck"]["test"][-1] == "http://127.0.0.1:2019/config/"

scheduler = services["validation-scheduler"]
assert scheduler["profiles"] == ["validation-scheduler"]
assert scheduler["env_file"] == [
    {"path": ".env.validation/scheduler.env", "required": False}
]
assert scheduler["command"] == [
    "python", "-m", "omnis.validation_scheduler_cli", "check"
]
assert scheduler["environment"]["OMNIS_VALIDATION_ARTIFACT_ROOT"] == (
    "/var/lib/omnis-validation-artifacts"
)
assert "omnis-validation-artifacts:/var/lib/omnis-validation-artifacts" in (
    scheduler["volumes"]
)
assert scheduler["depends_on"]["validation-scheduler-artifact-upload"] == {
    "condition": "service_healthy"
}
assert scheduler["depends_on"]["caddy"] == {"condition": "service_healthy"}
assert scheduler["extra_hosts"] == [
    "${OMNIS_DOMAIN}:${OMNIS_CADDY_EDGE_IP:-172.31.240.2}"
]

init = services["validation-artifact-init"]
assert init["network_mode"] == "none"
assert init["user"] == "0:0"
assert "CHOWN" in init["cap_add"]
assert services["validation-artifact"]["depends_on"] == {
    "validation-artifact-init": {"condition": "service_completed_successfully"}
}

caddyfile = (PLATFORM / "Caddyfile.validation").read_text(encoding="utf-8")
for path, upstream in (
    ("/v1/internal/validation/circleci/credential", "circleci-credential-exchange:8080"),
    ("/v1/internal/validation/circleci/dispatch/claim", "circleci-worker-claim:8080"),
    ("/v1/internal/validation/dispatch/claim", "validation-worker-claim:8080"),
    ("/v1/internal/validation/results", "validation-worker-result:8080"),
    ("/v1/scheduler/attempts/*/artifacts/*", "validation-scheduler-artifact-upload:8080"),
    ("/v1/attempts/*/artifacts/*", "validation-artifact:8080"),
):
    assert path in caddyfile and upstream in caddyfile, path
assert caddyfile.count("header_up -Cookie") == 6

ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
assert "!.env.validation/" in ignore
assert ".env.validation/*.env" in ignore
assert "!.env.validation/README.md" in ignore
assert "worker.env" in ignore

consumer = worker_services["omnis-validation-consumer"]
assert consumer["build"]["dockerfile"] == "merged/platform/Dockerfile.validation-consumer"
assert consumer["env_file"] == [".env.validation/consumer.env"]
assert consumer["user"] == "10001:10001"
assert consumer["read_only"] is True
assert consumer["environment"]["DOCKER_CONFIG"] == "/tmp/docker-config"
assert "ALL" in consumer["cap_drop"]
assert "no-new-privileges:true" in consumer["security_opt"]
docker_socket_mount = consumer["volumes"][0]
assert docker_socket_mount["source"] == "/var/run/docker.sock"
assert docker_socket_mount["target"] == "/var/run/docker.sock"
workspace_path = (
    "${OMNIS_VALIDATION_CONSUMER_WORKSPACE_PATH:-/var/lib/omnis-validation-workspaces}"
)
workspace_mount = next(
    item for item in consumer["volumes"]
    if "OMNIS_VALIDATION_CONSUMER_WORKSPACE_PATH" in item.get("source", "")
)
assert workspace_mount["source"] == workspace_path
assert workspace_mount["target"] == workspace_path
assert workspace_mount["bind"]["create_host_path"] is False
assert consumer["command"][:2] == ["--once", "--wait-seconds"]
assert consumer["mem_limit"] == "1g"
assert consumer["cpus"] == 0.5
assert consumer["pids_limit"] == 128
assert consumer.get("ports") is None
assert consumer["networks"] == ["worker-egress"]

dockerfile = (PLATFORM / "Dockerfile.validation-consumer").read_text(encoding="utf-8")
assert "FROM docker:29.10.2-cli@sha256:7033d6e9290fd5ef08d3844decb87257ec87670a62865d5be57f8fa10bbb3a08 AS docker-cli" in dockerfile
assert "COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker" in dockerfile
assert 'ENTRYPOINT ["python", "-m", "omnis.validation_worker_consumer_runtime"]' in dockerfile

bootstrap = (ROOT / "scripts" / "bootstrap_omnis_worker_host.sh").read_text(encoding="utf-8")
assert "docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin" in bootstrap
assert "mount -t tmpfs" in bootstrap
assert "docker info" in bootstrap
subprocess.run(
    ["bash", "-n", str(ROOT / "scripts" / "bootstrap_omnis_worker_host.sh")],
    check=True,
)

print("OMNIS API/worker Compose overlays, worker host bootstrap, and Caddy routes are structurally valid.")
