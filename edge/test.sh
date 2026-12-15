#!/bin/bash
# Prove the front door: routing by hostname, a 404 for everything else, and apps that cannot reach this computer or the internet.
#   edge/test.sh        starts the rehearsal, checks, tears it down; exit 0 only if every check passed
cd "$(dirname "$0")" || exit 2
PORT="${EDGE_PORT:-18088}"; export EDGE_PORT="$PORT"
fails=0
ok()  { echo "PASS  $1"; }
bad() { echo "FAIL  $1"; fails=$((fails+1)); }
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
body() { curl -s -m 5 -H "Host: $1" "http://127.0.0.1:$PORT$2"; }
code() { curl -s -m 5 -o /dev/null -w '%{http_code}' -H "Host: $1" "http://127.0.0.1:$PORT$2"; }

docker compose up -d --quiet-pull >/dev/null 2>&1 || { echo "FAIL  could not start the rehearsal"; exit 1; }
for _ in $(seq 1 30); do [ "$(code a.test /)" = 200 ] && break; sleep 1; done
for s in front app-a app-b; do [ "$(docker inspect -f '{{.State.Status}}' "$(docker compose ps -q $s)" 2>/dev/null)" = running ] && ok "$s is running" || bad "$s is running (the checks below mean nothing without it)"; done

check "a.test is served by app A"            sh -c "body() { curl -s -m 5 -H 'Host: a.test' http://127.0.0.1:$PORT/; }; body | grep -q 'app A'"
check "b.test is served by app B"            sh -c "curl -s -m 5 -H 'Host: b.test' http://127.0.0.1:$PORT/ | grep -q 'app B'"
[ "$(code board.test /)" = 404 ]  && ok "the board's name is a 404"          || bad "the board's name is a 404"
[ "$(code loop.test /)" = 404 ]   && ok "the loop page's name is a 404"      || bad "the loop page's name is a 404"
[ "$(code 127.0.0.1 /)" = 404 ]   && ok "a bare address is a 404"            || bad "a bare address is a 404"
[ "$(code a.test /../../etc/passwd)" != 200 ] && ok "path tricks do not leave the site" || bad "path tricks do not leave the site"
check "the server header is not revealed"    sh -c "! curl -sI -m 5 -H 'Host: a.test' http://127.0.0.1:$PORT/ | grep -qi '^server:'"

# service when an app is down: a page and a Retry-After for that app, the other app unaffected
docker compose stop app-b >/dev/null 2>&1
sleep 2
[ "$(code b.test /)" = 503 ] && ok "a stopped app shows a 503 page, not a browser error" || bad "a stopped app shows a 503 page"
curl -s -m 5 -H 'Host: b.test' "http://127.0.0.1:$PORT/" | grep -q "right back" && ok "the 503 page says we will be right back" || bad "the 503 page says we will be right back"
curl -sI -m 5 -H 'Host: b.test' "http://127.0.0.1:$PORT/" | grep -qi '^retry-after:' && ok "the 503 carries Retry-After" || bad "the 503 carries Retry-After"
[ "$(code a.test /)" = 200 ] && ok "the other app is unaffected" || bad "the other app is unaffected"
docker compose start app-b >/dev/null 2>&1
for _ in $(seq 1 45); do [ "$(code b.test /)" = 200 ] && break; sleep 1; done
[ "$(code b.test /)" = 200 ] && ok "the app comes back by itself" || bad "the app comes back by itself"

# the published ports: only the front, only on this computer's loopback
pub="$(docker compose ps --format '{{.Name}} {{.Publishers}}' 2>/dev/null)"
echo "$pub" | grep -q '0.0.0.0' && bad "nothing is published on every interface" || ok "nothing is published on every interface"

# what an app can reach
GW="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
APPC="$(docker compose ps -q app-a)"
docker exec "$APPC" wget -q -T2 -O- "http://$GW:8000/health" >/dev/null 2>&1 && bad "an app cannot reach the Hive on this computer" || ok "an app cannot reach the Hive on this computer ($GW:8000)"
docker exec "$APPC" wget -q -T2 -O- "http://$GW:6379/" >/dev/null 2>&1; docker exec "$APPC" sh -c "wget -q -T2 -O- http://1.1.1.1/ " >/dev/null 2>&1 && bad "an app cannot reach the internet" || ok "an app cannot reach the internet"
docker exec "$APPC" sh -c "[ -d /home/$USER ] || [ -e /root/.ssh ]" && bad "an app sees no home folder" || ok "an app sees no home folder"
docker exec "$APPC" sh -c "touch /usr/share/nginx/html/x 2>&1" | grep -qi "read-only" && ok "an app cannot write to its own site" || bad "an app cannot write to its own site"

# the control experiment: why the internal network matters
if docker run --rm --network bridge busybox wget -q -T3 -O- "http://$GW:8000/health" >/dev/null 2>&1; then echo "INFO  control: a container on the default network CAN reach the Hive. That is why public apps are never put there."; fi

docker compose down -v >/dev/null 2>&1
echo; [ "$fails" -eq 0 ] && echo "front door: all checks passed" || echo "front door: $fails failed"
exit $((fails>0))
