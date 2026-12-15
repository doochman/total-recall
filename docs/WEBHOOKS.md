# Webhooks out

`total-recall webhooks` sends every change on the board to your own tools as a signed HTTP POST: a CI job that starts when a
card is claimed, a bot that posts decisions to a channel, a dashboard of your own. It reads the board's ledger (every state
change, in order) from a cursor, so nothing is missed and nothing is sent twice in normal running.

## Set it up

```bash
export TR_WEBHOOKS=https://ci.example.com/hooks/total-recall        # more with commas
export TR_WEBHOOK_SECRET=$(openssl rand -hex 32)                    # share it with the receiver
export TR_WEBHOOK_PROJECTS=web                                      # optional: only these boards
export TR_WEBHOOK_KINDS=decided,claimed,status                     # optional: only these kinds (a prefix like trello works)
total-recall webhooks --test                                        # one test event to every URL
total-recall webhooks                                               # the loop: a look every 15 seconds
```

It reads the Hive with `HIVE` and `HIVE_TOKEN` (the operator token). On a squad server, fill the `WEBHOOK*` lines in
`/opt/total-recall/.env` and run `docker compose --profile webhooks up -d`. A new URL starts from the newest event: it does not
receive the past.

## What a receiver gets

```http
POST /hooks/total-recall
Content-Type: application/json
X-TR-Event: decided
X-TR-Delivery: 4127
X-TR-Signature: sha256=9f2c...

{"id":4127,"kind":"decided","at":1797345327.7,"actor":"Maya (Trello)","card":"6c5d8cb2-...","title":"Decide: which export",
 "project":"web","data":{"choice":"a","label":"CSV","followed_recommendation":true}}
```

Kinds include `created`, `claimed`, `status`, `released`, `decided`, `comment` and events from bridges such as `trello.refused`;
`GET /api/events` shows what your board writes.

**Check the signature** before you trust a post. It is the HMAC-SHA256 of the raw body with the shared secret, as GitHub signs:

```python
import hashlib, hmac
def genuine(secret: str, body: bytes, header: str) -> bool:
    return hmac.compare_digest("sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), header or "")
```

(`total_recall.webhooks.verify` does the same.) The loop refuses to start without a secret, unless `TR_WEBHOOK_UNSIGNED=1`.

## When a receiver is down

Each URL has its own cursor. A URL that does not answer 2xx is tried again after 30 seconds, then a growing pause up to 10
minutes, and gets the events it missed in order when it answers. The other URLs carry on. Delivery is at least once: if your
receiver may see an event twice (after a restart mid-delivery), drop a repeated `X-TR-Delivery`.
