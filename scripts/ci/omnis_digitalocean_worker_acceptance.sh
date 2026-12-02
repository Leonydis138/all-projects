#!/usr/bin/env bash
# Opt-in DigitalOcean disposable worker-host acceptance. Never runs in normal CI.
set -Eeuo pipefail
umask 077

: "\${DIGITALOCEAN_TOKEN:?Set DIGITALOCEAN_TOKEN in the protected CircleCI context}"
for bin in curl jq ssh ssh-keygen ssh-keyscan scp python3 timeout; do
  command -v "$bin" >/dev/null 2>&1 || { echo "Missing required command: $bin" >&2; exit 2; }
done

ARTIFACT_DIR="\${OMNIS_ACCEPTANCE_ARTIFACT_DIR:-/tmp/omnis-digitalocean-acceptance}"
mkdir -p "$ARTIFACT_DIR"
WORK_DIR="$(mktemp -d)"
CURL_CONFIG="$WORK_DIR/curl.conf"
API_RESPONSE="$WORK_DIR/api-response.json"
KEY_FILE="$WORK_DIR/omnis-worker"
KNOWN_HOSTS="$WORK_DIR/known_hosts"
DROPLET_ID=""
FIREWALL_ID=""
SSH_KEY_ID=""
DROPLET_IP=""
HOST_KEY_FINGERPRINT=""
DROPLET_DELETE="not_created"
FIREWALL_DELETE="not_created"
SSH_KEY_DELETE="not_created"
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
EXIT_CODE=1
CLEANUP_DONE=0

# Keep the bearer token out of command-line arguments and logs.
printf 'header = "Authorization: Bearer %s"\n' "$DIGITALOCEAN_TOKEN" > "$CURL_CONFIG"
chmod 600 "$CURL_CONFIG"
unset DIGITALOCEAN_TOKEN

api_request() {
  local method="$1" path="$2" data="\${3-}" code
  if [[ -n "$data" ]]; then
    code="$(curl --config "$CURL_CONFIG" --silent --show-error --max-time 30 \\
      --request "$method" --header 'Content-Type: application/json' \\
      --data "$data" --output "$API_RESPONSE" --write-out '%{http_code}' \\
      "https://api.digitalocean.com/v2$path")"
  else
    code="$(curl --config "$CURL_CONFIG" --silent --show-error --max-time 30 \\
      --request "$method" --output "$API_RESPONSE" --write-out '%{http_code}' \\
      "https://api.digitalocean.com/v2$path")"
  fi
  printf '%s' "$code"
}

api_success() { [[ "$1" =~ ^2[0-9][0-9]$ ]]; }

delete_and_verify() {
  local kind="$1" id="$2" status_name="$3" code attempt
  [[ -n "$id" ]] || return 0
  code="$(api_request DELETE "/$kind/$id")" || code="000"
  if [[ "$code" != "204" && "$code" != "200" && "$code" != "404" ]]; then
    printf -v "$status_name" '%s' "delete_request_failed_http_$code"
    return 1
  fi
  for attempt in $(seq 1 40); do
    code="$(api_request GET "/$kind/$id")" || code="000"
    if [[ "$code" == "404" ]]; then
      printf -v "$status_name" '%s' "verified_absent"
      return 0
    fi
    sleep 3
  done
  printf -v "$status_name" '%s' "absence_not_verified_http_$code"
  return 1
}

cleanup() {
  local original=$?
  (( CLEANUP_DONE == 1 )) && return "$original"
  CLEANUP_DONE=1
  set +e

  if [[ -n "$DROPLET_ID" ]]; then
    delete_and_verify "droplets" "$DROPLET_ID" DROPLET_DELETE || original=1
  fi
  # Retain the firewall if droplet deletion cannot be verified: this keeps
  # inbound access closed while an operator investigates the orphan.
  if [[ -n "$FIREWALL_ID" && ( "$DROPLET_DELETE" == "verified_absent" || "$DROPLET_DELETE" == "not_created" ) ]]; then
    delete_and_verify "firewalls" "$FIREWALL_ID" FIREWALL_DELETE || original=1
  elif [[ -n "$FIREWALL_ID" ]]; then
    FIREWALL_DELETE="retained_due_to_unverified_droplet_deletion"
    original=1
  fi
  if [[ -n "$SSH_KEY_ID" && ( "$DROPLET_DELETE" == "verified_absent" || "$DROPLET_DELETE" == "not_created" ) ]]; then
    delete_and_verify "account/keys" "$SSH_KEY_ID" SSH_KEY_DELETE || original=1
  elif [[ -n "$SSH_KEY_ID" ]]; then
    SSH_KEY_DELETE="retained_due_to_unverified_droplet_deletion"
    original=1
  fi

  python3 - "$ARTIFACT_DIR/digitalocean-lifecycle-evidence.json" "$STARTED_AT" \\
    "$DROPLET_ID" "$DROPLET_IP" "$FIREWALL_ID" "$SSH_KEY_ID" \\
    "$HOST_KEY_FINGERPRINT" "$DROPLET_DELETE" "$FIREWALL_DELETE" \\
    "$SSH_KEY_DELETE" "$original" <<'PY'
import json, os, sys
from datetime import datetime, timezone
(path, started, droplet, ip, firewall, key, host_key, droplet_state,
 firewall_state, key_state, code) = sys.argv[1:]
record = {
    "schema": "omnis.digitalocean-worker-lifecycle.v1",
    "provider": "digitalocean",
    "region": "fra1",
    "size": "s-2vcpu-4gb",
    "image": "ubuntu-24-04-x64",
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
        ))),
    },
    "droplet": {"id": droplet or None, "ipv4": ip or None,
                "host_key_fingerprint": host_key or None,
                "deletion": droplet_state},
    "firewall": {"id": firewall or None, "deletion": firewall_state},
    "temporary_ssh_key": {"id": key or None, "deletion": key_state},
    "exit_code_after_cleanup": int(code),
}
with open(path, "w", encoding="utf-8") as out:
    json.dump(record, out, indent=2, sort_keys=True)
    out.write("\n")
PY
  rm -rf "$WORK_DIR"
  exit "$original"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# The firewall admits SSH only from this CircleCI runner's observed public IPv4.
RUNNER_IP="$(curl --silent --show-error --fail --max-time 15 https://api.ipify.org)"
[[ "$RUNNER_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || {
  echo "Could not determine runner IPv4 address" >&2; exit 1;
}

ssh-keygen -q -t ed25519 -N '' -C "omnis-circleci-\${CIRCLE_BUILD_NUM:-manual}" -f "$KEY_FILE"
KEY_JSON="$(jq -n --arg name "omnis-circleci-\${CIRCLE_BUILD_NUM:-manual}-$(date +%s)" \\
  --rawfile public_key "$KEY_FILE.pub" '{name:$name, public_key:$public_key}')"
code="$(api_request POST "/account/keys" "$KEY_JSON")"
api_success "$code" || { echo "DigitalOcean SSH-key registration failed (HTTP $code)" >&2; exit 1; }
SSH_KEY_ID="$(jq -r '.ssh_key.id // empty' "$API_RESPONSE")"
[[ "$SSH_KEY_ID" =~ ^[0-9]+$ ]] || { echo "DigitalOcean returned no SSH key ID" >&2; exit 1; }

FIREWALL_JSON="$(jq -n --arg tag 'omnis-worker-acceptance' --arg source "$RUNNER_IP/32" '{
  name: ("omnis-worker-acceptance-" + (now|floor|tostring)),
  tags: [$tag],
  inbound_rules: [{protocol:"tcp",ports:"22",sources:{addresses:[$source]}}],
  outbound_rules: [
    {protocol:"tcp",ports:"1-65535",destinations:{addresses:["0.0.0.0/0","::/0"]}},
    {protocol:"udp",ports:"1-65535",destinations:{addresses:["0.0.0.0/0","::/0"]}},
    {protocol:"icmp",ports:"all",destinations:{addresses:["0.0.0.0/0","::/0"]}}
  ]
}')"
code="$(api_request POST "/firewalls" "$FIREWALL_JSON")"
api_success "$code" || { echo "DigitalOcean firewall creation failed (HTTP $code)" >&2; exit 1; }
FIREWALL_ID="$(jq -r '.firewall.id // empty' "$API_RESPONSE")"
[[ -n "$FIREWALL_ID" ]] || { echo "DigitalOcean returned no firewall ID" >&2; exit 1; }

CLOUD_INIT="$(cat <<'CLOUD'
#cloud-config
package_update: true
packages:
  - docker.io
runcmd:
  - [systemctl, enable, --now, docker]
  - [docker, version]
CLOUD
)"
DROPLET_JSON="$(jq -n --arg name "omnis-worker-\${CIRCLE_BUILD_NUM:-manual}-$(date +%s)" \\
  --arg region 'fra1' --arg size 's-2vcpu-4gb' --arg image 'ubuntu-24-04-x64' \\
  --arg user_data "$CLOUD_INIT" --argjson ssh_keys "[$SSH_KEY_ID]" \\
  --argjson tags '["omnis-worker-acceptance"]' '{
    name:$name, region:$region, size:$size, image:$image,
    ssh_keys:$ssh_keys, tags:$tags, user_data:$user_data,
    monitoring:true, ipv6:false, backups:false
  }')"
code="$(api_request POST "/droplets" "$DROPLET_JSON")"
api_success "$code" || { echo "DigitalOcean droplet creation failed (HTTP $code)" >&2; exit 1; }
DROPLET_ID="$(jq -r '.droplet.id // empty' "$API_RESPONSE")"
[[ "$DROPLET_ID" =~ ^[0-9]+$ ]] || { echo "DigitalOcean returned no droplet ID" >&2; exit 1; }

# Allow the tagged droplet to finish provisioning before attempting SSH.
for attempt in $(seq 1 60); do
  code="$(api_request GET "/droplets/$DROPLET_ID")"
  api_success "$code" || { echo "Droplet lookup failed (HTTP $code)" >&2; exit 1; }
  DROPLET_IP="$(jq -r '[.droplet.networks.v4[]? | select(.type=="public") | .ip_address][0] // empty' "$API_RESPONSE")"
  [[ -n "$DROPLET_IP" ]] && break
  sleep 5
done
[[ -n "$DROPLET_IP" ]] || { echo "Droplet did not receive a public IPv4 address" >&2; exit 1; }

# Wait for cloud-init and Docker readiness; do not weaken host-key checking
# after the first keyscan. The fingerprint is retained in lifecycle evidence.
for attempt in $(seq 1 60); do
  ssh-keyscan -T 5 -H "$DROPLET_IP" >> "$KNOWN_HOSTS" 2>/dev/null || true
  if [[ -s "$KNOWN_HOSTS" ]] && ssh -i "$KEY_FILE" -o BatchMode=yes \\
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$KNOWN_HOSTS" \\
    -o ConnectTimeout=5 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "root@$DROPLET_IP" \\
    'cloud-init status --wait >/dev/null 2>&1 && docker info >/dev/null 2>&1'; then
    break
  fi
  sleep 5
done
ssh-keygen -lf "$KNOWN_HOSTS" -E sha256 > "$ARTIFACT_DIR/host-ssh-key-fingerprints.txt"
HOST_KEY_FINGERPRINT="$(awk 'NR==1 {print $2}' "$ARTIFACT_DIR/host-ssh-key-fingerprints.txt")"
[[ -n "$HOST_KEY_FINGERPRINT" ]] || { echo "Could not record droplet host-key fingerprint" >&2; exit 1; }

ssh -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 \\
  -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "root@$DROPLET_IP" \\
  'mkdir -p /opt/omnis-worker-acceptance'
scp -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 scripts/ci/omnis_worker_vm_acceptance.sh \\
  "root@$DROPLET_IP:/opt/omnis-worker-acceptance/acceptance.sh"
ssh -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 \\
  -o ServerAliveInterval=10 -o ServerAliveCountMax=3 "root@$DROPLET_IP" \\
  'chmod 700 /opt/omnis-worker-acceptance/acceptance.sh && OMNIS_ACCEPTANCE_ARTIFACT_DIR=/opt/omnis-worker-acceptance/artifacts bash /opt/omnis-worker-acceptance/acceptance.sh'
scp -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 \\
  "root@$DROPLET_IP:/opt/omnis-worker-acceptance/artifacts/worker-vm-isolation-evidence.json" \\
  "$ARTIFACT_DIR/digitalocean-host-isolation-evidence.json"
scp -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 \\
  "root@$DROPLET_IP:/opt/omnis-worker-acceptance/artifacts/container-inspect.json" \\
  "$ARTIFACT_DIR/container-inspect.json"
scp -i "$KEY_FILE" -o BatchMode=yes -o StrictHostKeyChecking=yes \\
  -o UserKnownHostsFile="$KNOWN_HOSTS" -o ConnectTimeout=10 \\
  "root@$DROPLET_IP:/opt/omnis-worker-acceptance/artifacts/container-probe.json" \\
  "$ARTIFACT_DIR/container-probe.json"

# Host evidence binds the real provider ID and public address to the test packet.
python3 - "$ARTIFACT_DIR/digitalocean-host-evidence.json" "$DROPLET_ID" "$DROPLET_IP" "$FIREWALL_ID" "$HOST_KEY_FINGERPRINT" <<'PY'
import hashlib, json, os, platform, sys
from datetime import datetime, timezone
from pathlib import Path
path, droplet, ip, firewall, fingerprint = sys.argv[1:]
root = Path(path).parent
artifact_names = (
    "digitalocean-host-isolation-evidence.json",
    "container-inspect.json",
    "container-probe.json",
)
artifact_hashes = {}
for name in artifact_names:
    artifact = root / name
    if not artifact.is_file():
        raise SystemExit("Missing remote acceptance artifact: " + name)
    artifact_hashes[name] = hashlib.sha256(artifact.read_bytes()).hexdigest()
record = {
    "schema": "omnis.digitalocean-host-evidence.v1",
    "provider": "digitalocean", "droplet_id": droplet, "ipv4": ip,
    "firewall_id": firewall, "ssh_host_key_fingerprint": fingerprint,
    "hostname": platform.node(), "captured_at": datetime.now(timezone.utc).isoformat(),
    "circleci": {
        "build_url": os.environ.get("CIRCLE_BUILD_URL"),
        "workflow_id": os.environ.get("CIRCLE_WORKFLOW_ID"),
        "job": os.environ.get("CIRCLE_JOB"),
        "build_num": os.environ.get("CIRCLE_BUILD_NUM"),
        "git_sha": os.environ.get("CIRCLE_SHA1"),
        "project": "/".join(filter(None, (
            os.environ.get("CIRCLE_PROJECT_USERNAME"),
            os.environ.get("CIRCLE_PROJECT_REPONAME"),
        ))),
    },
    "remote_artifacts_sha256": artifact_hashes,
    "acceptance_scope": "remote Docker isolation probe on a dedicated DigitalOcean droplet; not full queue/collector E2E",
}
with open(path, "w", encoding="utf-8") as out:
    json.dump(record, out, indent=2, sort_keys=True); out.write("\n")
PY

echo "DigitalOcean VM acceptance completed; cleanup will delete and verify all temporary resources."
