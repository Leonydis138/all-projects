#!/usr/bin/env bash
set -Eeuo pipefail

WORKSPACE_PATH="${OMNIS_VALIDATION_CONSUMER_WORKSPACE_PATH:-/var/lib/omnis-validation-workspaces}"
WORKSPACE_SIZE="${OMNIS_VALIDATION_CONSUMER_WORKSPACE_SIZE:-1G}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run this bootstrap as root." >&2
  exit 1
fi
if [[ ! -r /etc/os-release ]]; then
  echo "Cannot identify the worker host operating system." >&2
  exit 1
fi
. /etc/os-release
if [[ "${ID}" != "ubuntu" || "${VERSION_ID}" != "24.04" ]]; then
  echo "Only Ubuntu 24.04 is currently supported by this bootstrap." >&2
  exit 1
fi
if [[ "${WORKSPACE_PATH}" != /* || "${WORKSPACE_PATH}" == "/" ]]; then
  echo "Workspace path must be an absolute non-root path." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl

for package in docker.io docker-compose docker-compose-v2 docker-doc docker-buildx podman-docker containerd runc docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin; do
  if dpkg-query -W -f='${db:Status-Abbrev}' "${package}" 2>/dev/null | grep -q '^ii'; then
    echo "Conflicting Docker package detected: ${package}. Use a clean Ubuntu 24.04 worker image." >&2
    exit 1
  fi
done

install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
architecture="$(dpkg --print-architecture)"
codename="${UBUNTU_CODENAME:-${VERSION_CODENAME}}"
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${codename}
Components: stable
Architectures: ${architecture}
Signed-By: /etc/apt/keyrings/docker.asc
EOF

apt-get update
apt-get install -y --no-install-recommends \
  docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

if [[ -L "${WORKSPACE_PATH}" ]]; then
  echo "Workspace path must not be a symbolic link." >&2
  exit 1
fi
if mountpoint -q "${WORKSPACE_PATH}"; then
  fstype="$(findmnt -n -o FSTYPE --target "${WORKSPACE_PATH}")"
  if [[ "${fstype}" != "tmpfs" ]]; then
    echo "Workspace path is mounted but is not tmpfs; refusing to continue." >&2
    exit 1
  fi
else
  install -d -m 0700 -o 10001 -g 10001 "${WORKSPACE_PATH}"
  if find "${WORKSPACE_PATH}" -mindepth 1 -maxdepth 1 -print -quit | grep -q .; then
    echo "Workspace path is not empty; refusing to overlay existing files." >&2
    exit 1
  fi
  mount -t tmpfs -o "size=${WORKSPACE_SIZE},mode=0700,uid=10001,gid=10001,nosuid,nodev,noexec" \
    tmpfs "${WORKSPACE_PATH}"
fi
if find "${WORKSPACE_PATH}" -mindepth 1 -maxdepth 1 -print -quit | grep -q .; then
  echo "Worker workspace is not empty; refusing to reuse stale attempt data." >&2
  exit 1
fi
chown 10001:10001 "${WORKSPACE_PATH}"
chmod 0700 "${WORKSPACE_PATH}"

socket_gid="$(stat -c '%g' /var/run/docker.sock)"
docker_version="$(docker info --format '{{.ServerVersion}}')"
compose_version="$(docker compose version --short)"
architecture="$(dpkg --print-architecture)"
printf 'Worker architecture: %s\nDocker server: %s\nDocker Compose: %s\n' "${architecture}" "${docker_version}" "${compose_version}"
printf 'OMNIS_DOCKER_SOCKET_GID=%s\n' "${socket_gid}"
printf 'OMNIS_VALIDATION_CONSUMER_WORKSPACE_PATH=%s\n' "${WORKSPACE_PATH}"
echo "Host bootstrap complete. This VM is a privileged, disposable validation worker; do not host other workloads here."
