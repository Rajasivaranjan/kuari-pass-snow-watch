"""Snow Watch orchestration service combining multi-model fetch, alerts, storage, and notifications."""

from __future__ import annotations

import dataclasses
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional

from .alerts import compute_ensemble_metrics, evaluate_campsite_alerts
from .campsites import KUARI_PASS_CAMPSITES, IMD_REGION_METADATA
from .imd import IMDExtrasProvider
from .models import IMDAdvisory, ModelForecast, SnowAlert
from .notifier import dispatch_notifications
from .providers import (
    CORE_MODEL_IDS,
    IST,
    DEFAULT_FORECAST_DAYS,
    DEFAULT_PAST_DAYS,
    IMDProvider,
    OpenMeteoProvider,
    SampleScenarioProvider,
    now_ist_iso,
)
from .storage import SnowWatchStorage

SEVERITY_ORDER = {"CLEAR": 0, "WATCH": 1, "ADVISORY": 2, "WARNING": 3, "UNKNOWN": -1}

# Hourly points kept per model in the stored/returned snapshot (today 00:00 + 4 days covers the
# "next 72 hours" charts). Alerts are computed before trimming, from the full hourly series.
SNAPSHOT_HOURLY_LIMIT = 96


def _from_hour(mf: ModelForecast, hour_key: str) -> ModelForecast:
    """Copy of a model whose hourly series starts at `hour_key` ('YYYY-MM-DDTHH', IST).

    The alert windows ("next 24 h / 72 h", "snow on the ground now") must look ahead from the
    current hour, while the stored series keeps the whole of today for daily totals and charts.
    """
    ahead = [p for p in mf.hourly if p.timestamp[:13] >= hour_key]
    return dataclasses.replace(mf, hourly=ahead or mf.hourly)


class SnowWatchService:
    """Coordinates live & simulated forecasts, alert evaluation, and persistence."""

    def __init__(
        self,
        storage: Optional[SnowWatchStorage] = None,
        open_meteo: Optional[OpenMeteoProvider] = None,
        imd_provider: Optional[IMDProvider] = None,
        simulator: Optional[SampleScenarioProvider] = None,
        imd_extras: Optional[IMDExtrasProvider] = None,
        satellite: Optional[Any] = None,
    ):
        self.storage = storage or SnowWatchStorage()
        self.open_meteo = open_meteo or OpenMeteoProvider()
        self.imd_provider = imd_provider or IMDProvider()
        self.simulator = simulator or SampleScenarioProvider()
        # Optional extras (only used in live mode); tests can inject fakes or leave them out.
        self.imd_extras = imd_extras
        self.satellite = satellite

    def refresh(
        self,
        mode: str = "live",
        scenario: str = "western_disturbance",
        forecast_days: int = DEFAULT_FORECAST_DAYS,
        notify: bool = True,
    ) -> Dict[str, Any]:
        """Fetch forecasts across all Kuari Pass campsites, evaluate alerts, and persist snapshot."""
        fetched_at = now_ist_iso()
        rules = self.storage.get_rules()

        if mode == "simulated":
            imd = self.simulator.generate_imd(scenario=scenario)
            per_site_models: Dict[str, Dict[str, ModelForecast]] = {
                c.id: self.simulator.generate_models(c, scenario=scenario, forecast_days=forecast_days)
                for c in KUARI_PASS_CAMPSITES
            }
            effective_mode = f"simulated:{scenario}"
            imd_extras: Optional[Dict[str, Any]] = None
        else:
            # Fetch IMD once and Open-Meteo models concurrently across campsites
            with ThreadPoolExecutor(max_workers=8) as pool:
                imd_future = pool.submit(self.imd_provider.fetch_advisory)
                extras_future = pool.submit(self._fetch_imd_extras) if self.imd_extras else None
                site_futures = {
                    c.id: pool.submit(self.open_meteo.fetch_all_models, c, forecast_days)
                    for c in KUARI_PASS_CAMPSITES
                }
                imd = imd_future.result()
                per_site_models = {cid: fut.result() for cid, fut in site_futures.items()}
                imd_extras = extras_future.result() if extras_future else None
            effective_mode = "live"

        campsite_reports: List[Dict[str, Any]] = []
        all_alerts: List[SnowAlert] = []
        peak_snow_72h = 0.0
        peak_depth_cm = 0.0
        overall_level = "CLEAR"
        healthy_model_count = 0

        hour_key = datetime.now(IST).strftime("%Y-%m-%dT%H")
        for site in KUARI_PASS_CAMPSITES:
            models = per_site_models[site.id]
            # Safety alerts use the core models only (comparison models are for display), and look
            # ahead from the current hour.
            core_models = {mid: _from_hour(mf, hour_key) for mid, mf in models.items() if mid in CORE_MODEL_IDS}
            for mf in core_models.values():
                if mf.status in ("ok", "simulated") and mf.hourly:
                    healthy_model_count += 1
            metrics = compute_ensemble_metrics(site, core_models)
            site_alerts, readiness = evaluate_campsite_alerts(
                campsite=site,
                metrics=metrics,
                imd=imd,
                rules=rules,
                triggered_at=fetched_at,
            )
            all_alerts.extend(site_alerts)
            peak_snow_72h = max(peak_snow_72h, metrics.snowfall_72h_max_cm)
            peak_depth_cm = max(peak_depth_cm, metrics.peak_snow_depth_72h_cm)

            if SEVERITY_ORDER.get(readiness["level"], -1) > SEVERITY_ORDER.get(overall_level, -1):
                overall_level = readiness["level"]

            campsite_reports.append(
                {
                    "campsite": site.to_dict(),
                    "metrics": metrics.to_dict(),
                    "readiness": readiness,
                    "alerts": [a.to_dict() for a in site_alerts],
                    "models": {mid: mf.to_dict(hourly_limit=SNAPSHOT_HOURLY_LIMIT) for mid, mf in models.items()},
                }
            )

        if mode == "live" and healthy_model_count == 0:
            overall_level = "UNKNOWN"

        self.storage.upsert_alerts(all_alerts)
        # Re-read ack flags on alerts in campsite_reports
        ack_map = {a["id"]: a["acknowledged"] for a in self.storage.list_alerts(limit=200)}
        for rep in campsite_reports:
            for a_dict in rep["alerts"]:
                a_dict["acknowledged"] = ack_map.get(a_dict["id"], False)

        notification_result: Dict[str, Any] = {"dispatched": 0}
        # Send every current alert that hasn't been sent or acknowledged yet, not only ones first
        # seen in this run (an alert first seen by a page refresh, which doesn't notify, still gets sent).
        pending_ids = set(self.storage.unnotified_ids([a.id for a in all_alerts])) if notify else set()
        pending = [a for a in all_alerts if a.id in pending_ids]
        if pending:
            notif_cfg = self.storage.get_notification_config()
            notification_result = dispatch_notifications(pending, notif_cfg)
            if notification_result.get("alert_ids"):
                self.storage.mark_notified(notification_result["alert_ids"])

        active_unack = [a for a in all_alerts if not ack_map.get(a.id, False)]
        verdict_map = {
            "CLEAR": (
                "Good Conditions to Trek Kuari Pass",
                "Trail weather looks dry and manageable across all campsites. Carry standard winter layers for cold mountain nights.",
            ),
            "WATCH": (
                "Stay Alert — Light Snow or Changing Weather",
                "Some fresh snow or shifting weather is possible over the next 3 days. Pack microspikes, gaiters, and waterproof outer layers.",
            ),
            "ADVISORY": (
                "Winter Caution — Cold, Icy Trails, or Deep Snow",
                "High camps face freezing nights, icy paths, or significant snow on the ground. Carry full winter gear and check with your trek leader.",
            ),
            "WARNING": (
                "Unsafe Conditions on Kuari Pass — Delay or Hold",
                "Severe wind gusts, heavy snowfall, or dangerous cold expected at higher camps/summit ridge. Avoid crossing the pass until weather clears.",
            ),
            "UNKNOWN": (
                "Weather Forecast Unavailable",
                "Could not fetch live weather data right now. Try refreshing or pick a Preview Scenario from the menu.",
            ),
        }
        verdict_title, verdict_desc = verdict_map.get(overall_level, verdict_map["UNKNOWN"])

        # Route-wide plain-English extremes
        app_temps = [
            r["metrics"]["min_apparent_temp_72h_c"]
            for r in campsite_reports
            if r["metrics"].get("min_apparent_temp_72h_c") is not None
        ]
        wind_gusts = [
            r["metrics"]["max_wind_gust_72h_kmh"]
            for r in campsite_reports
            if r["metrics"].get("max_wind_gust_72h_kmh") is not None
        ]

        payload: Dict[str, Any] = {
            "fetched_at": fetched_at,
            "mode": effective_mode,
            "overall_level": overall_level,
            "verdict_title": verdict_title,
            "verdict_description": verdict_desc,
            "coldest_feels_like_c": min(app_temps) if app_temps else None,
            "strongest_gust_kmh": max(wind_gusts) if wind_gusts else None,
            "peak_snow_72h_cm": round(peak_snow_72h, 1),
            "peak_snow_depth_cm": round(peak_depth_cm, 1),
            "active_alert_count": len(active_unack),
            "total_alert_count": len(all_alerts),
            "healthy_models_loaded": healthy_model_count,
            "alert_model_ids": list(CORE_MODEL_IDS),
            "forecast_days": forecast_days,
            "past_days": DEFAULT_PAST_DAYS,
            "imd": imd.to_dict(),
            "imd_extras": imd_extras,
            "imd_region": IMD_REGION_METADATA,
            "rules": rules,
            "notifications": self.storage.get_notification_config(),
            "last_notification_dispatch": notification_result,
            "campsites": campsite_reports,
        }
        self.storage.save_snapshot(fetched_at, effective_mode, payload)
        return payload

    def _fetch_imd_extras(self) -> Optional[Dict[str, Any]]:
        """IMD 5-day warnings, nowcast, Joshimath forecast, measured rainfall and SACHET alerts."""
        try:
            extras = self.imd_extras.fetch_all()
        except Exception as exc:  # never let the extras break a forecast refresh
            return {"error": str(exc)[:200]}
        rain = extras.get("rainfall")
        if isinstance(rain, dict) and rain.get("date") and "error" not in rain:
            self.storage.upsert_imd_rainfall("Chamoli", rain, extras.get("fetched_at") or now_ist_iso())
        extras["rainfall_history"] = self.storage.get_imd_rainfall("Chamoli", limit=7)
        return extras

    def get_current_status(self) -> Dict[str, Any]:
        """Return latest cached snapshot, or initialize with a live check (or simulated fallback if offline)."""
        latest = self.storage.get_latest_snapshot()
        if latest:
            # Refresh dynamic settings & alert ack states onto cached snapshot
            ack_map = {a["id"]: a["acknowledged"] for a in self.storage.list_alerts(limit=200)}
            active_unack = 0
            for rep in latest.get("campsites", []):
                for a_dict in rep.get("alerts", []):
                    a_dict["acknowledged"] = ack_map.get(a_dict["id"], False)
                    if not a_dict["acknowledged"]:
                        active_unack += 1
            latest["active_alert_count"] = active_unack
            latest["rules"] = self.storage.get_rules()
            latest["notifications"] = self.storage.get_notification_config()
            return latest
        return self.refresh(mode="live", notify=False)
