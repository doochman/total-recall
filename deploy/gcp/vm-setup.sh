#!/usr/bin/env bash
# Run once on a fresh Debian 12 VM, as root: Docker, Tailscale, automatic security updates, and a firewall that lets nothing in.
# The board and the Hive are then reached only over your tailnet (tailscale serve). See docs/HOSTING.md.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q ca-certificates curl unattended-upgrades python3 ufw
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
# Inbound: only SSH, and the cloud firewall admits SSH only from Google's IAP range. The tailnet does not need an open port.
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw --force enable
mkdir -p /opt/total-recall && chmod 700 /opt/total-recall
echo "setup done: next, 'sudo tailscale up --ssh --hostname=total-recall' and open the link it prints"
