"""Run the exact Customer Core Wave36 app as an isolated Wave39 receiver.

The process binds only to loopback. Cloudflare Quick Tunnel is the sole
temporary ingress and the wrapper removes every known external-provider
credential before importing Customer Core.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def required(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


for key in (
    "DATABASE_URL",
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
    os.environ.pop(key, None)

candidate = Path(required("WAVE39_CUSTOMER_CORE_CANDIDATE")).resolve()
db_path = Path(required("CUSTOMER_CORE_DB")).resolve()
port = int(required("WAVE39_CUSTOMER_CORE_PORT"))
if not (candidate / "server.py").is_file():
    raise RuntimeError("Customer Core candidate is invalid")
if not 1024 <= port <= 65535:
    raise RuntimeError("WAVE39_CUSTOMER_CORE_PORT is invalid")
if "PageFlowAI-External-Staging-Wave39-Evidence" not in str(db_path):
    raise RuntimeError("Wave39 refuses a Customer Core database outside its evidence directory")

os.environ["CUSTOMER_CORE_ENV"] = "local"
os.environ["CUSTOMER_CORE_DB"] = str(db_path)
os.environ["CUSTOMER_CORE_BASE_URL"] = f"http://127.0.0.1:{port}"
os.environ["CUSTOMER_CORE_PORTAL_BASE_URL"] = f"http://127.0.0.1:{port}"
os.environ["CUSTOMER_CORE_PORTAL_PROVIDER_MODE"] = "disabled"
os.environ["CUSTOMER_CORE_MANAGEMENT_REPORT_REAL_SEND_ENABLED"] = "0"
os.environ["PORTAL_EMAIL_AUTOSEND"] = "0"
os.environ["PORTAL_MAIL_TRANSPORT"] = "disabled"
os.environ["PORT"] = str(port)

sys.path.insert(0, str(candidate))
import server  # noqa: E402


if __name__ == "__main__":
    server.init_db()
    server.app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False)
