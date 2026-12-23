"""Vercel serverless entrypoint exposing the FastAPI app."""

import sys
import traceback
from pathlib import Path

ROOT = str(Path(__file__).resolve().parent.parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    from backend.api import app  # noqa: E402, F401
except Exception as exc:
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    _err = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])
    async def _startup_error(path: str = ""):
        return JSONResponse({"detail": _err}, status_code=500)
