"""Shared fake API clients for offline tests."""

from __future__ import annotations

import pytest

import mailporter.migrate as migrate_mod
from mailporter.config import Config
from mailporter.graph import GraphClient

MS_SCOPES = ("https://graph.microsoft.com/Mail.Read",)
G_SCOPES = ("https://www.googleapis.com/auth/gmail.modify",)


@pytest.fixture
def config():
    return Config(
        ms_client_id="ms-client",
        ms_authority="https://login.microsoftonline.com/consumers",
        ms_scopes=MS_SCOPES,
        g_client_id="g-client",
        g_client_secret="g-secret",
        g_scopes=G_SCOPES,
    )


class FakeMsAuth:
    def __init__(self, config, user, state, dry_run=False):
        self.dry_run = dry_run

    def token(self):
        return "ms-token"


class FakeGoogleAuth:
    def __init__(self, config, user, state, dry_run=False):
        self.dry_run = dry_run

    def credentials(self):
        return object()


class FakeGraph:
    contact_emails = staticmethod(GraphClient.contact_emails)

    def __init__(self, token, logger=None):
        self.folders = [
            {"id": "inbox", "name": "Inbox", "path": ["Inbox"], "well_known": "inbox"},
            {"id": "sent", "name": "Sent Items", "path": ["Sent Items"], "well_known": "sentitems"},
            {"id": "junk", "name": "Junk Email", "path": ["Junk Email"], "well_known": "junkemail"},
            {"id": "news", "name": "Newsletters", "path": ["Newsletters"], "well_known": None},
            {"id": "proj", "name": "Q1", "path": ["Projects", "2024", "Q1"], "well_known": None},
        ]
        self.msgs = {
            "inbox": [
                {"id": "m1", "internetMessageId": "<1@x>", "isRead": True, "isDraft": False},
                {"id": "m2", "internetMessageId": "<2@x>", "isRead": False, "isDraft": False},
            ],
            "sent": [{"id": "m3", "internetMessageId": "<3@x>", "isRead": True, "isDraft": False}],
            "news": [{"id": "m4", "internetMessageId": "<4@x>", "isRead": False, "isDraft": False}],
            "proj": [{"id": "m5", "internetMessageId": "<5@x>", "isRead": True, "isDraft": False}],
        }
        self.contacts_list = [
            {"id": "c1", "displayName": "Alice", "givenName": "Alice", "surname": "A",
             "emailAddresses": [{"name": "Alice", "address": "alice@x.com"}], "phones": [],
             "companyName": "", "jobTitle": "", "birthday": "", "personalNotes": ""},
            {"id": "c2", "displayName": "No Email", "givenName": "No", "surname": "Mail",
             "emailAddresses": [], "phones": [], "companyName": "", "jobTitle": "",
             "birthday": "", "personalNotes": ""},
        ]

    def mail_folders(self):
        return self.folders

    def messages_in_folder(self, folder_id):
        return list(self.msgs.get(folder_id, []))

    def download_rfc822(self, message_id):
        return b"From: a@b.com\r\nSubject: x\r\n\r\nbody"

    def contacts(self):
        return list(self.contacts_list)


class FakeGmail:
    @staticmethod
    def build_person(display_name, given, surname, emails, phones, company,
                     job_title, birthday, notes):
        return {"names": [{"displayName": display_name}], "emailAddresses": emails}

    def __init__(self, creds, logger=None):
        self.labels = {}
        self.imports = []
        self.contacts = []
        self.filters = []

    def refresh_label_map(self):
        self.labels = {}

    def ensure_label(self, name):
        if name not in self.labels:
            self.labels[name] = f"id:{name}"
        return self.labels[name]

    def import_message(self, raw, label_ids):
        self.imports.append(label_ids)
        return f"g{len(self.imports)}"

    def create_contact(self, person):
        self.contacts.append(person)
        return f"people/{len(self.contacts)}"

    def create_filter(self, criteria, action):
        self.filters.append((criteria, action))
        return f"f{len(self.filters)}"


@pytest.fixture
def patch_clients(monkeypatch):
    monkeypatch.setattr(migrate_mod, "MsAuth", FakeMsAuth)
    monkeypatch.setattr(migrate_mod, "GoogleAuth", FakeGoogleAuth)
    monkeypatch.setattr(migrate_mod, "GraphClient", FakeGraph)
    monkeypatch.setattr(migrate_mod, "GmailClient", FakeGmail)


RULES_CSV = """match_type,value,action,folder,forward_to
from,news@x.com,move,Newsletters,
from,boss@x.com,mark_read,,
"""