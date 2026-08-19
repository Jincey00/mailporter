"""Microsoft Graph OAuth via the device-code flow (personal Microsoft accounts).

One-time interactive sign-in per Hotmail user. The refresh token is persisted
in ~/.mailporter/ms_tokens/<user>.json so later runs only need the email
address. Microsoft requires OAuth (basic auth / app passwords are gone), so a
literal "password" input is not possible for consumer accounts.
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
        self._app: msal.PublicClientApplication | None = None

    def _safe(self) -> str:
        return "".join(c if (c.isalnum() or c in "._-") else "_" for c in self.user)

    def _cache(self) -> msal.TokenCache:
        cache = msal.TokenCache()
        if self.token_file.exists():
            try:
                cache.deserialize(self.token_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return cache

    def _save_cache(self, cache: msal.TokenCache) -> None:
        self.token_file.write_text(cache.serialize(), encoding="utf-8")
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass

    def _client(self) -> msal.PublicClientApplication:
        if self._app is None:
            self._app = msal.PublicClientApplication(
                self.config.ms_client_id,
                authority=self.config.ms_authority,
                token_cache=self._cache(),
            )
        return self._app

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

        flow = app.initiate_device_flow(scopes=list(self.config.ms_scopes))
        if "user_code" not in flow:
            raise MsAuthError(f"Could not start device flow: {flow}")
        print("\n" + "=" * 64)
        print("MICROSOFT SIGN-IN REQUIRED (one time)")
        print("Go to https://microsoft.com/devicelogin and enter this code:")
        print(f"\n    {flow['user_code']}\n")
        print("Press Enter after you have signed in and approved access...")
        print("=" * 64)
        result = app.acquire_token_by_device_flow(flow)
        if "access_token" not in result:
            raise MsAuthError(f"Microsoft sign-in failed: {result.get('error_description', result)}")
        self._save_cache(app.token_cache)
        return result["access_token"]