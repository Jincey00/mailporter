"""Google (Gmail + People) OAuth via the local-server / redirect flow.

One-time interactive sign-in per Gmail user. The refresh token is persisted in
~/.mailporter/g_tokens/<user>.json so later runs only need the email address.

CLI: uses the local-server flow (run_local_server) that opens a browser.
Web UI: uses authorization_url() + exchange_code() so the redirect happens
inside the FastAPI app (callback at http://localhost:<port>/oauth2callback).
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from .config import Config
from .state import State


class GoogleAuthError(RuntimeError):
    pass


_CLIENT_CONFIG = {
    "installed": {
        "client_id": None,
        "project_id": "mailporter",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_secret": None,
        "redirect_uris": ["http://localhost"],
    }
}


class GoogleAuth:
    def __init__(self, config: Config, user: str, state: State, dry_run: bool = False):
        self.config = config
        self.user = user.strip().lower()
        self.dry_run = dry_run
        self.token_file: Path = state.g_tokens_dir / f"{self._safe()}.json"
        self.scopes = list(config.g_scopes)

    def _safe(self) -> str:
        return "".join(c if (c.isalnum() or c in "._-") else "_" for c in self.user)

    def has_token(self) -> bool:
        return self.token_file.exists() and self.token_file.stat().st_size > 0

    def revoke(self) -> None:
        if self.token_file.exists():
            self.token_file.unlink()

    # --- storage -------------------------------------------------------------
    def _load(self) -> Credentials | None:
        if not self.token_file.exists():
            return None
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
            creds = Credentials.from_authorized_user_info(
                json.loads(data["data"]), self.scopes
            )
            return creds
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def _save(self, creds: Credentials) -> None:
        wrapper = {"user": self.user, "data": creds.to_json()}
        self.token_file.write_text(json.dumps(wrapper), encoding="utf-8")
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass

    # --- CLI path -----------------------------------------------------------
    def credentials(self) -> Credentials:
        creds = self._load()
        if creds and creds.valid:
            return creds
        if creds and creds.expired and creds.refresh_token:
            if self.dry_run:
                raise GoogleAuthError(
                    "cached Google token expired (dry-run: not refreshing)"
                )
            creds.refresh(Request())
            self._save(creds)
            return creds
        if self.dry_run:
            raise GoogleAuthError(
                "no cached Google token; run once without --dry-run to authorize"
            )

        _CLIENT_CONFIG["installed"]["client_id"] = self.config.g_client_id
        _CLIENT_CONFIG["installed"]["client_secret"] = self.config.g_client_secret
        flow = InstalledAppFlow.from_client_config(_CLIENT_CONFIG, self.scopes)
        open_browser = os.environ.get("MAILPORTER_NO_BROWSER", "") == ""
        print("\n" + "=" * 64)
        print("GOOGLE SIGN-IN REQUIRED (one time)")
        print("A browser window will open; sign in as the destination Gmail user")
        print("and approve the requested permissions (Gmail + Contacts).")
        if not open_browser:
            print("Open the printed URL in any browser on this machine.")
        print("=" * 64)
        creds = flow.run_local_server(open_browser=open_browser, port=0)
        self._save(creds)
        return creds

    # --- web UI path ---------------------------------------------------------
    def _flow(self, redirect_uri: str) -> InstalledAppFlow:
        cfg = copy.deepcopy(_CLIENT_CONFIG)
        cfg["installed"]["client_id"] = self.config.g_client_id
        cfg["installed"]["client_secret"] = self.config.g_client_secret
        flow = InstalledAppFlow.from_client_config(cfg, self.scopes)
        flow.redirect_uri = redirect_uri
        return flow

    def authorization_url(self, state: str, redirect_uri: str) -> str:
        flow = self._flow(redirect_uri)
        url, _ = flow.authorization_url(access_type="offline", prompt="consent", state=state)
        return url

    def exchange_code(self, code: str, redirect_uri: str) -> Credentials:
        flow = self._flow(redirect_uri)
        flow.fetch_token(code=code)
        creds = flow.credentials
        self._save(creds)
        return creds


def list_g_users(tokens_dir: Path) -> list[str]:
    """Email addresses of Google accounts with cached tokens."""
    users: list[str] = []
    if not tokens_dir.exists():
        return users
    for f in sorted(tokens_dir.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            user = data.get("user", "")
            if user:
                users.append(user)
        except (json.JSONDecodeError, OSError):
            continue
    return users