"""Orchestrate a full Hotmail -> Gmail migration for one user pair."""

from __future__ import annotations

import re
import time
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .auth_google import GoogleAuth, GoogleAuthError
from .auth_ms import MsAuth, MsAuthError
from .config import Config
from .gmail_api import GmailClient
from .graph import GraphClient
from .mapping import label_ids_for, plan_folder, resolve_rule_folder
from .rules import (RulesError, build_filters_xml, parse_rules_csv,
                    rule_to_action, rule_to_criteria)
from .state import State

PROGRESS_EVERY = 25

ProgressFn = Callable[[dict[str, Any]], None]


def migrate(
    config: Config,
    hotmail_user: str,
    gmail_user: str,
    rules_path: str | None = None,
    do_contacts: bool = True,
    do_rules: bool = True,
    dry_run: bool = False,
    exclude_folders: list[str] | None = None,
    verbose: bool = False,
    progress: Optional[ProgressFn] = None,
    stop_event: Optional[threading.Event] = None,
) -> dict[str, Any]:
    state = State(hotmail_user, gmail_user)
    log = state.setup_logging(verbose)

    def emit(event: dict[str, Any]) -> None:
        event.setdefault("ts", datetime.now(timezone.utc).isoformat())
        if progress:
            progress(event)

    def stopped() -> bool:
        return bool(stop_event and stop_event.is_set())

    try:
        ms_token = MsAuth(config, hotmail_user, state, dry_run=dry_run).token()
    except MsAuthError as exc:
        log.error(str(exc))
        return {"ok": False, "error": str(exc)}

    try:
        creds = GoogleAuth(config, gmail_user, state, dry_run=dry_run).credentials()
    except GoogleAuthError as exc:
        log.error(str(exc))
        return {"ok": False, "error": str(exc)}

    gmail = GmailClient(creds, log)
    graph = GraphClient(ms_token, log)

    gmail.refresh_label_map()
    emit({"type": "phase", "phase": "inventory"})

    exclude = [re.compile(p, re.IGNORECASE) for p in (exclude_folders or [])]

    folders = graph.mail_folders()
    plans = []
    for folder in folders:
        plan = plan_folder(folder)
        if plan.skip:
            log.info(f"skip folder: {folder.get('path', folder.get('name'))}")
            continue
        name = " / ".join(folder.get("path", [folder.get("name")]))
        if any(rx.search(name) or rx.search(folder.get("name") or "") for rx in exclude):
            log.info(f"excluded folder: {name}")
            continue
        plans.append((plan, name))

    report: dict[str, Any] = {
        "hotmail_user": hotmail_user,
        "gmail_user": gmail_user,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "labels_created": [],
        "folders": {},
        "contacts": {"added": 0, "skipped": 0},
        "filters": {"created": 0, "xml_path": None},
        "errors": [],
        "stopped": False,
    }

    # Create labels first so imports can reference them.
    if not dry_run:
        for plan, _name in plans:
            if plan.system or plan.skip:
                continue
            label_id = gmail.ensure_label(plan.label_name)
            if label_id not in report["labels_created"]:
                report["labels_created"].append(plan.label_name)
            plan.label_id = label_id

    imported, legacy = state.load_imported()
    total_folders = len(plans)
    log.info(f"Migrating {total_folders} folders from {hotmail_user} -> {gmail_user}")
    emit({"type": "phase", "phase": "mail", "total_folders": total_folders})

    for idx, (plan, name) in enumerate(plans, start=1):
        folder_report = {"source_total": 0, "migrated": 0, "skipped_dup": 0,
                         "unread": 0, "errors": 0}
        summaries = list(graph.messages_in_folder(plan.folder["id"]))
        folder_report["source_total"] = len(summaries)
        total = len(summaries)
        log.info(f"[{idx}/{total_folders}] {name} ({total} messages)")
        report["folders"][name] = folder_report
        emit({"type": "folder_start", "folder": name, "index": idx,
              "total_folders": total_folders, "total": total})

        for pos, msg in enumerate(summaries, start=1):
            if stopped():
                log.info("Stop requested; halting mail import")
                report["stopped"] = True
                break
            # Keyed by folder id + message id so the same message legitimately
            # present in two folders is imported into both, while still being
            # resume-safe. Legacy caches (pre-scoping) keyed on the bare
            # internetMessageId are honored so in-flight runs don't re-import.
            key = f"{plan.folder['id']}:{msg['id']}"
            legacy_key = msg.get("internetMessageId")
            if key in imported or (legacy_key and legacy_key in legacy):
                folder_report["skipped_dup"] += 1
                continue
            is_read = bool(msg.get("isRead"))
            if not is_read:
                folder_report["unread"] += 1
            if dry_run:
                continue
            try:
                raw = graph.download_rfc822(msg["id"])
                label_ids = label_ids_for(plan, is_read)
                gmail_id = gmail.import_message(raw, label_ids)
                state.mark_imported(key, name, gmail_id)
                imported[key] = {}
                folder_report["migrated"] += 1
            except Exception as exc:  # noqa: BLE001 - keep going per message
                folder_report["errors"] += 1
                report["errors"].append(f"{name}: {msg['id']}: {exc}")
                log.error(f"  failed {msg['id']}: {exc}")
            if pos % PROGRESS_EVERY == 0 or pos == total:
                emit({"type": "folder_progress", "folder": name, "done": pos,
                      "total": total, "migrated": folder_report["migrated"]})
            if not dry_run:
                time.sleep(0.05)
        emit({"type": "folder_done", "folder": name, "report": folder_report})
        if report["stopped"]:
            break

    if not report["stopped"]:
        if do_contacts:
            _migrate_contacts(graph, gmail, state, log, dry_run, report, emit)
        if do_rules and rules_path:
            _migrate_rules(rules_path, gmail, state, log, dry_run, report, emit)

    state.save_report(report)
    emit({"type": "done", "report": report})
    log.info(f"Done. Report: {state.report_file}")
    return report


def _migrate_contacts(graph, gmail, state, log, dry_run, report, emit) -> None:
    emit({"type": "phase", "phase": "contacts"})
    existing = state.load_contacts()
    added = skipped = 0
    for contact in graph.contacts():
        emails = GraphClient.contact_emails(contact)
        if not emails:
            skipped += 1
            continue
        primary = emails[0]
        if primary in existing:
            skipped += 1
            continue
        added += 1
        if dry_run:
            continue
        person = GmailClient.build_person(
            display_name=contact.get("displayName") or "",
            given=contact.get("givenName") or "",
            surname=contact.get("surname") or "",
            emails=emails,
            phones=[p.get("number", "") for p in contact.get("phones", []) if p.get("number")],
            company=contact.get("companyName") or "",
            job_title=contact.get("jobTitle") or "",
            birthday=contact.get("birthday") or "",
            notes=contact.get("personalNotes") or "",
        )
        try:
            person_id = gmail.create_contact(person)
            state.mark_contact(primary, contact.get("displayName") or "", person_id)
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"contact {primary}: {exc}")
            log.error(f"  contact {primary}: {exc}")
        emit({"type": "contacts_progress", "added": added, "skipped": skipped})
    report["contacts"] = {"added": added, "skipped": skipped}
    log.info(f"Contacts: {added} to add, {skipped} skipped")


def _migrate_rules(rules_path, gmail, state, log, dry_run, report, emit) -> None:
    emit({"type": "phase", "phase": "rules"})
    path = Path(rules_path)
    try:
        rules = parse_rules_csv(path)
    except RulesError as exc:
        report["errors"].append(f"rules: {exc}")
        log.error(str(exc))
        return

    planned = len(rules)
    if dry_run:
        report["filters"]["created"] = planned
        log.info(f"Rules: {planned} filters planned (dry run, nothing written)")
        return

    xml = build_filters_xml(rules)
    state.filters_file.write_text(xml, encoding="utf-8")
    report["filters"]["xml_path"] = str(state.filters_file)
    log.info(f"Wrote filter backup: {state.filters_file}")

    def resolve_label(name: str):
        sys_id = resolve_rule_folder(name)
        if sys_id:
            return sys_id
        return gmail.ensure_label(name)

    created = 0
    for rule in rules:
        try:
            action = rule_to_action(rule, resolve_label)
            if action:
                gmail.create_filter(rule_to_criteria(rule), action)
                created += 1
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"filter line {rule.source_line}: {exc}")
            log.error(f"  filter line {rule.source_line}: {exc}")
    report["filters"]["created"] = created
    emit({"type": "rules_done", "created": created})
    log.info(f"Filters created: {created} (backup XML: {state.filters_file})")