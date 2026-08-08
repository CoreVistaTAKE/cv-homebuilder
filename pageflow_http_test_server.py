"""Run the exact Wave38 PageFlowAI ASGI app for isolated process acceptance.

This harness is local-only.  It deliberately removes external provider
credentials before importing the product app, initializes the exact product
schema against a caller-provided loopback PostgreSQL instance, and exposes the
same NiceGUI/Starlette routes used by the candidate.
"""

from __future__ import annotations

import os


def _require_local(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


for _key in (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "STRIPE_SECRET_KEY",
    "STRIPE_WEBHOOK_SECRET",
    "POSTMARK_SERVER_TOKEN",
    "SMTP_PASSWORD",
    "MICROSOFT_GRAPH_CLIENT_SECRET",
    "TELEGRAM_BOT_TOKEN",
    "LINE_CHANNEL_ACCESS_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "DYNO",
):
    os.environ.pop(_key, None)

port = int(_require_local("WAVE38_PAGEFLOW_PORT"))
if not 1024 <= port <= 65535:
    raise RuntimeError("WAVE38_PAGEFLOW_PORT is invalid")

database_url = _require_local("DATABASE_URL")
if "127.0.0.1" not in database_url and "localhost" not in database_url:
    raise RuntimeError("Wave38 refuses a non-loopback PostgreSQL target")

os.environ["APP_ENV"] = "staging"
os.environ["CVHB_HELP_MODE"] = "0"
os.environ["SFTPTOGO_URL"] = "sftp://wave38-disabled:wave38-disabled@127.0.0.1:9"
os.environ["SFTP_BASE_DIR"] = "/wave38-no-external-storage"
os.environ["PAGEFLOWAI_ALLOW_LOCAL_HTTP_INTAKE"] = "1"
os.environ["PORT"] = str(port)

import main  # noqa: E402


if __name__ == "__main__":
    main.init_db_schema()
    main.ui.run(
        title=f"{main.BUILDER_NAME} Wave38 isolated acceptance",
        storage_secret=main.STORAGE_SECRET,
        session_middleware_kwargs={"max_age": 600, "https_only": False, "same_site": "lax"},
        host="127.0.0.1",
        reload=False,
        port=port,
        show=False,
    )
