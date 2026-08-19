"""Gmail + Google People API client used for the destination account."""

from __future__ import annotations

import io
import time
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

SYSTEM_LABELS = {
    "INBOX", "SPAM", "TRASH", "UNREAD", "STARRED", "IMPORTANT", "SENT", "DRAFT",
}


class GmailClient:
    def __init__(self, creds: Credentials, logger=None):
        self._creds = creds
        self._log = logger
        self._gmail = None
        self._people = None
        self._label_map: dict[str, str] | None = None

    def _gmail_service(self):
        if self._creds.expired:
            self._creds.refresh(Request())
        if self._gmail is None:
            self._gmail = build("gmail", "v1", credentials=self._creds, cache_discovery=False)
        return self._gmail

    def _people_service(self):
        if self._creds.expired:
            self._creds.refresh(Request())
        if self._people is None:
            self._people = build("people", "v1", credentials=self._creds, cache_discovery=False)
        return self._people

    # --- generic retry -----------------------------------------------------
    def _call(self, fn, *args, max_retries: int = 6, **kwargs):
        for attempt in range(max_retries):
            try:
                return fn(*args, **kwargs)
            except HttpError as exc:
                code = exc.resp.status
                if code in (429, 500, 502, 503) and attempt < max_retries - 1:
                    wait = 2 ** attempt + int(time.time() % 3)
                    self._log and self._log.info(f"Gmail API {code}: sleeping {wait}s")
                    time.sleep(wait)
                    continue
                raise
        raise RuntimeError("unreachable")

    # --- profile / labels ---------------------------------------------------
    def profile_email(self) -> str:
        data = self._call(self._gmail_service().users().getProfile, userId="me")
        return data.get("emailAddress", "")

    def refresh_label_map(self) -> dict[str, str]:
        result = self._call(self._gmail_service().users().labels().list, userId="me")
        self._label_map = {lbl["name"]: lbl["id"] for lbl in result.get("labels", [])}
        return self._label_map

    def ensure_label(self, name: str) -> str:
        if self._label_map is None:
            self.refresh_label_map()
        if name in self._label_map:
            return self._label_map[name]
        body = {
            "name": name,
            "labelListVisibility": "labelShow",
            "messageListVisibility": "show",
        }
        created = self._call(self._gmail_service().users().labels().create,
                             userId="me", body=body)
        self._label_map[name] = created["id"]
        self._log and self._log.info(f"Created Gmail label: {name}")
        return created["id"]

    def list_filters(self) -> list[dict[str, Any]]:
        result = self._call(self._gmail_service().users().settings().filters().list, userId="me")
        return result.get("filter", [])

    # --- mail ---------------------------------------------------------------
    def import_message(self, raw: bytes, label_ids: list[str]) -> str:
        service = self._gmail_service()
        media = MediaIoBaseUpload(io.BytesIO(raw), mimetype="message/rfc2822")
        body = {"internalDateSource": "dateHeader", "labelIds": label_ids}
        result = self._call(
            service.users().messages().import_,
            userId="me",
            body=body,
            media_body=media,
        )
        return result["id"]

    # --- filters ------------------------------------------------------------
    def create_filter(self, criteria: dict[str, Any], action: dict[str, Any]) -> str:
        body = {}
        if criteria:
            body["criteria"] = criteria
        if action:
            body["action"] = action
        result = self._call(self._gmail_service().users().settings().filters().create,
                            userId="me", body=body)
        return result["id"]

    # --- contacts -----------------------------------------------------------
    def create_contact(self, person: dict[str, Any]) -> str:
        result = self._call(self._people_service().people().createContact, body=person)
        return result.get("resourceName", "")

    @staticmethod
    def build_person(display_name: str, given: str, surname: str,
                     emails: list[str], phones: list[str],
                     company: str, job_title: str, birthday: str,
                     notes: str) -> dict[str, Any]:
        person: dict[str, Any] = {}
        names = []
        entry: dict[str, str] = {}
        if given:
            entry["givenName"] = given
        if surname:
            entry["familyName"] = surname
        if display_name:
            entry["displayName"] = display_name
        if entry:
            names.append(entry)
        if names:
            person["names"] = names
        if emails:
            person["emailAddresses"] = [{"value": e} for e in emails]
        if phones:
            person["phoneNumbers"] = [{"value": p} for p in phones]
        if company or job_title:
            org = {}
            if company:
                org["name"] = company
            if job_title:
                org["title"] = job_title
            person["organizations"] = [org]
        if birthday:
            person["birthdays"] = [{"date": _parse_birthday(birthday)}]
        if notes:
            person["biographies"] = [{"value": notes, "contentType": "TEXT_PLAIN"}]
        return person


def _parse_birthday(value: str) -> dict[str, int] | None:
    """Parse an ISO date string (yyyy-mm-dd) into a People API date dict."""
    import datetime

    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y-%m"):
        try:
            dt = datetime.datetime.strptime(value, fmt)
            return {"year": dt.year, "month": dt.month, "day": dt.day}
        except ValueError:
            continue
    return None