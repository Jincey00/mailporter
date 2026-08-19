"""Thin client for the Microsoft Graph API (personal accounts)."""

from __future__ import annotations

import time
from typing import Any, Iterator

import requests

GRAPH_BASE = "https://graph.microsoft.com/v1.0"


class GraphError(RuntimeError):
    pass


class GraphClient:
    def __init__(self, access_token: str, logger=None):
        self._token = access_token
        self._log = logger

    # --- plumbing ----------------------------------------------------------
    def _headers(self, accept: str = "application/json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": accept,
        }

    def _request(self, method: str, url: str, params: dict | None = None,
                 accept: str = "application/json", max_retries: int = 5) -> requests.Response:
        for attempt in range(max_retries):
            resp = requests.request(method, url, headers=self._headers(accept),
                                    params=params, timeout=120)
            if resp.status_code == 429:
                wait = float(resp.headers.get("Retry-After", 5 * (attempt + 1)))
                self._log and self._log.info(f"Graph rate limit: sleeping {wait}s")
                time.sleep(wait)
                continue
            if resp.status_code >= 500 and attempt < max_retries - 1:
                self._log and self._log.warning(f"Graph {resp.status_code} on {url}; retrying")
                time.sleep(2 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                raise GraphError(f"Graph {method} {url} -> {resp.status_code}: {resp.text[:400]}")
            return resp
        raise GraphError(f"Graph {method} {url} failed after retries")

    def get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        return self._request("GET", GRAPH_BASE + path, params=params).json()

    def me(self) -> dict[str, Any]:
        return self.get("/me")

    def iter_pages(self, path: str, params: dict | None = None, field: str = "value") -> Iterator[dict]:
        """Iterate every item across a paginated Graph collection."""
        url = GRAPH_BASE + path
        query = dict(params or {})
        while url:
            resp = self._request("GET", url, params=query)
            query = {}
            data = resp.json()
            yield from data.get(field, [])
            url = data.get("@odata.nextLink", "")

    # --- mail --------------------------------------------------------------
    def mail_folders(self) -> list[dict[str, Any]]:
        """Return every mail folder with its id, name, well-known name, and path."""
        folders: dict[str, dict[str, Any]] = {}
        for top in self.iter_pages("/me/mailFolders",
                                   params={"$select": "id,displayName,parentFolderId,wellKnownName,childFolderCount"}):
            self._collect_folder(top, [], folders)
        return list(folders.values())

    def _collect_folder(self, folder: dict[str, Any], parent_path: list[str],
                        out: dict[str, dict[str, Any]]) -> None:
        fid = folder["id"]
        name = folder.get("displayName", "Unnamed")
        path = parent_path + [name]
        out[fid] = {
            "id": fid,
            "name": name,
            "path": list(path),
            "well_known": folder.get("wellKnownName"),
        }
        children = self.iter_pages(
            f"/me/mailFolders/{fid}/childFolders",
            params={"$select": "id,displayName,parentFolderId,wellKnownName,childFolderCount"},
        )
        for child in children:
            self._collect_folder(child, path, out)

    def messages_in_folder(self, folder_id: str) -> Iterator[dict[str, Any]]:
        select = "id,internetMessageId,isRead,isDraft,receivedDateTime,parentFolderId"
        yield from self.iter_pages(
            f"/me/mailFolders/{folder_id}/messages",
            params={"$top": "50", "$select": select},
        )

    def download_rfc822(self, message_id: str) -> bytes:
        resp = self._request("GET", f"{GRAPH_BASE}/me/messages/{message_id}/$value",
                             accept="message/rfc2822")
        return resp.content

    # --- contacts ----------------------------------------------------------
    def contacts(self) -> Iterator[dict[str, Any]]:
        select = ("id,displayName,givenName,surname,emailAddresses,phones,"
                  "homeAddress,businessAddress,otherAddress,birthday,jobTitle,"
                  "companyName,department,webUrls,personalNotes")
        yield from self.iter_pages("/me/contacts", params={"$top": "100", "$select": select})

    @staticmethod
    def contact_emails(contact: dict[str, Any]) -> list[str]:
        emails: list[str] = []
        for e in contact.get("emailAddresses", []):
            addr = (e.get("address") or "").strip().lower()
            if addr:
                emails.append(addr)
        return emails