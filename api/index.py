"""Vercel serverless entrypoint exposing the FastAPI app."""

import sys
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.api import app  # noqa: E402, F401
