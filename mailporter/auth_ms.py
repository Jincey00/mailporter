"""Microsoft Graph OAuth via the device-code flow (personal Microsoft accounts).

One-time interactive sign-in per Hotmail user. The refresh token is persisted
in ~/.mailporter/ms_tokens/<user>.json so later runs only need the email
address. Microsoft requires OAuth (basic auth / app passwords are gone), so a
literal "password" input is not possible for consumer accounts.

Both the CLI and the web UI use this module. The web UI drives the flow with
initiate_device_flow() + acquire_device_flow() so it can show the device code
on a page and poll for completion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import msal

from .config import Config
from .state import State


class MsAuthError(RuntimeError):
    pass


class MsAuth:
    def __init__(self, config: Config, user: str, state: State, dry_run: bool = False):
        self.config = config
        self.user = user.strip().lower()
        self.dry_run = dry_run
        self.token_file: Path = state.ms_tokens_dir / f"{self._safe()}.json"
        self._client: msal.PublicClientApplication | None = None

    def _safe(self) -> str:
        return "".join(c if (c.isalnum() or c in "._-") else "_" for c in self.user)

    def has_token(self) -> bool:
        return self.token_file.exists() and self.token_file.stat().st_size > 0

    def revoke(self) -> None:
        if self.token_file.exists():
            self.token_file.unlink()

    # --- token cache ---------------------------------------------------------
    def _cache(self) -> msal.TokenCache:
        cache = msal.TokenCache()
        if self.token_file.exists():
            try:
                data = json.loads(self.token_file.read_text(encoding="utf-8"))
                cache.deserialize(data.get("data", ""))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                pass
        return cache

    def _save_cache(self, cache: msal.TokenCache) -> None:
        wrapper = {"user": self.user, "data": cache.serialize()}
        self.token_file.write_text(json.dumps(wrapper), encoding="utf-8")
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass

    def _client(self) -> msal.PublicClientApplication:
        if self._client is None:
            self._client = msal.PublicClientApplication(
                self.config.ms_client_id,
                authority=self.config.ms_authority,
                token_cache=self._cache(),
            )
        return self._client

    # --- CLI path -----------------------------------------------------------
    def token(self) -> str:
        return self._acquire()

    def _acquire(self) -> str:
        app = self._client()
        accounts = app.get_accounts()
        if accounts:
            result: dict[str, Any] | None = app.acquire_token_silent(
                list(self.config.ms_scopes), account=accounts[0]
            )
            if result and "access_token" in result:
                self._save_cache(app.token_cache)
                return result["access_token"]

        if self.dry_run:
            raise MsAuthError(
                "no cached Microsoft token; run once without --dry-run to authorize"
            )

        flow = self.initiate_device_flow()
        print("\n" + "=" * 64)
        print("MICROSOFT SIGN-IN REQUIRED (one time)")
        print("Go to https://microsoft.com/devicelogin and enter this code:")
        print(f"\n    {flow['user_code']}\n")
        print("Press Enter after you have signed in and approved access...")
        print("=" * 64)
        return self.acquire_device_flow(flow)

    # --- web UI path ---------------------------------------------------------
    def initiate_device_flow(self) -> dict[str, Any]:
        app = self._client()
        flow = app.initiate_device_flow(scopes=list(self.config.ms_scopes))
        if "user_code" not in flow:
            raise MsAuthError(f"Could not start device flow: {flow}")
        return flow

    def acquire_device_flow(self, flow: dict[str, Any]) -> str:
        app = self._client()
        result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise MsAuthError(
                f"Microsoft sign-in failed: {result.get('error_description', result)}"
            )
        self._save_cache(app.token_cache)
        return result["access_token"]


def list_ms_users(tokens_dir: Path) -> list[str]:
    """Email addresses of Microsoft accounts with cached tokens."""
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