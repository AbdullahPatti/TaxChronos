"""Entrypoint for Vercel, which looks for `app` in a root-level main.py. Render still runs api.main:app."""

from api.main import app  # noqa: F401
