"""FastAPI web UI for mailporter.

Runs on 127.0.0.1 only. All state-changing requests must send the CSRF token
(via the X-CSRF-Token header or the page-embedded token), so a page that can be
opened in a browser cannot trigger migrations or credential changes from another
site.

Google's loopback OAuth needs an exact redirect_uri; installed-app clients
register "http://localhost", so we complete the exchange on the root path (the
same URI run_local_server uses).
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from ..auth_google import GoogleAuth, GoogleAuthError, list_g_users
from ..auth_ms import MsAuth, MsAuthError, list_ms_users
from ..config import Config, ConfigError, config_path, load_config
from ..graph import GraphClient
from ..rules import (
    RulesError,
    default_rules_path,
    parse_rules_csv,
    rules_to_csv,
    rules_to_rows,
    rows_to_rules,
)
from ..state import TokenDirs, mailporter_dir
from .jobs import JobManager

WEB_DIR = Path(__file__).resolve().parent

DEFAULT_MS_SCOPES = [
    "https://graph.microsoft.com/Mail.Read",
    "https://graph.microsoft.com/Contacts.Read",
    "offline_access",
]
DEFAULT_G_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.labels",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/contacts",
]

app = FastAPI(title="mailporter", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(WEB_DIR / "templates"))
app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

# Server context (populated in run()).
app.state.csrf = secrets.token_urlsafe(24)
app.state.jobs = JobManager()
app.state.google_states: dict[str, dict[str, Any]] = {}
app.state.ms_flows: dict[str, dict[str, Any]] = {}
app.state.redirect_uri = "http://localhost:8080/"
app.state.web_secret_file: Path | None = None


def csrf_token() -> str:
    return app.state.csrf


templates.env.globals["csrf"] = csrf_token


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _load_config() -> Config | None:
    try:
        return load_config()
    except ConfigError:
        return None


def require_config() -> Config:
    config = _load_config()
    if config is None:
        raise HTTPException(400, "No API credentials configured yet. Fill them in on the Settings page.")
    return config


def verify_csrf(request: Request) -> None:
    token = request.headers.get("X-CSRF-Token", "")
    if not secrets.compare_digest(token, app.state.csrf):
        raise HTTPException(403, "Invalid CSRF token")


# --------------------------------------------------------------------------
# pages
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    qp = request.query_params
    if "code" in qp and "state" in qp:
        return _complete_google_auth(qp["code"], qp["state"])
    return templates.TemplateResponse(
        request, "dashboard.html", {"page": "dashboard"}
    )


@app.get("/oauth2callback")
def oauth2callback(code: str = Query(...), state: str = Query(...)):
    return _complete_google_auth(code, state)


@app.get("/migrate", response_class=HTMLResponse)
def migrate_page(request: Request):
    return templates.TemplateResponse(request, "migrate.html", {"page": "migrate"})


@app.get("/rules", response_class=HTMLResponse)
def rules_page(request: Request):
    return templates.TemplateResponse(request, "rules.html", {"page": "rules"})


@app.get("/history", response_class=HTMLResponse)
def history_page(request: Request):
    return templates.TemplateResponse(request, "history.html", {"page": "history"})


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    return templates.TemplateResponse(request, "settings.html", {"page": "settings"})


@app.get("/progress/{job_id}", response_class=HTMLResponse)
def progress_page(request: Request, job_id: str):
    if app.state.jobs.get(job_id) is None:
        return RedirectResponse("/")
    return templates.TemplateResponse(
        request, "progress.html", {"page": "progress", "job_id": job_id}
    )


# --------------------------------------------------------------------------
# connections / auth
# --------------------------------------------------------------------------
@app.get("/api/connections")
def api_connections():
    td = TokenDirs()
    config = _load_config()
    return {
        "config_ok": config is not None,
        "microsoft": list_ms_users(td.ms_tokens_dir),
        "google": list_g_users(td.g_tokens_dir),
        "active_job": app.state.jobs.active(),
    }


@app.post("/api/msauth/start")
def msauth_start(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    config = require_config()
    payload = payload or {}
    user = (payload.get("user") or "").strip().lower()
    if not user or "@" not in user:
        raise HTTPException(400, "Enter your Hotmail/Outlook email address")
    auth = MsAuth(config, user, TokenDirs())
    if auth.has_token():
        return {"id": None, "user": user, "already": True}
    flow = auth.initiate_device_flow()
    item_id = secrets.token_urlsafe(16)
    app.state.ms_flows[item_id] = {
        "auth": auth,
        "flow": flow,
        "status": "pending",
        "error": None,
    }
    threading.Thread(
        target=_poll_ms_flow, args=(item_id,), daemon=True
    ).start()
    return {
        "id": item_id,
        "user": user,
        "already": False,
        "user_code": flow["user_code"],
        "verification_uri": flow.get("verification_uri", "https://microsoft.com/devicelogin"),
        "message": flow.get("message", ""),
    }


def _poll_ms_flow(item_id: str) -> None:
    entry = app.state.ms_flows.get(item_id)
    if not entry:
        return
    try:
        token = entry["auth"].acquire_device_flow(entry["flow"])
        entry["status"] = "done"
        try:
            me = GraphClient(token, None).me()
            entry["user"] = me.get("userPrincipalName") or me.get("mail") or entry["auth"].user
        except Exception:  # noqa: BLE001
            entry["user"] = entry["auth"].user
    except MsAuthError as exc:
        entry["status"] = "error"
        entry["error"] = str(exc)


@app.get("/api/msauth/status")
def msauth_status(id: str = Query(...)):
    entry = app.state.ms_flows.get(id)
    if not entry:
        raise HTTPException(404, "Unknown sign-in")
    return {
        "status": entry["status"],
        "error": entry.get("error"),
        "user": entry.get("user"),
    }


@app.post("/api/msauth/revoke")
def msauth_revoke(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    config = require_config()
    user = ((payload or {}).get("user") or "").strip()
    MsAuth(config, user, TokenDirs()).revoke()
    return {"ok": True}


@app.get("/api/gauth/start")
def gauth_start(user: str = Query(...), next: str = Query("/")):
    config = require_config()
    user = user.strip().lower()
    if not user or "@" not in user:
        raise HTTPException(400, "Enter your Gmail email address")
    st = secrets.token_urlsafe(24)
    redirect_uri = app.state.redirect_uri
    auth = GoogleAuth(config, user, TokenDirs())
    try:
        url = auth.authorization_url(st, redirect_uri)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Could not start Google sign-in: {exc}") from exc
    app.state.google_states[st] = {
        "user": user,
        "redirect_uri": redirect_uri,
        "next": next,
        "expires": time.time() + 600,
    }
    return RedirectResponse(url)


def _complete_google_auth(code: str, state: str):
    entry = app.state.google_states.pop(state, None)
    if not entry or entry["expires"] < time.time():
        raise HTTPException(400, "Google sign-in expired; try again")
    config = require_config()
    try:
        GoogleAuth(config, entry["user"], TokenDirs()).exchange_code(
            code, entry["redirect_uri"]
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Google sign-in failed: {exc}") from exc
    return RedirectResponse(entry.get("next") or "/")


@app.post("/api/gauth/revoke")
def gauth_revoke(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    config = require_config()
    user = ((payload or {}).get("user") or "").strip()
    GoogleAuth(config, user, TokenDirs()).revoke()
    return {"ok": True}


# --------------------------------------------------------------------------
# migration jobs
# --------------------------------------------------------------------------
class MigrateRequest(BaseModel):
    hotmail: str
    gmail: str
    use_rules: bool = False
    do_contacts: bool = True
    exclude: str = ""


@app.post("/api/migrate/create")
def migrate_create(request: Request, req: MigrateRequest):
    verify_csrf(request)
    config = require_config()
    hotmail = req.hotmail.strip().lower()
    gmail = req.gmail.strip().lower()
    if not hotmail or "@" not in hotmail:
        raise HTTPException(400, "Pick a Hotmail/Outlook account")
    if not gmail or "@" not in gmail:
        raise HTTPException(400, "Pick a Gmail account")
    if hotmail == gmail:
        raise HTTPException(400, "Source and destination must differ")
    td = TokenDirs()
    if not MsAuth(config, hotmail, td).has_token():
        raise HTTPException(400, f"Microsoft sign-in required for {hotmail}")
    if not GoogleAuth(config, gmail, td).has_token():
        raise HTTPException(400, f"Google sign-in required for {gmail}")
    rules_path: str | None = None
    if req.use_rules:
        path = default_rules_path()
        if not path.exists():
            raise HTTPException(400, "rules.csv doesn't exist yet — create some rules first")
        rules_path = str(path)
    exclude = [p.strip() for p in req.exclude.split(",") if p.strip()]
    try:
        job = app.state.jobs.create(
            config,
            hotmail,
            gmail,
            rules_path=rules_path,
            do_contacts=req.do_contacts,
            do_rules=req.use_rules,
            exclude_folders=exclude,
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"job_id": job.id}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Unknown job")
    return job.snapshot()


@app.post("/api/jobs/{job_id}/stop")
def job_stop(request: Request, job_id: str):
    verify_csrf(request)
    job = app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Unknown job")
    job.stop.set()
    return {"ok": True}


# --------------------------------------------------------------------------
# rules editor
# --------------------------------------------------------------------------
@app.get("/api/rules")
def api_rules():
    path = default_rules_path()
    if not path.exists():
        return {"path": str(path), "exists": False, "rules": []}
    try:
        rules = parse_rules_csv(path)
        return {"path": str(path), "exists": True, "rules": rules_to_rows(rules)}
    except RulesError as exc:
        return {"path": str(path), "exists": True, "rules": [], "error": str(exc)}


@app.post("/api/rules/save")
def rules_save(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    rows = (payload or {}).get("rows") or []
    try:
        rules = rows_to_rules(rows)
    except RulesError as exc:
        raise HTTPException(400, str(exc)) from exc
    path = default_rules_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rules_to_csv(rules), encoding="utf-8")
    return {"ok": True, "path": str(path), "count": len(rules)}


@app.post("/api/rules/upload")
def rules_upload(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    from ..rules import rules_from_text

    content = (payload or {}).get("content", "")
    try:
        rules = rules_from_text(content)
    except RulesError as exc:
        raise HTTPException(400, str(exc)) from exc
    path = default_rules_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rules_to_csv(rules), encoding="utf-8")
    return {"ok": True, "path": str(path), "count": len(rules)}


@app.get("/api/rules/download")
def rules_download():
    path = default_rules_path()
    if not path.exists():
        raise HTTPException(404, "rules.csv doesn't exist yet")
    return PlainTextResponse(
        path.read_text(encoding="utf-8"),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=rules.csv"},
    )


# --------------------------------------------------------------------------
# history
# --------------------------------------------------------------------------
@app.get("/api/history")
def api_history():
    base = mailporter_dir() / "pairs"
    items = []
    if base.exists():
        for pair_dir in sorted(base.iterdir()):
            report_file = pair_dir / "report.json"
            if not report_file.exists():
                continue
            try:
                report = json.loads(report_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            hotmail = report.get("hotmail_user") or ""
            gmail = report.get("gmail_user") or ""
            folders = report.get("folders") or {}
            items.append({
                "hotmail": hotmail,
                "gmail": gmail,
                "run_at": report.get("run_at", ""),
                "dry_run": bool(report.get("dry_run")),
                "folders": len(folders),
                "migrated": sum(f.get("migrated", 0) for f in folders.values()),
                "contacts_added": (report.get("contacts") or {}).get("added", 0),
                "filters_created": (report.get("filters") or {}).get("created", 0),
                "errors": len(report.get("errors") or []),
                "stopped": bool(report.get("stopped")),
            })
    items.sort(key=lambda r: r["run_at"], reverse=True)
    return {"history": items[:50]}


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
@app.get("/api/settings")
def api_settings():
    config = _load_config()
    if config is None:
        return {"exists": False}
    return {
        "exists": True,
        "ms_client_id": config.ms_client_id,
        "ms_authority": config.ms_authority,
        "g_client_id": config.g_client_id,
        "g_client_secret": _mask(config.g_client_secret),
    }


def _mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "*" * max(8, len(value) - 8) + value[-4:]


@app.post("/api/settings/save")
def settings_save(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    existing = _load_config()
    payload = payload or {}
    ms = payload.get("microsoft") or {}
    g = payload.get("google") or {}
    ms_client_id = (ms.get("client_id") or "").strip()
    ms_authority = (ms.get("authority") or "").strip() or (
        existing.ms_authority if existing else "https://login.microsoftonline.com/consumers/"
    )
    g_client_id = (g.get("client_id") or "").strip()
    g_client_secret = (g.get("client_secret") or "").strip()
    if not g_client_secret and existing is not None:
        g_client_secret = existing.g_client_secret
    if not ms_client_id and existing is not None:
        ms_client_id = existing.ms_client_id
    if not g_client_id and existing is not None:
        g_client_id = existing.g_client_id
    if not ms_client_id or not g_client_id or not g_client_secret:
        raise HTTPException(400, "All fields are required (client ids and the Google secret)")
    data = {
        "microsoft": {
            "client_id": ms_client_id,
            "authority": ms_authority,
            "scopes": DEFAULT_MS_SCOPES,
        },
        "google": {
            "client_id": g_client_id,
            "client_secret": g_client_secret,
            "scopes": DEFAULT_G_SCOPES,
        },
    }
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return {"ok": True}


@app.post("/api/settings/test")
def settings_test(request: Request, payload: dict[str, Any] | None = None):
    verify_csrf(request)
    config = require_config()
    side = ((payload or {}).get("side") or "").strip().lower()
    if side == "microsoft":
        try:
            flow = MsAuth(config, "probe@example.com", TokenDirs()).initiate_device_flow()
            return {"ok": True, "detail": "Device code obtained — Microsoft accepted the client id"}
        except MsAuthError as exc:
            raise HTTPException(400, str(exc)) from exc
    if side == "google":
        try:
            GoogleAuth(config, "probe@example.com", TokenDirs()).authorization_url(
                "x", "http://localhost/"
            )
            return {"ok": True, "detail": "Google client credentials look valid"}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
    raise HTTPException(400, "Unknown side")


# --------------------------------------------------------------------------
# launch
# --------------------------------------------------------------------------
def run(host: str, port: int, open_browser: bool = True) -> None:
    import threading as _t
    import webbrowser

    app.state.redirect_uri = f"http://localhost:{port}/"
    web_secret = mailporter_dir() / "web_secret"
    app.state.web_secret_file = web_secret
    web_secret.parent.mkdir(parents=True, exist_ok=True)
    if not web_secret.exists():
        web_secret.write_text(app.state.csrf, encoding="utf-8")
        try:
            web_secret.chmod(0o600)
        except OSError:
            pass

    import uvicorn

    if open_browser:
        url = f"http://localhost:{port}/"
        _t.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f" * mailporter web UI at http://localhost:{port}/")
    print(" * Press Ctrl+C to stop")
    uvicorn.run(app, host=host, port=port, log_level="info")