#!/usr/bin/env bash
# Install the official Docker Engine packages on a clean Debian/Ubuntu VPS.
set -euo pipefail

if [[ $(id -u) != 0 || $(uname -m) != x86_64 ]]; then
    echo "Expected a new amd64 VPS and root shell." >&2
    exit 1
fi
if docker compose version >/dev/null 2>&1; then
    echo "Compose already available. No package changes."
    exit 0
fi
if command -v docker >/dev/null || command -v containerd >/dev/null || command -v podman >/dev/null; then
    echo "Existing container runtime. Follow the distribution instructions to install Compose v2." >&2
    exit 1
fi
. /etc/os-release
case "$ID" in
    debian|ubuntu) ;;
    *) echo "Use the official Docker instructions for your distribution." >&2; exit 1 ;;
esac
suite=${UBUNTU_CODENAME:-$VERSION_CODENAME}
base="https://download.docker.com/linux/$ID"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl python3
install -m 0755 -d /etc/apt/keyrings
curl -fsSL "$base/gpg" -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: $base
Suites: $suite
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
docker compose version
