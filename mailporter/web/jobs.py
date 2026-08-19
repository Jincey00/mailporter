"""Background migration jobs for the web UI.

A single migration can run at a time. Each job runs migrate() in a worker
thread; progress events are appended to an in-memory ring buffer that the
frontend polls via GET /api/jobs/{id}.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from ..config import Config


class Job:
    def __init__(
        self,
        job_id: str,
        hotmail: str,
        gmail: str,
        rules_path: str | None = None,
        do_contacts: bool = True,
        do_rules: bool = True,
        exclude_folders: list[str] | None = None,
    ):
        self.id = job_id
        self.hotmail = hotmail
        self.gmail = gmail
        self.rules_path = rules_path
        self.do_contacts = do_contacts
        self.do_rules = do_rules
        self.exclude_folders = exclude_folders or []
        self.state = "running"  # running -> done
        self.events: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.started_at = time.time()

    def add_event(self, event: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(event)
            if len(self.events) > 10000:
                del self.events[: len(self.events) - 10000]

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "hotmail": self.hotmail,
                "gmail": self.gmail,
                "state": self.state,
                "rules_path": self.rules_path,
                "do_contacts": self.do_contacts,
                "do_rules": self.do_rules,
                "exclude_folders": self.exclude_folders,
                "started_at": self.started_at,
                "events": list(self.events),
            }


class JobManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def active(self) -> bool:
        with self.lock:
            return any(j.state == "running" for j in self.jobs.values())

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def create(
        self,
        config: Config,
        hotmail: str,
        gmail: str,
        rules_path: str | None = None,
        do_contacts: bool = True,
        do_rules: bool = True,
        exclude_folders: list[str] | None = None,
    ) -> Job:
        if self.active():
            raise RuntimeError("A migration is already running")
        job = Job(
            uuid.uuid4().hex[:12],
            hotmail,
            gmail,
            rules_path,
            do_contacts,
            do_rules,
            exclude_folders,
        )
        with self.lock:
            self.jobs[job.id] = job
        threading.Thread(target=self._run, args=(job, config), daemon=True).start()
        return job

    def _run(self, job: Job, config: Config) -> None:
        from ..migrate import migrate

        try:
            report = migrate(
                config,
                job.hotmail,
                job.gmail,
                rules_path=job.rules_path,
                do_contacts=job.do_contacts,
                do_rules=job.do_rules,
                dry_run=False,
                exclude_folders=job.exclude_folders,
                progress=job.add_event,
                stop_event=job.stop,
            )
            job.add_event(
                {"type": "job_end", "state": "stopped" if report.get("stopped") else "done"}
            )
        except Exception as exc:  # noqa: BLE001
            job.add_event({"type": "job_end", "state": "error", "error": str(exc)})
        finally:
            with job.lock:
                job.state = "done"