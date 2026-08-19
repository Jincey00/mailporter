"""End-to-end tests for the migrate orchestration using fakes for both APIs."""

from __future__ import annotations

import json

import pytest

import mailporter.migrate as migrate_mod
from tests.fakes import (
    FakeGmail,
    FakeGoogleAuth,
    FakeGraph,
    FakeMsAuth,
    RULES_CSV,
    config,
    patch_clients,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("MAILPORTER_HOME", str(tmp_path))
    return tmp_path


def test_migrate_end_to_end(config, patch_clients, home, tmp_path):
    rules = tmp_path / "rules.csv"
    rules.write_text(RULES_CSV)

    report = migrate_mod.migrate(
        config, "a@hotmail.com", "b@gmail.com", rules_path=str(rules),
    )

    # System folders + custom folders; junk skipped.
    assert set(report["folders"].keys()) == {
        "Inbox", "Sent Items", "Newsletters", "Projects / 2024 / Q1",
    }
    assert report["folders"]["Inbox"]["source_total"] == 2
    assert report["folders"]["Newsletters"]["migrated"] == 1
    assert report["labels_created"] == ["Newsletters", "Projects/2024/Q1"]

    assert report["contacts"]["added"] == 1
    assert report["contacts"]["skipped"] == 1  # contact with no email
    assert report["filters"]["created"] == 2

    state_dir = home / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    imported = state_dir / "imported.jsonl"
    lines = imported.read_text().splitlines()
    assert len(lines) == 5  # all non-junk messages
    assert (state_dir / "filters.xml").exists()
    assert (state_dir / "report.json").exists()
    assert (state_dir / "contacts.jsonl").exists()


def test_migrate_resumes_legacy_unscoped_cache(config, patch_clients, home, tmp_path):
    """Pre-0.2 caches (bare internetMessageId, no scope marker) still resume."""
    state_dir = home / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    state_dir.mkdir(parents=True)
    (state_dir / "imported.jsonl").write_text(
        "\n".join(json.dumps({"message_id": f"<{i}@x>", "folder": "x", "gmail_id": "g"})
                 for i in range(1, 6)) + "\n"
    )

    report = migrate_mod.migrate(config, "a@hotmail.com", "b@gmail.com")

    total_skipped = sum(f["skipped_dup"] for f in report["folders"].values())
    assert total_skipped == 5
    assert all(f["migrated"] == 0 for f in report["folders"].values())


def test_migrate_resumes_scoped_keys(config, patch_clients, home, tmp_path):
    """New-format resume cache (folder-scoped message ids) is honored."""
    state_dir = home / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    state_dir.mkdir(parents=True)
    scoped = {"inbox": ["m1", "m2"], "sent": ["m3"],
              "news": ["m4"], "proj": ["m5"]}
    lines = []
    for folder, mids in scoped.items():
        for mid in mids:
            lines.append(json.dumps({"message_id": f"{folder}:{mid}",
                                     "folder": folder, "gmail_id": "g",
                                     "scoped": True}))
    (state_dir / "imported.jsonl").write_text("\n".join(lines) + "\n")

    report = migrate_mod.migrate(config, "a@hotmail.com", "b@gmail.com")

    total_skipped = sum(f["skipped_dup"] for f in report["folders"].values())
    assert total_skipped == 5
    assert all(f["migrated"] == 0 for f in report["folders"].values())


class FakeGraphDup(FakeGraph):
    """Same message present in two folders (Inbox + Newsletters)."""

    def __init__(self, token, logger=None):
        super().__init__(token, logger)
        self.msgs["news"].append(
            {"id": "m6", "internetMessageId": "<2@x>", "isRead": True, "isDraft": False}
        )


def test_migrate_same_message_in_two_folders(config, patch_clients, home,
                                             monkeypatch):
    """Issue #1: a message in two folders must be imported into both."""
    monkeypatch.setattr(migrate_mod, "GraphClient", FakeGraphDup)

    report = migrate_mod.migrate(config, "a@hotmail.com", "b@gmail.com")

    assert report["folders"]["Inbox"]["migrated"] == 2
    assert report["folders"]["Newsletters"]["migrated"] == 2

    state_dir = home / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    lines = (state_dir / "imported.jsonl").read_text().splitlines()
    keys = {json.loads(line)["message_id"] for line in lines}
    assert "inbox:m2" in keys
    assert "news:m6" in keys
    assert len(keys) == 6


def test_migrate_dry_run_writes_nothing(config, patch_clients, home, tmp_path):
    rules = tmp_path / "rules.csv"
    rules.write_text(RULES_CSV)
    report = migrate_mod.migrate(
        config, "a@hotmail.com", "b@gmail.com", rules_path=str(rules),
        dry_run=True,
    )
    assert report["dry_run"] is True
    assert report["folders"]["Newsletters"]["source_total"] == 1
    assert report["folders"]["Newsletters"]["migrated"] == 0
    assert report["filters"]["created"] == 2
    state_dir = home / ".mailporter" / "pairs" / "a_hotmail.com__b_gmail.com"
    assert not (state_dir / "imported.jsonl").exists()
    assert not (state_dir / "contacts.jsonl").exists()
    assert not (state_dir / "filters.xml").exists()


def test_migrate_progress_events(config, patch_clients, home, tmp_path):
    rules = tmp_path / "rules.csv"
    rules.write_text(RULES_CSV)
    events: list[dict] = []

    migrate_mod.migrate(
        config, "a@hotmail.com", "b@gmail.com", rules_path=str(rules),
        progress=events.append,
    )

    types = [e["type"] for e in events]
    assert types[0] == "phase"
    assert types[1] == "phase"
    assert "folder_start" in types
    assert "folder_progress" in types
    assert "folder_done" in types
    assert "contacts_progress" in types
    assert "rules_done" in types
    assert types[-1] == "done"
    for ev in events:
        assert "ts" in ev


def test_migrate_stop_event(config, patch_clients, home, tmp_path):
    import threading

    stop = threading.Event()
    events: list[dict] = []
    # Stop immediately: no mail should be imported, and the report is marked stopped.
    stop.set()
    report = migrate_mod.migrate(
        config, "a@hotmail.com", "b@gmail.com",
        progress=events.append, stop_event=stop,
    )
    assert report["stopped"] is True
    assert all(f["migrated"] == 0 for f in report["folders"].values())
    assert not any(e["type"] == "contacts_progress" for e in events)
    assert not any(e["type"] == "rules_done" for e in events)


def test_migrate_stop_event_midway(config, patch_clients, home, tmp_path):
    import threading

    stop = threading.Event()
    events: list[dict] = []

    def stopper(event):
        events.append(event)
        if event.get("folder") == "Sent Items":
            stop.set()

    report = migrate_mod.migrate(
        config, "a@hotmail.com", "b@gmail.com",
        progress=stopper, stop_event=stop,
    )
    assert report["stopped"] is True
    assert report["folders"]["Inbox"]["migrated"] == 2
    assert report["folders"]["Sent Items"]["migrated"] == 0
    assert not any(e["type"] == "contacts_progress" for e in events)