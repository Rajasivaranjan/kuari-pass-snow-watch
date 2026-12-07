"""Lightweight threaded HTTP server for Kuari Pass Snow Watch dashboard & REST API."""

from __future__ import annotations

import json
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from .campsites import KUARI_PASS_CAMPSITES
from .notifier import dispatch_notifications
from .providers import DEFAULT_FORECAST_DAYS, SampleScenarioProvider
from .service import SnowWatchService

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class SnowWatchHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, service: SnowWatchService):
        self.service = service
        super().__init__(server_address, RequestHandlerClass)


class SnowWatchHandler(BaseHTTPRequestHandler):
    server_version = "KuariPassSnowWatch/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy access logs during automated tests unless overridden
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data: bytes, content_type: str, max_age: int = 1800) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", f"public, max-age={max_age}")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def _serve_static(self, rel_path: str) -> None:
        # The snow forecast page is the app's home page (also reachable at /forecast).
        root = WEB_DIR.resolve()
        clean = "forecast.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        try:
            target = (root / clean).resolve()
            if target != root and target.name and not target.suffix and not target.is_file():
                target = (root / (clean.rstrip("/") + ".html")).resolve()  # pretty URLs: /forecast -> forecast.html
            inside = target.is_relative_to(root) and target != root and target.is_file()
        except (OSError, ValueError):
            inside = False
        if not inside:
            self._send_json({"error": "Not found"}, status=404)
            return
        ctype, _ = mimetypes.guess_type(str(target))
        data = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        service: SnowWatchService = self.server.service  # type: ignore[attr-defined]

        if path == "/api/health":
            self._send_json({"status": "ok", "app": "kuari-pass-snow-watch"})
        elif path == "/api/campsites":
            self._send_json({"campsites": [c.to_dict() for c in KUARI_PASS_CAMPSITES]})
        elif path == "/api/scenarios":
            self._send_json({"scenarios": SampleScenarioProvider.SCENARIOS})
        elif path == "/api/status":
            self._send_json(service.get_current_status())
        elif path == "/api/alerts":
            self._send_json({"alerts": service.storage.list_alerts()})
        elif path == "/api/history":
            self._send_json({"history": service.storage.get_snapshot_history()})
        elif path == "/api/rules":
            self._send_json({
                "rules": service.storage.get_rules(),
                "notifications": service.storage.get_notification_config(),
            })
        elif path == "/api/satellite":
            if service.satellite is None:
                self._send_json({"error": "Satellite check is not enabled"}, status=404)
            else:
                try:
                    self._send_json(service.satellite.overview())
                except Exception as exc:
                    self._send_json({"error": f"Satellite data unavailable: {exc}"}, status=502)
        elif path == "/api/satellite/image":
            qs = parse_qs(parsed.query)
            if service.satellite is None:
                self._send_json({"error": "Satellite check is not enabled"}, status=404)
                return
            try:
                data, ctype = service.satellite.image(
                    qs.get("source", [""])[0], qs.get("kind", [""])[0], qs.get("date", [""])[0], qs.get("item", [""])[0]
                )
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
                return
            except Exception as exc:
                self._send_json({"error": f"Image unavailable: {exc}"}, status=502)
                return
            self._send_bytes(data, ctype)
        elif path.startswith("/api/"):
            self._send_json({"error": "Unknown API endpoint"}, status=404)
        else:
            self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        service: SnowWatchService = self.server.service  # type: ignore[attr-defined]

        try:
            body = self._read_json_body()
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body"}, status=400)
            return

        if path == "/api/refresh":
            mode = body.get("mode") or qs.get("mode", ["live"])[0]
            scenario = body.get("scenario") or qs.get("scenario", ["western_disturbance"])[0]
            days = int(body.get("forecast_days") or DEFAULT_FORECAST_DAYS)
            notify = bool(body.get("notify", True))
            result = service.refresh(mode=mode, scenario=scenario, forecast_days=days, notify=notify)
            self._send_json(result)
        elif path == "/api/rules":
            rules_in = body.get("rules") if "rules" in body else body
            updated_rules = service.storage.update_rules(rules_in)
            updated_notif = (
                service.storage.update_notification_config(body["notifications"])
                if isinstance(body.get("notifications"), dict)
                else service.storage.get_notification_config()
            )
            # Re-evaluate current snapshot mode if desired? Return updated settings.
            self._send_json({"rules": updated_rules, "notifications": updated_notif})
        elif path == "/api/notifications/test":
            cfg = service.storage.get_notification_config()
            latest = service.get_current_status()
            sample_alerts = []
            for rep in latest.get("campsites", []):
                if rep.get("alerts"):
                    from .models import SnowAlert
                    a = rep["alerts"][0]
                    sample_alerts.append(SnowAlert(**a))
                    break
            if not sample_alerts:
                from .models import SnowAlert
                from .providers import now_ist_iso
                sample_alerts.append(
                    SnowAlert(
                        id="test-notification",
                        campsite_id="khullara",
                        campsite_name="Khullara Campsite",
                        rule_code="TEST_ALERT",
                        severity="ADVISORY",
                        title="Kuari Pass Snow Watch Test Alert",
                        message="Test notification dispatched from Kuari Pass Snow Watch settings.",
                        gear_advice="Verify alert channel delivery.",
                        triggered_at=now_ist_iso(),
                    )
                )
            res = dispatch_notifications(sample_alerts, {**cfg, "min_severity": "WATCH"})
            self._send_json({"result": res})
        elif path.startswith("/api/alerts/") and path.endswith("/ack"):
            parts = path.strip("/").split("/")
            if len(parts) == 4:
                alert_id = parts[2]
                ack_val = bool(body.get("acknowledged", True))
                ok = service.storage.acknowledge_alert(alert_id, ack=ack_val)
                if ok:
                    self._send_json({"id": alert_id, "acknowledged": ack_val})
                else:
                    self._send_json({"error": "Alert not found"}, status=404)
            else:
                self._send_json({"error": "Invalid alert path"}, status=400)
        else:
            self._send_json({"error": "Unknown API endpoint"}, status=404)


def run_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    service: Optional[SnowWatchService] = None,
    auto_refresh_minutes: int = 0,
    quiet: bool = False,
) -> SnowWatchHTTPServer:
    srv_service = service or SnowWatchService()
    server = SnowWatchHTTPServer((host, port), SnowWatchHandler, srv_service)
    server.quiet = quiet  # type: ignore[attr-defined]

    def _warm_satellite() -> None:
        # NASA GIBS can take 10+ s per image; fill the cache in the background so the page is quick.
        if srv_service.satellite is not None:
            try:
                srv_service.satellite.overview()
            except Exception:
                pass

    threading.Thread(target=_warm_satellite, daemon=True).start()

    if auto_refresh_minutes > 0:
        stop_evt = threading.Event()

        def _bg_loop() -> None:
            while not stop_evt.wait(auto_refresh_minutes * 60):
                try:
                    srv_service.refresh(mode="live", notify=True)
                except Exception:
                    pass
                _warm_satellite()

        t = threading.Thread(target=_bg_loop, daemon=True)
        t.start()

    return server
