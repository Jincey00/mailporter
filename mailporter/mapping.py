"""Mapping between Outlook mail folders and Gmail labels/behaviour.

Outlook folders become Gmail labels. System folders map onto Gmail's reserved
labels (Inbox, Sent Mail); Junk / Deleted Items / Drafts are skipped because
importing spam, trash, and drafts adds no value.
"""

from __future__ import annotations

from typing import Any

# Graph well-known folder names -> Gmail handling.
# value: Gmail label id, or None (import, no custom label), or SKIP.
WELL_KNOWN: dict[str, str] = {
    "inbox": "INBOX",
    "sentitems": "SENT",
    "sent": "SENT",
    "archive": None,
    "clutter": None,
    "drafts": "SKIP",
    "junkemail": "SKIP",
    "deleteditems": "SKIP",
}

# Custom folders that should never be turned into labels.
ALWAYS_SKIP_NAMES = {"files", "conversation action settings", "rss feeds"}


class FolderPlan:
    """Where a source folder's messages should land in Gmail."""

    def __init__(self, folder: dict[str, Any], label_id: str, label_name: str | None):
        self.folder = folder
        self.label_id = label_id          # Gmail label id (system or custom) or None
        self.label_name = label_name      # label display name or None

    @property
    def skip(self) -> bool:
        return self.label_id == "SKIP"

    @property
    def system(self) -> bool:
        return self.label_name is None and not self.skip


def plan_folder(folder: dict[str, Any]) -> FolderPlan:
    well_known = (folder.get("well_known") or "").lower()
    if well_known in WELL_KNOWN:
        target = WELL_KNOWN[well_known]
        return FolderPlan(folder, target, None)

    name = folder.get("name") or ""
    path = folder.get("path") or [name]
    if name.lower() in ALWAYS_SKIP_NAMES:
        return FolderPlan(folder, "SKIP", None)

    label_name = "/".join(path)
    return FolderPlan(folder, label_name, label_name)


def label_ids_for(plan: FolderPlan, is_read: bool) -> list[str]:
    """Gmail label ids for an imported message from this folder."""
    ids: list[str] = []
    if plan.label_id not in (None, "SKIP"):
        ids.append(plan.label_id)
    if not is_read:
        ids.append("UNREAD")
    return ids


SYSTEM_FOLDER_ID_MAP = {
    "inbox": "INBOX",
    "sentitems": "SENT",
    "sent": "SENT",
    "archive": None,
}


def resolve_rule_folder(well_known_or_name: str) -> str | None:
    """Map a rules.csv folder name onto a Gmail system label id, else None."""
    key = (well_known_or_name or "").strip().lower()
    if key in SYSTEM_FOLDER_ID_MAP:
        return SYSTEM_FOLDER_ID_MAP[key]
    return None