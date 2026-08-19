"""Command-line entry point for mailporter."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, config_path, load_config
from .migrate import migrate
from .state import State
from .rules import TEMPLATE


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mailporter",
        description="Migrate a Hotmail/Outlook.com mailbox to Gmail: "
                    "folders -> labels, mail, contacts, rules -> filters.",
    )
    parser.add_argument("--version", action="version", version=f"mailporter {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    m = sub.add_parser("migrate", help="run the migration for one user pair")
    m.add_argument("--hotmail", required=True, help="source Hotmail/Outlook.com address")
    m.add_argument("--gmail", required=True, help="destination Gmail address")
    m.add_argument("--rules", help="path to rules.csv (converted to Gmail filters)")
    m.add_argument("--no-contacts", action="store_true", help="skip contact migration")
    m.add_argument("--no-rules", action="store_true", help="skip rules/filter migration")
    m.add_argument("--exclude-folder", action="append", default=[],
                   help="regex of folder names to skip (repeatable)")
    m.add_argument("--dry-run", action="store_true",
                   help="plan only: no writes, no interactive sign-in")
    m.add_argument("--verbose", action="store_true", help="verbose logging")
    m.set_defaults(func=cmd_migrate)

    t = sub.add_parser("template", help="write a blank rules.csv to fill in")
    t.add_argument("--output", default="rules.csv", help="output path (default: ./rules.csv)")
    t.set_defaults(func=cmd_template)

    s = sub.add_parser("status", help="show the saved report for a user pair")
    s.add_argument("--hotmail", required=True)
    s.add_argument("--gmail", required=True)
    s.set_defaults(func=cmd_status)

    w = sub.add_parser("web", help="launch the local web UI")
    w.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    w.add_argument("--port", type=int, default=8080, help="bind port (default: 8080)")
    w.add_argument("--no-browser", action="store_true", help="don't auto-open a browser")
    w.set_defaults(func=cmd_web)
    return parser


def cmd_template(args: argparse.Namespace) -> int:
    out = Path(args.output)
    if out.exists():
        print(f"Refusing to overwrite existing file: {out}")
        return 1
    out.write_text(TEMPLATE, encoding="utf-8")
    print(f"Wrote rules template to {out}")
    print("Fill in one row per Outlook rule (see comments inside), then run:")
    print(f"  mailporter migrate --hotmail ... --gmail ... --rules {out}")
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    report = migrate(
        config=config,
        hotmail_user=args.hotmail,
        gmail_user=args.gmail,
        rules_path=args.rules,
        do_contacts=not args.no_contacts,
        do_rules=not args.no_rules,
        dry_run=args.dry_run,
        exclude_folders=args.exclude_folder,
        verbose=args.verbose,
    )
    print_report(report)
    return 0 if report.get("ok", True) else 1


def cmd_web(args: argparse.Namespace) -> int:
    try:
        from .web import run
    except ImportError:
        print("error: the web UI needs extra dependencies. Install them with:",
              file=sys.stderr)
        print("  pip install 'mailporter[web]'", file=sys.stderr)
        return 1
    run(host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = State(args.hotmail, args.gmail)
    report = state.load_report()
    if not report:
        print(f"No saved report for {args.hotmail} -> {args.gmail} "
              f"({state.report_file})")
        return 1
    print_report(report)
    return 0


def print_report(r: dict) -> None:
    if r.get("error"):
        print(f"error: {r['error']}")
        return
    print()
    print(f"{r.get('hotmail_user')} -> {r.get('gmail_user')}"
          + ("   [DRY RUN]" if r.get("dry_run") else ""))
    total_migrated = total_dups = total_errors = 0
    for name, fr in r.get("folders", {}).items():
        total_migrated += fr["migrated"]
        total_dups += fr["skipped_dup"]
        total_errors += fr["errors"]
        print(f"  {name}: {fr['migrated']} migrated, {fr['skipped_dup']} already-done")
    print(f"  labels created: {', '.join(r.get('labels_created', [])) or '(none)'}")
    contacts = r.get("contacts", {})
    print(f"  contacts: {contacts.get('added', 0)} added, {contacts.get('skipped', 0)} skipped")
    filters = r.get("filters", {})
    print(f"  filters: {filters.get('created', 0)} created"
          + (f"  (backup: {filters.get('xml_path')})" if filters.get("xml_path") else ""))
    if r.get("errors"):
        print(f"  errors: {len(r['errors'])} (see log for details)")
    if r.get("dry_run"):
        print("\nThis was a dry run - nothing was written.")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())