"""Alert notification dispatcher (Webhook JSON, macOS Notification Center)."""

from __future__ import annotations

import json
import platform
import subprocess
import urllib.request
from typing import Any, Dict, List

from .models import SnowAlert

SEVERITY_RANK = {"WATCH": 1, "ADVISORY": 2, "WARNING": 3}


def dispatch_notifications(alerts: List[SnowAlert], config: Dict[str, Any]) -> Dict[str, Any]:
    """Send notifications for qualifying alerts; returns delivery summary."""
    min_rank = SEVERITY_RANK.get(config.get("min_severity", "ADVISORY"), 2)
    qualifying = [a for a in alerts if SEVERITY_RANK.get(a.severity, 0) >= min_rank]
    results: Dict[str, Any] = {"dispatched": 0, "webhook": None, "macos": None, "alert_ids": []}

    if not qualifying:
        return results

    results["alert_ids"] = [a.id for a in qualifying]
    results["dispatched"] = len(qualifying)

    webhook_url = (config.get("webhook_url") or "").strip()
    if webhook_url:
        try:
            body = json.dumps(
                {
                    "text": f"Kuari Pass Snow Watch: {len(qualifying)} new alert(s)",
                    "alerts": [a.to_dict() for a in qualifying],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                webhook_url,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": "KuariPassSnowWatch/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                results["webhook"] = f"HTTP {resp.status}"
        except Exception as exc:
            results["webhook"] = f"error: {exc}"

    if config.get("macos_desktop") and platform.system() == "Darwin":
        top = qualifying[0]
        title = f"Kuari Pass {top.severity}: {top.campsite_name}"
        msg = top.message[:180].replace('"', "'")
        script = f'display notification "{msg}" with title "{title}"'
        try:
            subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)
            results["macos"] = "sent"
        except Exception as exc:
            results["macos"] = f"error: {exc}"

    return results
