"""Secrets never enter the record (total_recall.redact): cards, comments and decisions are cleaned on the one write path each."""
from __future__ import annotations

import json
import sqlite3

import pytest

from total_recall.redact import redact

GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AWS = "AKIA" + "IOSFODNN7EXAMPLE"
ANT = "sk-ant-" + "api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
OAI = "sk-proj-" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcd"
SLACK = "xoxb-" + "1234567890-0987654321-AbCdEfGhIjKl"
JWT = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----"


class TestShapes:
    @pytest.mark.parametrize("secret, kind", [
        (GH, "GitHub token"), (AWS, "AWS access key"), (ANT, "Anthropic key"), (OAI, "OpenAI key"),
        (SLACK, "Slack token"), (JWT, "JWT"), (KEY, "private key"),
    ])
    def test_a_known_key_shape_is_taken_out(self, secret, kind):
        text, found = redact(f"The agent printed {secret} in its log.")
        assert secret not in text
        assert f"[redacted: {kind}]" in text
        assert found == [kind]

    def test_a_password_inside_a_url_goes_but_the_rest_of_the_url_stays(self):
        text, found = redact("Connect with postgresql://lakekeeper:S3cr3t-Pass@db.internal:5432/catalog")
        assert "S3cr3t-Pass" not in text
        assert "postgresql://lakekeeper:[redacted: password in a URL]@db.internal:5432/catalog" in text
        assert found == ["password in a URL"]

    @pytest.mark.parametrize("line", [
        "LAKEKEEPER_DB_PASSWORD=Xk29!fPq7zLm",
        'db_password: "Xk29!fPq7zLm"',
        '{"api_key": "Zq8mWn3vT5yL2k"}',
        "export HIVE_SECRET=9f1c2b7e4d0a6c3b",
        "aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    ])
    def test_a_value_named_as_a_secret_goes_and_its_name_stays(self, line):
        text, found = redact(line)
        assert "Xk29!fPq7zLm" not in text and "Zq8mWn3vT5yL2k" not in text and "9f1c2b7e4d0a6c3b" not in text
        assert "K7MDENG" not in text
        assert "[redacted: password or token]" in text
        assert found == ["password or token"]

    @pytest.mark.parametrize("text", [
        "Set HIVE_SECRET=$HIVE_SECRET in the environment.",
        "token: <your token>",
        "password = ${DB_PASSWORD}",
        "The password reset flow sends a link; the token expires in 90 days.",
        "api_key: changeme",
        "Use a personal access token (gh auth token) for pr_sync.",
        "secret = ********",
        "Card 1a2b3c4d and commit 9e8f7a6 and sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "https://desk.example.ts.net:8443/board#card=0f1e2d3c",
        "token = get_token()",
        "TOKEN_URL=https://auth.example.com/token",
        "tokenizer: sentence-transformers/all-MiniLM-L6-v2",
        "secretName: my-db-secret",
        "PRIVATE_KEY_PATH=~/.ssh/id_rsa",
        "password_policy: min-length-12",
        "Set access_token: refreshed every 3600 seconds",
    ])
    def test_ordinary_text_and_placeholders_are_left_alone(self, text):
        assert redact(text) == (text, [])

    def test_each_kind_is_listed_once_in_the_order_found(self):
        text, found = redact(f"{GH} and {AWS} and {GH} again")
        assert found == ["GitHub token", "AWS access key"]
        assert text.count("[redacted: GitHub token]") == 2


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    path = str(tmp_path / "hive.db")
    with TestClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def events(db, kind):
    conn = sqlite3.connect(db)
    try:
        return [json.loads(r[0]) for r in conn.execute("SELECT data FROM events WHERE kind = ? ORDER BY id", (kind,))]
    finally:
        conn.close()


def stored(db, sql, *args):
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


class TestTheRecord:
    def test_a_card_is_saved_without_the_secret_and_the_ledger_says_so(self, hive):
        r = hive.post("/api/tasks", json={"title": "Rotate the key", "project": "p",
                                          "description": f"It leaked: {GH}\n\n**Accept.** a new key is in use."})
        assert r.status_code < 300, r.text
        card = hive.get(f"/api/tasks/{r.json()['id']}").json()
        assert GH not in card["description"] and "[redacted: GitHub token]" in card["description"]
        assert events(hive.db, "redacted") == [{"fields": ["description"], "kinds": ["GitHub token"]}]

    def test_an_edit_is_cleaned_and_no_revision_keeps_the_secret(self, hive):
        task_id = hive.post("/api/tasks", json={"title": "Wire the warehouse", "project": "p",
                                                "description": "**Accept.** it connects."}).json()["id"]
        hive.patch(f"/api/tasks/{task_id}", json={"description": f"token={GH}\n\n**Accept.** it connects."})
        hive.patch(f"/api/tasks/{task_id}", json={"description": "**Accept.** it connects, and the token is in the keychain."})
        everything = json.dumps(stored(hive.db, "SELECT title, description FROM task_revisions")) + json.dumps(
            stored(hive.db, "SELECT title, description FROM tasks"))
        assert GH not in everything
        assert events(hive.db, "redacted")[0]["fields"] == ["description"]

    def test_a_comment_from_an_agent_is_cleaned_and_says_what_was_taken_out(self, hive):
        task_id = hive.post("/api/tasks", json={"title": "Deploy", "project": "p", "description": "**Accept.** it runs."}).json()["id"]
        r = hive.post(f"/api/tasks/{task_id}/comments", json={"body": f"Tool output: DB_PASSWORD=Xk29!fPq7zLm and {AWS}",
                                                              "author": "claude", "kind": "evidence"})
        assert r.status_code < 300, r.text
        bodies = [b for (b,) in stored(hive.db, "SELECT body FROM task_comments")]
        assert bodies and all("Xk29!fPq7zLm" not in b and AWS not in b for b in bodies)
        ev = events(hive.db, "redacted")[-1]
        assert ev["fields"] == ["comment"] and ev["kinds"] == ["AWS access key", "password or token"]

    def test_a_card_without_secrets_writes_no_redaction_event(self, hive):
        hive.post("/api/tasks", json={"title": "Plain card", "project": "p", "description": "**Accept.** nothing secret here."})
        assert events(hive.db, "redacted") == []

    def test_the_words_of_a_decision_are_cleaned(self, tmp_path):
        from total_recall import task_decisions, task_ops
        db = str(tmp_path / "d.db")
        from fastapi.testclient import TestClient

        from total_recall.hive_server import make_hive_app
        with TestClient(make_hive_app(db)):   # creates the schema, and closes the app (and its background thread) after
            pass
        conn = sqlite3.connect(db)
        try:
            task_id = task_ops.add(conn, "DECIDE: which key", "**Accept.** decided.",
                                   metadata={"kind": "decide", "options": [{"key": "a", "label": "A"}], "recommended": "a"})
        finally:
            conn.close()
        task_decisions.decide(db, task_id, "other", f"Use this one: {GH}", by="Chris")
        meta = json.loads(stored(db, "SELECT metadata_json FROM tasks WHERE id = ?", task_id)[0][0])
        assert GH not in meta["decision"]["text"] and "[redacted: GitHub token]" in meta["decision"]["text"]
