"""Local web UI for mailporter (FastAPI + vanilla JS)."""

from .app import app, run  # noqa: F401

__all__ = ["app", "run"]