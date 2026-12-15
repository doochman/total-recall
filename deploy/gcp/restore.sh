#!/usr/bin/env bash
# Put a tr-backup folder (total_recall.db, attachments.tar, manifest.json) into the stack's data volume, then start the stack.
#   sudo ./restore.sh /opt/total-recall/backup
set -euo pipefail
SRC="${1:?usage: restore.sh <backup folder>}"
cd "$(dirname "$0")"
[ -f "$SRC/total_recall.db" ] || { echo "no total_recall.db in $SRC"; exit 1; }
python3 -c 'import sqlite3,sys; sys.exit(0 if sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0] == "ok" else 1)' "$SRC/total_recall.db" \
  || { echo "the backup does not pass the integrity check"; exit 1; }
docker compose --env-file .env down
V="${COMPOSE_PROJECT_NAME:-total-recall}_data"; docker volume create "$V" >/dev/null
docker run --rm -v "$V":/data -v "$(realpath "$SRC")":/backup:ro --entrypoint sh "${TR_IMAGE:-total-recall:server}" -c '
  set -e
  if [ -f /data/total_recall.db ]; then mv /data/total_recall.db /data/total_recall.db.before-restore-$(date +%s); fi
  rm -f /data/total_recall.db-wal /data/total_recall.db-shm
  cp /backup/total_recall.db /data/total_recall.db
  if [ -f /backup/attachments.tar ]; then mkdir -p /data/attachments && tar -xf /backup/attachments.tar -C /data; fi'
docker run --rm -v "$V":/data --user root --entrypoint chown "${TR_IMAGE:-total-recall:server}" -R hive:hive /data
docker compose --env-file .env up -d
echo "restored $(python3 -c 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("select count(*) from tasks").fetchone()[0])' "$SRC/total_recall.db") cards; the stack is starting"
