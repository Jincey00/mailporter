"""Tests for the web UI (FastAPI TestClient, fully offline)."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from mailporter.config import config_path
from mailporter.rules import default_rules_path
from mailporter.web.app import app

VALID_CREDS = {
    "microsoft": {
        "client_id": "ms-client-id-123",
        "authority": "https://login.microsoftonline.com/consumers/",
    },
    "google": {
        "client_id": "google-client-id-123",
        "client_secret": "google-secret-456",
    },
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILPORTER_HOME", str(tmp_path))
    monkeypatch.setenv("MAILPORTER_CONFIG", str(tmp_path / "config.json"))
    with TestClient(app) as c:
        yield c


def _csrf_headers():
    return {"X-CSRF-Token": app.state.csrf}


def test_pages_render(client):
    for path in ["/", "/migrate", "/rules", "/history", "/settings"]:
        r = client.get(path)
        assert r.status_code == 200, path
        assert "mailporter" in r.text


def test_unknown_job_redirects_to_dashboard(client):
    r = client.get("/progress/nope", follow_redirects=False)
    assert r.status_code == 307


def test_post_without_csrf_is_rejected(client):
    r = client.post("/api/rules/save", json={"rows": []})
    assert r.status_code == 403


def test_connections_no_config(client):
    r = client.get("/api/connections")
    assert r.status_code == 200
    data = r.json()
    assert data["config_ok"] is False
    assert data["microsoft"] == []
    assert data["google"] == []


def test_rules_round_trip(client):
    rows = [
        {"match_type": "from", "value": "boss@example.com", "action": "label",
         "folder": "Boss", "forward_to": ""},
        {"match_type": "subject", "value": "invoice", "action": "archive",
         "folder": "", "forward_to": ""},
    ]
    r = client.post("/api/rules/save", json={"rows": rows}, headers=_csrf_headers())
    assert r.status_code == 200
    assert r.json()["count"] == 2

    r = client.get("/api/rules")
    assert r.json()["exists"] is True
    assert r.json()["rules"] == rows

    r = client.get("/api/rules/download")
    assert r.status_code == 200
    text = r.text
    assert "boss@example.com" in text
    assert "Boss" in text


def test_rules_save_validates(client):
    bad = [{"match_type": "bogus", "value": "", "action": "label", "folder": "x", "forward_to": ""}]
    r = client.post("/api/rules/save", json={"rows": bad}, headers=_csrf_headers())
    assert r.status_code == 400


def test_rules_upload(client):
    content = "match_type,value,action,folder,forward_to\nfrom,noreply@x.com,delete,,\n"
    r = client.post("/api/rules/upload", json={"content": content}, headers=_csrf_headers())
    assert r.status_code == 200
    assert r.json()["count"] == 1


def test_settings_save_and_keep_secret(client):
    r = client.post("/api/settings/save", json=VALID_CREDS, headers=_csrf_headers())
    assert r.status_code == 200
    assert config_path().exists()

    r = client.get("/api/settings")
    data = r.json()
    assert data["exists"] is True
    assert data["ms_client_id"] == "ms-client-id-123"
    assert data["g_client_secret"] != "google-secret-456"  # masked
    assert "google-secret" not in data["g_client_secret"]

    # Saving again with a masked/blank secret must keep the stored one.
    payload = json.loads(json.dumps(VALID_CREDS))
    payload["google"]["client_secret"] = ""
    r = client.post("/api/settings/save", json=payload, headers=_csrf_headers())
    assert r.status_code == 200
    from mailporter.config import load_config

    assert load_config().g_client_secret == "google-secret-456"


def test_settings_save_requires_fields(client):
    r = client.post("/api/settings/save", json={"microsoft": {}, "google": {}},
                    headers=_csrf_headers())
    assert r.status_code == 400


def test_migrate_create_requires_config_and_tokens(client):
    r = client.post("/api/migrate/create", headers=_csrf_headers(), json={
        "hotmail": "a@hotmail.com", "gmail": "b@gmail.com",
    })
    assert r.status_code == 400  # no config

    client.post("/api/settings/save", json=VALID_CREDS, headers=_csrf_headers())
    r = client.post("/api/migrate/create", headers=_csrf_headers(), json={
        "hotmail": "a@hotmail.com", "gmail": "b@gmail.com",
    })
    assert r.status_code == 400  # tokens not connected


def test_history_empty(client):
    r = client.get("/api/history")
    assert r.status_code == 200
    assert r.json()["history"] == []


def test_default_rules_path_uses_mailporter_home(client, tmp_path):
    assert str(default_rules_path()) == str(tmp_path / ".mailporter" / "rules.csv")


def test_job_runs_to_completion(client, tmp_path, monkeypatch):
    """A migration started through the API runs in the background and finishes."""
    import time

    import mailporter.migrate as migrate_mod
    from tests.fakes import FakeGmail, FakeGoogleAuth, FakeGraph, FakeMsAuth

    monkeypatch.setattr(migrate_mod, "MsAuth", FakeMsAuth)
    monkeypatch.setattr(migrate_mod, "GoogleAuth", FakeGoogleAuth)
    monkeypatch.setattr(migrate_mod, "GraphClient", FakeGraph)
    monkeypatch.setattr(migrate_mod, "GmailClient", FakeGmail)

    assert client.post("/api/settings/save", json=VALID_CREDS,
                       headers=_csrf_headers()).status_code == 200

    root = tmp_path / ".mailporter"
    (root / "ms_tokens").mkdir(parents=True)
    (root / "g_tokens").mkdir(parents=True)
    (root / "ms_tokens" / "a_hotmail.com.json").write_text(
        json.dumps({"user": "a@hotmail.com", "data": ""}), encoding="utf-8")
    (root / "g_tokens" / "b_gmail.com.json").write_text(
        json.dumps({"user": "b@gmail.com", "data": "{}"}), encoding="utf-8")

    r = client.post("/api/migrate/create", headers=_csrf_headers(), json={
        "hotmail": "a@hotmail.com", "gmail": "b@gmail.com",
        "do_contacts": True, "use_rules": False,
    })
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]

    deadline = time.time() + 15
    snap = None
    while time.time() < deadline:
        snap = client.get(f"/api/jobs/{job_id}").json()
        if snap["state"] == "done":
            break
        time.sleep(0.05)
    assert snap is not None
    assert snap["state"] == "done"
    types = [e["type"] for e in snap["events"]]
    assert "phase" in types
    assert "folder_done" in types
    assert snap["events"][-1] == {"type": "job_end", "state": "done"}

    state_dir = tmp_path / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    assert (state_dir / "report.json").exists()
    assert (state_dir / "imported.jsonl").exists()


def test_migrate_create_rejects_second_job(client, tmp_path, monkeypatch):
    """Only one migration runs at a time (409 on a second start)."""
    import time

    import mailporter.migrate as migrate_mod
    from tests.fakes import FakeGmail, FakeGoogleAuth, FakeGraph, FakeMsAuth

    monkeypatch.setattr(migrate_mod, "MsAuth", FakeMsAuth)
    monkeypatch.setattr(migrate_mod, "GoogleAuth", FakeGoogleAuth)
    monkeypatch.setattr(migrate_mod, "GraphClient", FakeGraph)
    monkeypatch.setattr(migrate_mod, "GmailClient", FakeGmail)
    client.post("/api/settings/save", json=VALID_CREDS, headers=_csrf_headers())

    root = tmp_path / ".mailporter"
    (root / "ms_tokens").mkdir(parents=True)
    (root / "g_tokens").mkdir(parents=True)
    (root / "ms_tokens" / "a_hotmail.com.json").write_text(
        json.dumps({"user": "a@hotmail.com", "data": ""}), encoding="utf-8")
    (root / "g_tokens" / "b_gmail.com.json").write_text(
        json.dumps({"user": "b@gmail.com", "data": "{}"}), encoding="utf-8")

    r1 = client.post("/api/migrate/create", headers=_csrf_headers(), json={
        "hotmail": "a@hotmail.com", "gmail": "b@gmail.com", "use_rules": False,
    })
    assert r1.status_code == 200

    r2 = client.post("/api/migrate/create", headers=_csrf_headers(), json={
        "hotmail": "a@hotmail.com", "gmail": "b@gmail.com", "use_rules": False,
    })
    assert r2.status_code == 409

    # Let the first job finish so the thread doesn't outlive the test process.
    job_id = r1.json()["job_id"]
    deadline = time.time() + 15
    while time.time() < deadline:
        if client.get(f"/api/jobs/{job_id}").json()["state"] == "done":
            break
        time.sleep(0.05)