"""Per-user state: ~/.mailporter/ layout, resume caches, and logs."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

_MAILDIR = "MAILPORTER_HOME"
_APP_DIR = ".mailporter"


def mailporter_dir() -> Path:
    """Return ~/.mailporter (or $MAILPORTER_HOME if set)."""
    root = os.environ.get(_MAILDIR)
    base = Path(root).expanduser() if root else Path.home()
    d = base / _APP_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe(name: str) -> str:
    return "".join(c if (c.isalnum() or c in "._-") else "_" for c in name)


class TokenDirs:
    """Just the token directories, for auth flows that don't need a user pair."""

    def __init__(self):
        base = mailporter_dir()
        self.ms_tokens_dir = base / "ms_tokens"
        self.g_tokens_dir = base / "g_tokens"
        self.ms_tokens_dir.mkdir(parents=True, exist_ok=True)
        self.g_tokens_dir.mkdir(parents=True, exist_ok=True)


class State:
    """Persistent per-(hotmail,gmail)-pair state and resume caches."""

    def __init__(self, hotmail_user: str, gmail_user: str):
        base = mailporter_dir()
        self.ms_tokens_dir = base / "ms_tokens"
        self.g_tokens_dir = base / "g_tokens"
        self.logs_dir = base / "logs"
        for d in (self.ms_tokens_dir, self.g_tokens_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

        self.pair = f"{_safe(hotmail_user)}__{_safe(gmail_user)}"
        self.pair_dir = base / "pairs" / self.pair
        self.pair_dir.mkdir(parents=True, exist_ok=True)

        self.imported_file = self.pair_dir / "imported.jsonl"
        self.contacts_file = self.pair_dir / "contacts.jsonl"
        self.report_file = self.pair_dir / "report.json"
        self.filters_file = self.pair_dir / "filters.xml"
        self.log_file = self.logs_dir / f"{self.pair}.log"

    @property
    def logger(self) -> logging.Logger:
        return logging.getLogger(self.pair)

    def setup_logging(self, verbose: bool = False) -> logging.Logger:
        logger = logging.getLogger(self.pair)
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        if logger.handlers:
            return logger

        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh = logging.FileHandler(self.log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.setLevel(logging.DEBUG)
        logger.addHandler(fh)

        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(logging.Formatter("%(message)s"))
        sh.setLevel(logging.DEBUG if verbose else logging.INFO)
        logger.addHandler(sh)
        return logger

    # --- imported message cache -------------------------------------------
    def load_imported(self) -> tuple[dict[str, dict], set[str]]:
        """Return (cache keyed by message_id, legacy bare message_ids).

        Records written by mailporter >= 0.2 carry "scoped": true and are keyed
        by "<folder_id>:<message_id>". Older records are unscoped bare
        internetMessageIds; their raw value goes into the legacy set so resumed
        runs don't re-import them, without re-introducing cross-folder skips.
        """
        ids: dict[str, dict] = {}
        legacy: set[str] = set()
        if self.imported_file.exists():
            for line in self.imported_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    try:
                        rec = json.loads(line)
                        ids[rec["message_id"]] = rec
                        if not rec.get("scoped"):
                            legacy.add(rec["message_id"])
                    except (json.JSONDecodeError, KeyError):
                        continue
        return ids, legacy

    def mark_imported(self, message_id: str, folder: str, gmail_id: str) -> None:
        rec = {"message_id": message_id, "folder": folder,
               "gmail_id": gmail_id, "scoped": True}
        with self.imported_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    def load_contacts(self) -> dict[str, dict]:
        ids: dict[str, dict] = {}
        if self.contacts_file.exists():
            for line in self.contacts_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line:
                    try:
                        rec = json.loads(line)
                        ids[rec["email"]] = rec
                    except (json.JSONDecodeError, KeyError):
                        continue
        return ids

    def mark_contact(self, email: str, name: str, person_id: str) -> None:
        rec = {"email": email, "name": name, "person_id": person_id}
        with self.contacts_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    def save_report(self, report: dict) -> None:
        self.report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")

    def load_report(self) -> dict | None:
        if self.report_file.exists():
            try:
                return json.loads(self.report_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return None
        return None