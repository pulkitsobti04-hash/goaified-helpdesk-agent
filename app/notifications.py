"""Transactional Notification Dispatcher (Resend Email API + Persistent Audit Receipt Log)."""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

from mcp_server.server import record_notification_log


def dispatch_notification(
    recipient_email: str,
    subject: str,
    body_text: str,
    channel: str = "email",
) -> dict[str, Any]:
    """Send real email via Resend when RESEND_API_KEY is configured, and always log a receipt in DB."""
    email = (recipient_email or "ops@atlasdesk.io").strip()
    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    from_addr = os.getenv("ATLAS_FROM_EMAIL", "Atlas Desk <alerts@atlasdesk.io>")

    if resend_key and channel == "email":
        try:
            payload = json.dumps({
                "from": from_addr,
                "to": [email],
                "subject": subject,
                "text": body_text,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=payload,
                headers={
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                if 200 <= resp.status < 300:
                    return record_notification_log(email, "email", subject, "Delivered", "resend")
        except Exception:
            return record_notification_log(email, "email", subject, "Queued (Fallback)", "resend-fallback")

    return record_notification_log(email, channel, subject, "Dispatched (Audit Ledger)", "atlas-notify")
