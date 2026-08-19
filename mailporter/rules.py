"""Turn a hand-maintained rules.csv (one row per Outlook rule) into Gmail filters.

Hotmail does not expose its inbox rules through any API, so they have to be
entered once. The tool then converts each row into a Gmail filter, pushes it
via the Gmail API, and writes a filters.xml backup for manual import.
"""

from __future__ import annotations

import csv
import html
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .state import mailporter_dir

TEMPLATE_HEADER = ["match_type", "value", "action", "folder", "forward_to"]

TEMPLATE = """match_type,value,action,folder,forward_to
# One row per Outlook rule. Columns:
#   match_type    from | to | subject | body | has_attachment | any
#   value         the search text (blank for has_attachment)
#   action        move | label | mark_read | star | delete | archive | forward | important | never_spam
#   folder        Gmail label name for move/label (may be blank for other actions)
#   forward_to    email address for the forward action
from,news@example.com,move,Newsletters,
from,@mybank.com,move,Finances,
subject,invoice,move,Bills,
body,"meeting confirmed",star,,
has_attachment,,star,,
to,receipts@example.com,label,Receipts,
"""

VALID_MATCH = {"from", "to", "subject", "body", "has_attachment", "any"}
VALID_ACTION = {"move", "label", "mark_read", "star", "delete", "archive",
                "forward", "important", "never_spam"}


@dataclass
class Rule:
    match_type: str
    value: str
    action: str
    folder: str = ""
    forward_to: str = ""
    source_line: int = 0


class RulesError(RuntimeError):
    pass


def parse_rules_csv(path: Path) -> list[Rule]:
    if not path.exists():
        raise RulesError(f"Rules file not found: {path}")

    rules: list[Rule] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rules = _parse_reader(csv.DictReader(fh), path.name)
    if not rules:
        raise RulesError(f"No rules found in {path}")
    return rules


def rules_from_text(text: str) -> list[Rule]:
    """Parse rules from a CSV string (the web editor / upload path)."""
    return _parse_reader(csv.DictReader(io.StringIO(text)), "<rules.csv>")


def _parse_reader(reader, source: str) -> list[Rule]:
    rules: list[Rule] = []
    if not reader.fieldnames or "match_type" not in reader.fieldnames:
        raise RulesError(
            f"{source} is missing the required header row: {TEMPLATE_HEADER}\n"
            "Run: mailporter template"
        )
    for lineno, row in enumerate(reader, start=2):
        match = (row.get("match_type") or "").strip().lower()
        action = (row.get("action") or "").strip().lower()
        if not match and not action:
            continue  # blank line / comment
        if match not in VALID_MATCH:
            raise RulesError(f"Line {lineno}: unknown match_type '{match}'")
        if action not in VALID_ACTION:
            raise RulesError(f"Line {lineno}: unknown action '{action}'")
        value = (row.get("value") or "").strip()
        if match == "has_attachment":
            value = ""
        elif match != "any" and not value:
            raise RulesError(f"Line {lineno}: missing 'value' for match_type '{match}'")
        if action in ("move", "label") and not (row.get("folder") or "").strip():
            raise RulesError(f"Line {lineno}: action '{action}' needs a 'folder'")
        if action == "forward" and not (row.get("forward_to") or "").strip():
            raise RulesError(f"Line {lineno}: action 'forward' needs a 'forward_to'")
        rules.append(Rule(
            match_type=match,
            value=value,
            action=action,
            folder=(row.get("folder") or "").strip(),
            forward_to=(row.get("forward_to") or "").strip(),
            source_line=lineno,
        ))
    return rules


def rows_to_rules(rows: list[dict[str, Any]]) -> list[Rule]:
    """Validate a list of editor rows into Rule objects (empty list allowed)."""
    rules: list[Rule] = []
    for lineno, row in enumerate(rows, start=2):
        match = (row.get("match_type") or "").strip().lower()
        action = (row.get("action") or "").strip().lower()
        if not match and not action:
            continue
        if match not in VALID_MATCH:
            raise RulesError(f"Row {lineno}: unknown match_type '{match}'")
        if action not in VALID_ACTION:
            raise RulesError(f"Row {lineno}: unknown action '{action}'")
        value = (row.get("value") or "").strip()
        if match == "has_attachment":
            value = ""
        elif match != "any" and not value:
            raise RulesError(f"Row {lineno}: missing 'value' for match_type '{match}'")
        if action in ("move", "label") and not (row.get("folder") or "").strip():
            raise RulesError(f"Row {lineno}: action '{action}' needs a 'folder'")
        if action == "forward" and not (row.get("forward_to") or "").strip():
            raise RulesError(f"Row {lineno}: action 'forward' needs a 'forward_to'")
        rules.append(Rule(
            match_type=match,
            value=value,
            action=action,
            folder=(row.get("folder") or "").strip(),
            forward_to=(row.get("forward_to") or "").strip(),
            source_line=lineno,
        ))
    return rules


def rules_to_csv(rules: list[Rule]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(TEMPLATE_HEADER)
    for rule in rules:
        writer.writerow([rule.match_type, rule.value, rule.action,
                         rule.folder, rule.forward_to])
    return buf.getvalue()


def rules_to_rows(rules: list[Rule]) -> list[dict[str, str]]:
    return [
        {"match_type": r.match_type, "value": r.value, "action": r.action,
         "folder": r.folder, "forward_to": r.forward_to}
        for r in rules
    ]


def default_rules_path() -> Path:
    return mailporter_dir() / "rules.csv"


def rule_to_criteria(rule: Rule) -> dict[str, Any]:
    m = rule.match_type
    if m == "from":
        return {"from": rule.value}
    if m == "to":
        return {"to": rule.value}
    if m == "subject":
        return {"subject": rule.value}
    if m == "body":
        return {"query": f'"{rule.value}"'}
    if m == "has_attachment":
        return {"hasAttachment": True}
    if m == "any":
        return {"query": rule.value}
    raise RulesError(f"Unhandled match_type: {m}")


def rule_to_action(rule: Rule, resolve_label: Callable[[str], str | None]) -> dict[str, Any]:
    a = rule.action
    if a == "move":
        label_id = resolve_label(rule.folder)
        action: dict[str, Any] = {"removeLabelIds": ["INBOX"]}
        if label_id:
            action["addLabelIds"] = [label_id]
        return action
    if a == "label":
        label_id = resolve_label(rule.folder)
        return {"addLabelIds": [label_id]} if label_id else {}
    if a == "mark_read":
        return {"removeLabelIds": ["UNREAD"]}
    if a == "star":
        return {"addLabelIds": ["STARRED"]}
    if a == "delete":
        return {"addLabelIds": ["TRASH"]}
    if a == "archive":
        return {"removeLabelIds": ["INBOX"]}
    if a == "forward":
        return {"forward": rule.forward_to}
    if a == "important":
        return {"addLabelIds": ["IMPORTANT"]}
    if a == "never_spam":
        return {"removeLabelIds": ["SPAM"]}
    raise RulesError(f"Unhandled action: {a}")


def build_filters_xml(rules: list[Rule]) -> str:
    """Render rules as a Gmail importable filters.xml (backup / manual path)."""
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<feed xmlns="http://www.w3.org/2005/Atom" '
             'xmlns:apps="http://schemas.google.com/apps/2006">']
    for rule in rules:
        criteria = rule_to_criteria(rule)
        xml_props: list[str] = []
        if "from" in criteria:
            xml_props.append(_prop("from", criteria["from"]))
        if "to" in criteria:
            xml_props.append(_prop("to", criteria["to"]))
        if "subject" in criteria:
            xml_props.append(_prop("subject", criteria["subject"]))
        if criteria.get("query"):
            xml_props.append(_prop("query", criteria["query"]))
        if criteria.get("hasAttachment"):
            xml_props.append(_prop("hasAttachment", "true"))

        if rule.action == "move":
            xml_props += [_prop("shouldArchive", "true")]
            if rule.folder:
                xml_props.append(_prop("label", rule.folder))
        elif rule.action == "label":
            if rule.folder:
                xml_props.append(_prop("label", rule.folder))
        elif rule.action == "mark_read":
            xml_props.append(_prop("shouldMarkAsRead", "true"))
        elif rule.action == "star":
            xml_props.append(_prop("shouldStar", "true"))
        elif rule.action == "delete":
            xml_props.append(_prop("shouldTrash", "true"))
        elif rule.action == "archive":
            xml_props.append(_prop("shouldArchive", "true"))
        elif rule.action == "forward":
            xml_props.append(_prop("forwardTo", rule.forward_to))
        elif rule.action == "never_spam":
            xml_props.append(_prop("shouldNeverSpam", "true"))
        elif rule.action == "important":
            xml_props.append(_prop("shouldImportant", "true"))

        parts.append("  <entry>")
        parts.append('    <category term="filter"></category>')
        parts.append("    <title>Mail Filter</title>")
        parts.append("    <content></content>")
        for p in xml_props:
            parts.append("    " + p)
        parts.append("  </entry>")
    parts.append("</feed>")
    return "\n".join(parts) + "\n"


def _prop(name: str, value: str) -> str:
    return f'<apps:property name="{name}" value="{html.escape(value, quote=True)}"/>'