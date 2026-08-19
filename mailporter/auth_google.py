"""Google (Gmail + People) OAuth via the local-server flow.

One-time interactive sign-in per Gmail user. The refresh token is persisted in
~/.mailporter/g_tokens/<user>.json so later runs only need the email address.
"""

from __future__ import annotations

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

    def credentials(self) -> Credentials:
        if self.token_file.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(self.token_file), self.scopes)
            except Exception:
                creds = None
            if creds and creds.valid:
                return creds
            if creds and creds.expired and creds.refresh_token:
                if self.dry_run:
                    raise GoogleAuthError("cached Google token expired (dry-run: not refreshing)")
                creds.refresh(Request())
                self._save(creds)
                return creds
        if self.dry_run:
            raise GoogleAuthError("no cached Google token in dry-run mode")
        return self._interactive()

    def _interactive(self) -> Credentials:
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

    def _save(self, creds: Credentials) -> None:
        self.token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass