#!/usr/bin/env bash
# Total Recall on Google Cloud, from your desk, in steps: one small VM (e2-micro is in the free tier in us-west1, us-central1 and
# us-east1), a network that admits only SSH from Google's IAP range, a daily disk snapshot, then the board behind Tailscale.
#   PROJECT=my-project deploy/gcp/deploy.sh create     the network, the firewall rule, the VM, the snapshot schedule
#   PROJECT=my-project deploy/gcp/deploy.sh push [backup folder]   the image, these files and a backup (default: take one now)
#   (then, once:  gcloud compute ssh total-recall --tunnel-through-iap -- sudo tailscale up --ssh --hostname=total-recall)
#   PROJECT=my-project BOARD_OWNERS=you@example.com deploy/gcp/deploy.sh start   .env, the restore, and tailscale serve
#   PROJECT=my-project [BACKUP_PROJECT=other-project] deploy/gcp/deploy.sh bucket   nightly backups copied to a bucket, create-only
#   PROJECT=my-project deploy/gcp/deploy.sh status | destroy
# Settings: ZONE (us-central1-a), NAME (total-recall), MACHINE (e2-micro). See docs/HOSTING.md.
set -euo pipefail
: "${PROJECT:?set PROJECT to your Google Cloud project id}"
ZONE="${ZONE:-us-central1-a}"; REGION="${ZONE%-*}"; NAME="${NAME:-total-recall}"; MACHINE="${MACHINE:-e2-micro}"
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"
WORK="${TR_DEPLOY_DIR:-$HOME/total-recall-deploy}"   # under $HOME and not hidden: a snap-packaged docker cannot read /tmp or dot folders
G=(gcloud --project "$PROJECT" --quiet)
on_vm() { "${G[@]}" compute ssh "$NAME" --zone "$ZONE" --tunnel-through-iap --command "$1"; }
exists() { "${G[@]}" "$@" >/dev/null 2>&1; }

case "${1:-}" in
create)
  "${G[@]}" services enable compute.googleapis.com iap.googleapis.com
  exists compute networks describe tr-net || "${G[@]}" compute networks create tr-net --subnet-mode=auto
  exists compute firewall-rules describe tr-allow-iap-ssh || "${G[@]}" compute firewall-rules create tr-allow-iap-ssh \
    --network tr-net --direction INGRESS --allow tcp:22 --source-ranges 35.235.240.0/20
  exists compute instances describe "$NAME" --zone "$ZONE" || "${G[@]}" compute instances create "$NAME" --zone "$ZONE" \
    --machine-type "$MACHINE" --network tr-net --image-family debian-12 --image-project debian-cloud \
    --boot-disk-size 30GB --boot-disk-type pd-standard --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
    --no-service-account --no-scopes --labels app=total-recall
  exists compute resource-policies describe tr-daily --region "$REGION" || "${G[@]}" compute resource-policies create snapshot-schedule tr-daily \
    --region "$REGION" --max-retention-days 14 --daily-schedule --start-time 03:00 --on-source-disk-delete keep-auto-snapshots
  "${G[@]}" compute disks add-resource-policies "$NAME" --zone "$ZONE" --resource-policies tr-daily 2>/dev/null || true
  echo "created $NAME in $ZONE ($MACHINE). Next: deploy.sh push" ;;
push)
  mkdir -p "$WORK"
  if [ -n "${TR_IMAGE:-}" ]; then
    echo "== the image: $TR_IMAGE (pulled on the server)"
  else
    echo "== the image (slim: the backlog and the board, without the memory library's neural extra), built here"
    docker build --build-arg EXTRAS=hive -f "$ROOT/docker/Dockerfile" -t total-recall:server "$ROOT" | tail -1
    docker save total-recall:server | gzip > "$WORK/image.tar.gz"
  fi
  SRC="${2:-}"
  if [ -z "$SRC" ]; then python3 "$ROOT/scripts/tr-backup" >/dev/null; SRC="$(ls -td "${TR_BACKUP_DIR:-$HOME/.local/state/total-recall/backups}"/hive-* | head -1)"; fi
  echo "== the backup: $SRC"
  rm -rf "$WORK/backup" && cp -r "$SRC" "$WORK/backup"
  cp "$HERE/compose.yaml" "$HERE/vm-setup.sh" "$HERE/restore.sh" "$HERE/start-on-vm.sh" "$ROOT/scripts/tr-backup" "$ROOT/scripts/restore-drill" "$WORK/"
  IMG=(); [ -z "${TR_IMAGE:-}" ] && IMG=("$WORK/image.tar.gz")
  "${G[@]}" compute scp --zone "$ZONE" --tunnel-through-iap --recurse "${IMG[@]}" "$WORK/compose.yaml" "$WORK/vm-setup.sh" "$WORK/restore.sh" "$WORK/start-on-vm.sh" "$WORK/tr-backup" "$WORK/restore-drill" "$WORK/backup" "$NAME":~/
  on_vm "sudo bash ~/vm-setup.sh && sudo mkdir -p /opt/total-recall && sudo cp -r ~/compose.yaml ~/restore.sh ~/start-on-vm.sh ~/tr-backup ~/restore-drill ~/backup /opt/total-recall/ && if [ -n '${TR_IMAGE:-}' ]; then sudo docker pull '${TR_IMAGE:-}' && echo 'TR_IMAGE=${TR_IMAGE:-}' | sudo tee -a /opt/total-recall/image.env >/dev/null; else gunzip -c ~/image.tar.gz | sudo docker load && rm ~/image.tar.gz; fi"
  echo "pushed. Next, once: gcloud compute ssh $NAME --zone $ZONE --tunnel-through-iap -- sudo tailscale up --ssh --hostname=$NAME"
  echo "      (open the link it prints and approve the machine), then: deploy.sh start" ;;
start)
  : "${BOARD_OWNERS:?set BOARD_OWNERS to your Tailscale login, the admin of the board}"
  on_vm "sudo /opt/total-recall/start-on-vm.sh $BOARD_OWNERS" ;;
bucket)
  # A copy of each night's backup outside the VM, best in another project (BACKUP_PROJECT) so deleting this one cannot take it.
  # The VM gets a service account that may only create objects in that one bucket: it cannot read, overwrite or delete a backup.
  # Objects are deleted after BACKUP_DAYS (90). Attaching the account restarts the VM once (about a minute).
  BP="${BACKUP_PROJECT:-$PROJECT}"; BUCKET="${BACKUP_BUCKET:-$BP-total-recall-backups}"; SA="tr-backup@$PROJECT.iam.gserviceaccount.com"
  GB=(gcloud --project "$BP" --quiet)
  "${GB[@]}" services enable storage.googleapis.com
  exists iam service-accounts describe "$SA" || "${G[@]}" iam service-accounts create tr-backup --display-name "Total Recall backups (create only)"
  "${GB[@]}" storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 || "${GB[@]}" storage buckets create "gs://$BUCKET" --location "$REGION" \
    --uniform-bucket-level-access --public-access-prevention
  mkdir -p "$WORK" && printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":%s}}]}' "${BACKUP_DAYS:-90}" > "$WORK/lifecycle.json"
  "${GB[@]}" storage buckets update "gs://$BUCKET" --lifecycle-file "$WORK/lifecycle.json"
  "${GB[@]}" storage buckets add-iam-policy-binding "gs://$BUCKET" --member "serviceAccount:$SA" --role roles/storage.objectCreator >/dev/null
  "${G[@]}" compute instances stop "$NAME" --zone "$ZONE"
  "${G[@]}" compute instances set-service-account "$NAME" --zone "$ZONE" --service-account "$SA" --scopes storage-rw
  "${G[@]}" compute instances start "$NAME" --zone "$ZONE"
  on_vm "echo 'TR_BACKUP_COPY_TO=gs://$BUCKET/$NAME' | sudo tee /opt/total-recall/backup.env >/dev/null && cd /opt/total-recall && sudo docker compose --env-file .env up -d && sudo sh -c 'set -a; . ./backup.env; HIVE_CONTAINER=total-recall-hive-1 TR_BACKUP_DIR=/opt/total-recall/backups python3 tr-backup && python3 tr-backup check'"
  echo "backups now also go to gs://$BUCKET/$NAME each night (create-only; deleted after ${BACKUP_DAYS:-90} days)" ;;
status)
  on_vm "cd /opt/total-recall && sudo docker compose --env-file .env ps && tailscale serve status" ;;
destroy)
  read -r -p "Delete the VM $NAME and its disk (snapshots are kept)? [y/N] " a; [[ "$a" =~ ^[Yy] ]] || exit 1
  "${G[@]}" compute instances delete "$NAME" --zone "$ZONE" ;;
*) sed -n '2,10p' "$0"; exit 2 ;;
esac
