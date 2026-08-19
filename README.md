# mailporter

Migrates a **Hotmail / Outlook.com** mailbox into a **Gmail** account:
folders become labels, every message is copied (with original dates and read/unread state),
contacts are imported, and your Outlook inbox rules are converted into Gmail filters.

Comes with both a **CLI** and a **local web UI** (`mailporter web`) — the web UI gives you a
dashboard to connect accounts, a wizard to start migrations, live progress, a rules editor,
and history, all running on `http://localhost:8080` (no network exposure).

Works for personal `@hotmail.com`, `@outlook.com`, and `@live.com` accounts.
Free, open source, no per-mailbox fees. Runs on macOS and Linux.

## Why a CLI? (the 2026 reality)

- Microsoft **removed Basic auth / app passwords** for personal Outlook.com accounts, and their
  IMAP service is unreliable for OAuth right now. The only supported read path is the
  **Microsoft Graph API**.
- Gmail's built-in "Import mail and contacts" cannot transfer folders or rules, and it can no
  longer connect to Outlook at all.
- So this tool talks to the **Graph API** (source) and the **Gmail + People API** (destination).
  You sign in once per account; afterwards the tool only needs the two email addresses.

## What gets migrated

| Hotmail/Outlook | Gmail | Notes |
|---|---|---|
| Mail folders | **Labels** | Nested folders become `Parent/Child` labels |
| Inbox | Inbox | read/unread preserved |
| Sent Items | Sent Mail | |
| Junk Email | *(skipped)* | nobody wants old spam |
| Deleted Items | *(skipped)* | |
| Drafts | *(skipped)* | |
| Contacts | Google Contacts | added to "My Contacts", deduped by email |
| Inbox rules | **Filters** | entered once in `rules.csv` (Hotmail exposes no rules API) |

Mail is imported with **original dates preserved** and **read/unread state preserved**, and the
run is **resume-safe**: an interrupted migration continues where it left off instead of
duplicating mail.

## Requirements

- Python 3.9+ on macOS or Linux
- The Hotmail account owner (for the one-time Microsoft sign-in)
- The Gmail account owner (for the one-time Google sign-in)

## Install

```bash
git clone <your-repo-url> mailporter
cd mailporter
python3 -m venv .venv
.venv/bin/pip install ".[web]"
.venv/bin/mailporter --version
```

(`pipx install .` also works if you use pipx. Omit the `[web]` extra if you only want the CLI.)

## Setup: register your own apps (~3 minutes, one time)

Because this is a public repo, **no client IDs are bundled**. Create your own — they are free.

### 1. Microsoft app (source access)

1. Go to https://entra.microsoft.com → **App registrations** → **New registration**.
2. Name it `mailporter`. For *Supported account types* choose
   **"Personal Microsoft accounts only"**. No redirect URI needed. Register.
3. Under **Authentication**:
   - Enable **Allow public client flows** (set "Enable the following mobile and desktop flows" to **Yes**).
4. Under **API permissions → Add a permission → Microsoft Graph → Delegated permissions**:
   - `Mail.Read`
   - `Contacts.Read`
   - `offline_access` (in the "OpenID permissions" tab)
5. Copy the **Application (client) ID**.

### 2. Google app (destination access)

1. Go to https://console.cloud.google.com → create or pick a project.
2. **APIs & Services → Library**: enable the **Gmail API** and the **People API**.
3. **APIs & Services → OAuth consent screen**: External, fill the app name and your email
   (an "unverified app" warning is fine for personal use).
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Desktop app**.
   - Download the JSON and note the **Client ID** and **Client secret** (or create a key later).

### 3. Write the config

```bash
mkdir -p ~/.mailporter
cp config.example.json ~/.mailporter/config.json
# edit ~/.mailporter/config.json and paste your three values
chmod 600 ~/.mailporter/config.json
```

Config file layout:

```json
{
  "microsoft": {
    "client_id": "<your Microsoft application (client) ID>",
    "authority": "https://login.microsoftonline.com/consumers",
    "scopes": ["https://graph.microsoft.com/Mail.Read",
               "https://graph.microsoft.com/Contacts.Read",
               "offline_access"]
  },
  "google": {
    "client_id": "<your Google OAuth client ID>",
    "client_secret": "<your Google OAuth client secret>",
    "scopes": ["https://www.googleapis.com/auth/gmail.modify",
               "https://www.googleapis.com/auth/gmail.labels",
               "https://www.googleapis.com/auth/gmail.settings.basic",
               "https://www.googleapis.com/auth/contacts"]
  }
}
```

## Usage

### 1. Generate the rules template (only if you have rules)

```bash
mailporter template --output rules.csv
```

Open `rules.csv`, copy each rule from **Outlook.com → Settings → Mail → Rules → Inbox rules**
into a row (one rule per row):

| match_type | value | action | folder | forward_to |
|---|---|---|---|---|
| `from` | `news@example.com` | `move` | `Newsletters` | |
| `from` | `@mybank.com` | `move` | `Finances` | |
| `subject` | `invoice` | `move` | `Bills` | |
| `body` | `meeting confirmed` | `star` | | |
| `has_attachment` | | `star` | | |
| `to` | `receipts@example.com` | `label` | `Receipts` | |
| `from` | `boss@corp.com` | `forward` | | `boss@newcorp.com` |

- **match_type**: `from`, `to`, `subject`, `body`, `has_attachment`, or `any` (raw Gmail query).
- **action**: `move` (apply label + skip inbox = the Gmail equivalent of "move to folder"),
  `label`, `mark_read`, `star`, `delete`, `archive`, `forward`, `important`, `never_spam`.
- Lines starting with `#` are comments.

### 2. Run the migration

```bash
mailporter migrate --hotmail user@hotmail.com --gmail target@gmail.com --rules rules.csv
```

The first time, you'll be asked to authorize twice:

1. **Microsoft**: open https://microsoft.com/devicelogin, enter the printed code, sign in as the
   Hotmail user, approve.
2. **Google**: a browser window opens — sign in as the Gmail user, approve.

Tokens are cached in `~/.mailporter/` — **after the first run you only need the two email
addresses**, no passwords.

### Options

```
mailporter migrate --hotmail USER --gmail USER
                   [--rules rules.csv]     # convert rules to filters
                   [--no-contacts]         # skip contact import
                   [--no-rules]            # skip rules/filters
                   [--exclude-folder REGEX] # skip matching folders (repeatable)
                   [--dry-run]             # plan only, writes nothing
                   [--verbose]
mailporter template [--output rules.csv]
mailporter status --hotmail USER --gmail USER   # last run's report
mailporter web [--port 8080] [--no-browser]     # local web UI
```

Run `mailporter migrate ... --dry-run` first to see the plan without touching anything.

## Web UI

```bash
mailporter web          # opens http://localhost:8080
```

The UI runs on `127.0.0.1` only — it is not exposed to your network. It covers the whole
workflow:

- **Dashboard** — connect accounts: sign in to Microsoft (enter the device code shown on the
  page) and Google (your browser redirects back), and remove connections.
- **Migrate** — pick source and destination, toggle contacts/rules, exclude folders by name,
  and start a migration.
- **Progress** — live per-folder bars, contact/rule counters, and a "stop after current message"
  button. One migration runs at a time.
- **Rules** — a table editor for `rules.csv` with validation, CSV upload, and download.
- **History** — last 50 migration reports with per-folder totals and errors.
- **Settings** — enter and test the Microsoft + Google credentials (the same
  `~/.mailporter/config.json` the CLI uses).

All state-changing requests carry a per-install CSRF token, so a page opened from a browser
cannot trigger sign-ins or migrations from another site.

### Where things live

```
~/.mailporter/
  config.json            your credentials (never committed)
  web_secret             CSRF token for the web UI (chmod 600)
  ms_tokens/<user>.json  Microsoft refresh tokens (chmod 600)
  g_tokens/<user>.json   Google refresh tokens (chmod 600)
  pairs/<hotmail>__<gmail>/
    imported.jsonl       resume cache (Message-IDs already imported)
    contacts.jsonl       contacts already imported
    filters.xml          filter backup (importable in Gmail Settings)
    report.json          last run's summary
  logs/<pair>.log        full debug log
```

## Limitations

- **Rules cannot be read from Hotmail** — no API exposes them, so they must be entered into
  `rules.csv` once. Everything else is automatic.
- Some Outlook rule features have no Gmail equivalent (message *importance*, "stop processing
  more rules", and some exceptions). These are best-effort — check your filters after import.
- Gmail filters only act on **new** incoming mail. Your already-imported mail sits in its label,
  so nothing is re-filed.
- Outlook *categories* (colored tags) are not migrated.
- Re-runs are safe (idempotent) but new mail is only imported the next time you run `migrate`.

## Security

- No credentials are stored in this repository. `config.json`, tokens, caches, and logs live
  only under `~/.mailporter/`.
- Microsoft device-code + Google OAuth mean you never type or share passwords.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Config is missing real values for...` | Fill in `~/.mailporter/config.json` (see setup). |
| Microsoft sign-in flow fails | Confirm the app has **public client flows** enabled and `offline_access` scope. |
| Google says "app is unverified" | Expected for a personal app — click *Advanced → Continue*. |
| `forward` filter fails | Gmail requires the forwarding address to be verified first (Settings → Accounts → Forwarding). |
| A message fails to import | It's logged and skipped; re-running the migration retries it. |
| Rate-limit errors | Built-in backoff; run with `--verbose` to watch it. |

## License

MIT — see [LICENSE](LICENSE).