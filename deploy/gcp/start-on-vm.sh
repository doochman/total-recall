#!/usr/bin/env bash
# On the VM, as root: write .env once (a fresh HIVE_SECRET, your Tailscale login as the board's admin), restore the backup,
# and serve the board (443) and the Hive's API (8443) on the tailnet only.   sudo ./start-on-vm.sh you@example.com
set -euo pipefail
OWNER="${1:?usage: start-on-vm.sh <your Tailscale login>}"
cd /opt/total-recall
# A published image (deploy.sh push with TR_IMAGE=ghcr.io/...) instead of one built on your desk.
if [ -f image.env ]; then set -a; . ./image.env; set +a; fi
DNS="$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
if [ ! -f .env ]; then
  umask 077
  printf 'HIVE_SECRET=%s\nBOARD_OWNERS=%s\nBOARD_PUBLIC_URL=https://%s\nHIVE_PUBLIC_URL=https://%s:8443\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" "$OWNER" "$DNS" "$DNS" > .env
fi
./restore.sh /opt/total-recall/backup
tailscale serve --bg --https=443 http://127.0.0.1:7331
tailscale serve --bg --https=8443 http://127.0.0.1:8000
echo "the board: https://$DNS   the Hive's API: https://$DNS:8443 (token: HIVE_SECRET in /opt/total-recall/.env)"
