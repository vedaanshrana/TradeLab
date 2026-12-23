"""Launcher — the ONE command that starts the local backend."""

import uvicorn

from backend.config import settings


def main():
    print("=" * 72)
    print("  TradeLab — local backend")
    print(f"  URL:   http://{settings.host}:{settings.port}")
    print(f"  Token: {settings.api_auth_token}")
    print("  (Open the frontend at http://localhost:5173 during dev.)")
    print("  Only 127.0.0.1 is served. Do NOT expose port 8642 externally.")
    print("=" * 72)
    uvicorn.run("backend.api:app", host=settings.host, port=settings.port,
                reload=False, access_log=False)


if __name__ == "__main__":
    main()
