#!/usr/bin/env bash
# Non-production acceptance probe for the disposable CircleCI machine + Docker sandbox.
# This is an infrastructure smoke test, not a complete OMNIS dispatch/collector E2E test.
set -Eeuo pipefail

ARTIFACT_DIR="${OMNIS_ACCEPTANCE_ARTIFACT_DIR:-/tmp/omnis-worker-acceptance}"
mkdir -p "$ARTIFACT_DIR"
EVIDENCE="$ARTIFACT_DIR/worker-vm-isolation-evidence.json"
INSPECT="$ARTIFACT_DIR/container-inspect.json"
PROBE_OUTPUT="$ARTIFACT_DIR/container-probe.json"
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
CONTAINER_NAME="omnis-acceptance-${CIRCLE_BUILD_NUM:-local}-$$"
TEARDOWN="not_started"
IMAGE_REF=""
CONTAINER_ID=""
EXIT_CODE=1

fail() {
  echo "OMNIS worker VM acceptance failed: $*" >&2
  exit 1
}

command -v python3 >/dev/null 2>&1 || fail "python3 is required for evidence validation"

cleanup() {
  EXIT_CODE=$?
  set +e
  if [[ -n "$CONTAINER_ID" ]]; then
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    if docker ps -a --no-trunc --filter "id=$CONTAINER_ID" \
      --format '{{.ID}}' > "$ARTIFACT_DIR/container-removal-verification.txt" \
      2> "$ARTIFACT_DIR/container-removal-verification.stderr"; then
      if [[ -s "$ARTIFACT_DIR/container-removal-verification.txt" ]]; then
        TEARDOWN="failed"
        EXIT_CODE=1
      else
        TEARDOWN="verified_removed"
      fi
    else
      TEARDOWN="verification_unavailable"
      EXIT_CODE=1
    fi
  else
    TEARDOWN="container_not_created"
  fi

  python3 - "$EVIDENCE" "$STARTED_AT" "$CONTAINER_NAME" "$CONTAINER_ID" "$IMAGE_REF" "$TEARDOWN" "$EXIT_CODE" <<'PY'
import json
import os
import platform
import sys
from datetime import datetime, timezone

path, started, name, container_id, image, teardown, code = sys.argv[1:]
record = {
    "schema": "omnis.worker-vm-isolation-evidence.v1",
    "started_at": started,
    "completed_at": datetime.now(timezone.utc).isoformat(),
    "circleci": {
        "build_url": os.environ.get("CIRCLE_BUILD_URL"),
        "workflow_id": os.environ.get("CIRCLE_WORKFLOW_ID"),
        "job": os.environ.get("CIRCLE_JOB"),
        "build_num": os.environ.get("CIRCLE_BUILD_NUM"),
        "git_sha": os.environ.get("CIRCLE_SHA1"),
        "project": "/".join(filter(None, (
            os.environ.get("CIRCLE_PROJECT_USERNAME"),
            os.environ.get("CIRCLE_PROJECT_REPONAME"),
        )))
    },
    "outer_vm": {
        "hostname": platform.node(),
        "boot_id": open("/proc/sys/kernel/random/boot_id", encoding="utf-8").read().strip(),
        "kernel": platform.release()
    },
    "container": {
        "name": name,
        "id": container_id,
        "image_digest_ref": image,
        "teardown": teardown
    },
    "exit_code": int(code),
    "scope": "Docker isolation smoke test only; not full queue/worker/collector acceptance"
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(record, handle, indent=2, sort_keys=True)
    handle.write("\n")
PY
  echo "Acceptance evidence written to $EVIDENCE"
  exit "$EXIT_CODE"
}
trap cleanup EXIT

command -v docker >/dev/null 2>&1 || fail "Docker CLI is unavailable on the CircleCI machine image"
docker info >/dev/null 2>&1 || fail "Docker daemon is unavailable"

command -v python3 >/dev/null 2>&1 || fail "python3 is required for evidence validation"

# Resolve a mutable upstream tag once, then execute only the immutable digest reference.
docker pull python:3.12-slim
IMAGE_REF="$(docker image inspect python:3.12-slim --format '{{index .RepoDigests 0}}')"
[[ "$IMAGE_REF" =~ ^python@sha256:[0-9a-f]{64}$ ]] || fail "could not resolve python image to a sha256 digest"

PROBE=$(cat <<'PY'
import json
import socket

with open("/proc/self/status", encoding="utf-8") as status_file:
    status = {}
    for line in status_file:
        if ":" in line:
            key, value = line.split(":", 1)
            status[key] = value.strip()

if status.get("CapEff", "").lower() not in {"0000000000000000", "0"}:
    raise SystemExit("effective Linux capabilities are not empty")
if status.get("NoNewPrivs") != "1":
    raise SystemExit("no_new_privileges is not active")

try:
    with open("/omnis-readonly-probe", "w", encoding="utf-8") as handle:
        handle.write("must-not-write")
except OSError:
    pass
else:
    raise SystemExit("container root filesystem is writable")

try:
    socket.create_connection(("1.1.1.1", 443), timeout=2).close()
except OSError:
    pass
else:
    raise SystemExit("container unexpectedly reached an external network address")

print(json.dumps({
    "capabilities_dropped": True,
    "no_new_privileges": True,
    "root_filesystem_read_only": True,
    "external_network_unreachable": True
}, sort_keys=True))
PY
)

CONTAINER_ID="$(docker create \
  --name "$CONTAINER_NAME" \
  --label "org.opencontainers.image.title=omnis-worker-acceptance" \
  --network none \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --pids-limit 128 \
  --memory 1g \
  --memory-swap 1g \
  --cpus 1.0 \
  --tmpfs /tmp:rw,noexec,nosuid,size=16m \
  --entrypoint python \
  "$IMAGE_REF" -c "$PROBE")"
[[ -n "$CONTAINER_ID" ]] || fail "Docker did not return a container ID"

docker inspect "$CONTAINER_ID" > "$INSPECT"
python3 - "$INSPECT" "$IMAGE_REF" <<'PY'
import json
import sys

document = json.load(open(sys.argv[1], encoding="utf-8"))[0]
expected_image = sys.argv[2]
host = document["HostConfig"]
config = document["Config"]
checks = {
    "image_is_digest_pinned": config.get("Image") == expected_image,
    "network_none": host.get("NetworkMode") == "none",
    "readonly_rootfs": host.get("ReadonlyRootfs") is True,
    "all_capabilities_dropped": "ALL" in (host.get("CapDrop") or []),
    "no_new_privileges": "no-new-privileges:true" in (host.get("SecurityOpt") or []),
    "pids_limit_128": host.get("PidsLimit") == 128,
    "memory_limit_1g": host.get("Memory") == 1073741824,
    "memory_swap_limit_1g": host.get("MemorySwap") == 1073741824,
    "cpu_limit_1_core": host.get("NanoCpus") == 1000000000,
    "tmpfs_is_bounded": "/tmp" in (host.get("Tmpfs") or {})
}
failed = [key for key, value in checks.items() if not value]
print(json.dumps({"docker_host_config_checks": checks}, sort_keys=True))
if failed:
    raise SystemExit("Docker host configuration did not satisfy: " + ", ".join(failed))
PY

# Preserve the actual in-container probe response as an artifact. A successful
# CircleCI job now requires all four runtime assertions to be present and true.
set +e
docker start --attach "$CONTAINER_ID" > "$PROBE_OUTPUT"
PROBE_EXIT_CODE=$?
set -e
cat "$PROBE_OUTPUT"
if (( PROBE_EXIT_CODE != 0 )); then
  fail "isolated container probe exited with status $PROBE_EXIT_CODE"
fi
python3 - "$PROBE_OUTPUT" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    evidence = json.load(handle)
required = {
    "capabilities_dropped",
    "no_new_privileges",
    "root_filesystem_read_only",
    "external_network_unreachable",
}
if not isinstance(evidence, dict) or set(evidence) != required:
    raise SystemExit("container probe returned an unexpected evidence schema")
if any(evidence[key] is not True for key in required):
    raise SystemExit("container probe did not verify every isolation invariant")
print("Verified all runtime isolation assertions.")
PY
