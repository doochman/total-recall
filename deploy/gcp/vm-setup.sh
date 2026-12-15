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
ufw allow from 35.235.240.0/20 to any port 22 proto tcp   # Google's IAP range only, as the cloud firewall says
ufw --force enable
mkdir -p /opt/total-recall/backups && chmod 700 /opt/total-recall /opt/total-recall/backups
# A backup every night (newest five plus weekly copies) and a restore drill each month that proves the newest one restores.
cat > /etc/cron.d/total-recall <<'CRON'
SHELL=/bin/sh
40 3 * * * root set -a; [ -f /opt/total-recall/backup.env ] && . /opt/total-recall/backup.env; HIVE_CONTAINER=total-recall-hive-1 TR_BACKUP_DIR=/opt/total-recall/backups python3 /opt/total-recall/tr-backup >> /var/log/total-recall-backup.log 2>&1
10 4 1 * * root TR_BACKUP_DIR=/opt/total-recall/backups python3 /opt/total-recall/restore-drill >> /var/log/total-recall-drill.log 2>&1
CRON
chmod 644 /etc/cron.d/total-recall
echo "setup done: next, 'sudo tailscale up --ssh --hostname=total-recall' and open the link it prints"
