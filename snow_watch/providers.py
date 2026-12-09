"""Forecast providers for ECMWF, NOAA GFS, DWD ICON (via Open-Meteo), and IMD."""

from __future__ import annotations

import http.client
import json
import math
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import re
from typing import Dict, List, Optional, Tuple, Any

from .campsites import Campsite, IMD_REGION_METADATA
from .models import DailySummary, HourlyPoint, IMDAdvisory, ModelForecast

IST = timezone(timedelta(hours=5, minutes=30))

# Core models: drive the safety alerts and the practice-scenario simulator.
OPEN_METEO_MODELS: List[Tuple[str, str, str]] = [
    ("ecmwf_ifs025", "ECMWF IFS 0.25°", "ECMWF via Open-Meteo"),
    ("gfs_seamless", "NOAA GFS Seamless", "NOAA NCEP via Open-Meteo"),
    ("icon_seamless", "DWD ICON Seamless", "DWD via Open-Meteo"),
]
CORE_MODEL_IDS = tuple(m[0] for m in OPEN_METEO_MODELS)

# Comparison models: shown in the forecast grids (multi-model comparison) but not used for alerts.
# Their horizons differ (Météo-France ~4 days, GEM/JMA ~10 days); missing days show as "no data".
# ECMWF also comes at full ~9 km resolution and as its AI model (AIFS; no snow depth or gusts).
COMPARISON_MODELS: List[Tuple[str, str, str]] = [
    ("ecmwf_ifs", "ECMWF IFS HRES 9 km", "ECMWF via Open-Meteo"),
    ("ecmwf_aifs025_single", "ECMWF AIFS 0.25° (AI model)", "ECMWF via Open-Meteo"),
    ("gem_seamless", "GEM Global (Canada)", "ECCC via Open-Meteo"),
    ("jma_seamless", "JMA GSM (Japan)", "JMA via Open-Meteo"),
    ("meteofrance_seamless", "Météo-France ARPEGE", "Météo-France via Open-Meteo"),
    # Google DeepMind's AI models. Open-Meteo serves them as ensembles; the mean of all runs gives one
    # line per model. They have no wind gusts, snow depth or freezing level (WeatherNext 2 also no
    # feels-like temperature), and averaging many runs smooths out the peaks.
    ("google_weathernext3_ensemble_mean", "Google WeatherNext 3 (AI, ensemble mean)", "Google DeepMind via Open-Meteo"),
    ("google_weathernext2_ensemble_mean", "Google WeatherNext 2 (AI, mean of 64 runs)", "Google DeepMind via Open-Meteo"),
]
# Models only available from Open-Meteo's ensemble API rather than the regular forecast API.
ENSEMBLE_MODEL_IDS = {"google_weathernext3_ensemble_mean", "google_weathernext2_ensemble_mean"}
ENSEMBLE_API_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"

DEFAULT_FORECAST_DAYS = 15
DEFAULT_PAST_DAYS = 7

FULL_HOURLY_VARS = [
    "temperature_2m",
    "apparent_temperature",
    "precipitation",
    "rain",
    "snowfall",
    "snow_depth",
    "weather_code",
    "wind_speed_10m",
    "wind_gusts_10m",
    "freezing_level_height",
    "cloud_cover",
]

CORE_HOURLY_VARS = [
    "temperature_2m",
    "precipitation",
    "snowfall",
    "snow_depth",
    "weather_code",
    "wind_speed_10m",
    "wind_gusts_10m",
]

DAILY_VARS = [
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_sum",
    "snowfall_sum",
    "wind_gusts_10m_max",
]


def now_ist_iso() -> str:
    return datetime.now(IST).replace(microsecond=0).isoformat()


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        return None if math.isnan(f) else round(f, 2)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _estimate_freezing_level_m(temp_c: Optional[float], elevation_m: int) -> Optional[float]:
    """Estimate 0°C isotherm altitude using standard 6.5°C/km environmental lapse rate."""
    if temp_c is None:
        return None
    return round(elevation_m + (temp_c / 6.5) * 1000.0, 1)


# Extra CA bundles tried only when the default trust store cannot verify a server. Some Indian
# government hosts (e.g. sachet.ndma.gov.in) send an incomplete certificate chain that macOS'
# /etc/ssl/cert.pem cannot complete. Verification is never disabled.
_FALLBACK_CA_FILES = (
    "/opt/homebrew/etc/openssl@3/cert.pem",
    "/usr/local/etc/openssl@3/cert.pem",
    "/usr/local/etc/openssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
)


def _fallback_ssl_context() -> Optional[ssl.SSLContext]:
    try:
        import certifi  # type: ignore

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    for path in _FALLBACK_CA_FILES:
        if os.path.exists(path):
            try:
                return ssl.create_default_context(cafile=path)
            except Exception:
                continue
    return None


def _open_url(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12, data: Optional[bytes] = None):
    req_headers = {"User-Agent": "KuariPassSnowWatch/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, data=data, method="POST" if data is not None else "GET")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError):
            ctx = _fallback_ssl_context()
            if ctx is not None:
                return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        raise


def _http_get_bytes(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> bytes:
    with _open_url(url, headers=headers, timeout=timeout) as resp:
        return resp.read()


def _http_post_json(url: str, payload: Any, timeout: int = 12) -> Any:
    body = json.dumps(payload).encode("utf-8")
    with _open_url(url, headers={"Content-Type": "application/json"}, timeout=timeout, data=body) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> Any:
    raw = _http_get_bytes(url, headers=headers, timeout=timeout).decode("utf-8", errors="replace")
    return json.loads(raw)


# Open-Meteo rate-limits per IP address (shared on cloud CI runners), so keep few requests in
# flight and back off politely when it answers 429 Too Many Requests. It also has short busy spells
# (503 Service Unavailable, TLS handshakes timing out), which are worth waiting out the same way.
_OPEN_METEO_SLOTS = threading.BoundedSemaphore(4)
_RETRY_DELAYS_S = (5, 15, 30)
_RETRY_HTTP_CODES = {429, 500, 502, 503, 504}


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _RETRY_HTTP_CODES
    # Network trouble: DNS/connect failures, timeouts, TLS handshake timeouts, dropped connections.
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError, http.client.HTTPException))


def _get_json_polite(url: str, timeout: int = 25) -> Any:
    for attempt in range(len(_RETRY_DELAYS_S) + 1):
        try:
            with _OPEN_METEO_SLOTS:
                return _http_get_json(url, timeout=timeout)
        except Exception as exc:
            if not _is_transient(exc) or attempt == len(_RETRY_DELAYS_S):
                raise
            wait = float(_RETRY_DELAYS_S[attempt])
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    wait = min(60.0, float(exc.headers.get("Retry-After")))  # type: ignore[union-attr]
                except (AttributeError, TypeError, ValueError):
                    pass
            time.sleep(wait)
    raise RuntimeError("unreachable")


def _http_get_text(url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 12) -> str:
    return _http_get_bytes(url, headers=headers, timeout=timeout).decode("utf-8", errors="replace")


def today_ist() -> str:
    return datetime.now(IST).date().isoformat()


def derived_daily_fields(pts: List[HourlyPoint]) -> Dict[str, Any]:
    """Daily fields computed from one local day's hourly points (None when the model lacks the variable)."""
    rain_vals = [p.rain_mm for p in pts if p.rain_mm is not None]
    app_vals = [p.apparent_temperature_c for p in pts if p.apparent_temperature_c is not None]
    depth_vals = [p.snow_depth_cm for p in pts if p.snow_depth_cm is not None]
    return {
        "rain_sum_mm": round(sum(rain_vals), 2) if rain_vals else None,
        "apparent_temp_min_c": round(min(app_vals), 1) if app_vals else None,
        "snow_depth_end_cm": depth_vals[-1] if depth_vals else None,
        "hours_covered": sum(1 for p in pts if p.snowfall_cm is not None),
    }


def split_past_days(mf: ModelForecast, today: Optional[str] = None) -> ModelForecast:
    """Move days before `today` (IST) out of the forecast into `past_daily`.

    The forecast keeps every hour of today (from 00:00) so daily totals cover whole local days; the
    alert engine trims to the current hour itself (service.refresh).
    """
    cut = today or today_ist()
    mf.past_daily = [d for d in mf.daily if d.date < cut]
    mf.daily = [d for d in mf.daily if d.date >= cut]
    mf.hourly = [p for p in mf.hourly if p.timestamp[:10] >= cut]
    return mf


def parse_open_meteo_payload(
    payload: Dict[str, Any],
    campsite: Campsite,
    model_id: str,
    model_label: str,
    provider_label: str,
    fetched_at: Optional[str] = None,
) -> ModelForecast:
    """Parse an Open-Meteo /v1/forecast response into a normalized ModelForecast."""
    fetched = fetched_at or now_ist_iso()
    hourly_raw = payload.get("hourly") or {}
    times: List[str] = hourly_raw.get("time") or []

    hourly_points: List[HourlyPoint] = []
    for idx, ts in enumerate(times):
        def get_h(key: str) -> Any:
            arr = hourly_raw.get(key)
            if isinstance(arr, list) and idx < len(arr):
                return arr[idx]
            return None

        temp_c = _safe_float(get_h("temperature_2m"))
        snow_depth_m = _safe_float(get_h("snow_depth"))
        snow_depth_cm = round(snow_depth_m * 100.0, 1) if snow_depth_m is not None else None
        freezing_m = _safe_float(get_h("freezing_level_height"))
        if freezing_m is None and temp_c is not None:
            freezing_m = _estimate_freezing_level_m(temp_c, campsite.elevation_m)

        hourly_points.append(
            HourlyPoint(
                timestamp=ts,
                temperature_c=temp_c,
                apparent_temperature_c=_apparent if (_apparent := _safe_float(get_h("apparent_temperature"))) is not None else temp_c,
                precipitation_mm=_safe_float(get_h("precipitation")),
                rain_mm=_safe_float(get_h("rain")),
                snowfall_cm=_safe_float(get_h("snowfall")),
                snow_depth_cm=snow_depth_cm,
                wind_speed_kmh=_safe_float(get_h("wind_speed_10m")),
                wind_gusts_kmh=_safe_float(get_h("wind_gusts_10m")),
                freezing_level_m=freezing_m,
                cloud_cover_pct=_safe_float(get_h("cloud_cover")),
                weather_code=_safe_int(get_h("weather_code")),
            )
        )

    # Group hourly metrics by date so daily summaries always have snow_depth_max & freezing_level_min
    by_date: Dict[str, List[HourlyPoint]] = {}
    for pt in hourly_points:
        day = pt.timestamp[:10]
        by_date.setdefault(day, []).append(pt)

    daily_raw = payload.get("daily") or {}
    daily_times: List[str] = daily_raw.get("time") or sorted(by_date.keys())
    daily_summaries: List[DailySummary] = []
    for idx, d_str in enumerate(daily_times):
        def get_d(key: str) -> Any:
            arr = daily_raw.get(key)
            if isinstance(arr, list) and idx < len(arr):
                return arr[idx]
            return None

        pts = by_date.get(d_str, [])
        depth_vals = [p.snow_depth_cm for p in pts if p.snow_depth_cm is not None]
        freeze_vals = [p.freezing_level_m for p in pts if p.freezing_level_m is not None]
        gust_vals = [p.wind_gusts_kmh for p in pts if p.wind_gusts_kmh is not None]
        snow_vals = [p.snowfall_cm for p in pts if p.snowfall_cm is not None]
        precip_vals = [p.precipitation_mm for p in pts if p.precipitation_mm is not None]
        temp_vals = [p.temperature_c for p in pts if p.temperature_c is not None]

        # When the model covers (nearly) the whole local day, sum the hourly values: every model's
        # day then runs midnight-to-midnight IST. (ECMWF's API daily sums run 21:00-21:00 IST.)
        full_day = len(snow_vals) >= 20
        snowfall_sum = round(sum(snow_vals), 2) if full_day else _safe_float(get_d("snowfall_sum"))
        if snowfall_sum is None and snow_vals:
            snowfall_sum = round(sum(snow_vals), 2)

        full_precip = len(precip_vals) >= 20
        precip_sum = round(sum(precip_vals), 2) if full_precip else _safe_float(get_d("precipitation_sum"))
        if precip_sum is None and precip_vals:
            precip_sum = round(sum(precip_vals), 2)

        temp_min = _safe_float(get_d("temperature_2m_min"))
        if temp_min is None and temp_vals:
            temp_min = round(min(temp_vals), 1)

        temp_max = _safe_float(get_d("temperature_2m_max"))
        if temp_max is None and temp_vals:
            temp_max = round(max(temp_vals), 1)

        wind_gusts_max = _safe_float(get_d("wind_gusts_10m_max"))
        if wind_gusts_max is None and gust_vals:
            wind_gusts_max = round(max(gust_vals), 1)

        daily_summaries.append(
            DailySummary(
                date=d_str,
                temp_min_c=temp_min,
                temp_max_c=temp_max,
                snowfall_sum_cm=snowfall_sum,
                precipitation_sum_mm=precip_sum,
                snow_depth_max_cm=round(max(depth_vals), 1) if depth_vals else None,
                wind_gusts_max_kmh=wind_gusts_max,
                freezing_level_min_m=round(min(freeze_vals), 1) if freeze_vals else None,
                weather_code=_safe_int(get_d("weather_code")),
                **derived_daily_fields(pts),
            )
        )

    return ModelForecast(
        model_id=model_id,
        model_label=model_label,
        provider=provider_label,
        campsite_id=campsite.id,
        fetched_at=fetched,
        status="ok",
        grid_elevation_m=_safe_float(payload.get("elevation")),
        hourly=hourly_points,
        daily=daily_summaries,
    )


class OpenMeteoProvider:
    """Fetches ECMWF IFS, NOAA GFS, and DWD ICON forecasts from Open-Meteo."""

    BASE_URL = "https://api.open-meteo.com/v1/forecast"

    def fetch_model(
        self,
        campsite: Campsite,
        model_id: str,
        model_label: str,
        provider_label: str,
        forecast_days: int = DEFAULT_FORECAST_DAYS,
        past_days: int = DEFAULT_PAST_DAYS,
    ) -> ModelForecast:
        fetched = now_ist_iso()
        for hourly_vars in (FULL_HOURLY_VARS, CORE_HOURLY_VARS):
            params = {
                "latitude": f"{campsite.latitude:.4f}",
                "longitude": f"{campsite.longitude:.4f}",
                "elevation": str(campsite.elevation_m),
                "models": model_id,
                "hourly": ",".join(hourly_vars),
                "daily": ",".join(DAILY_VARS),
                "timezone": "Asia/Kolkata",
                "forecast_days": str(forecast_days),
            }
            if past_days > 0:
                params["past_days"] = str(past_days)
            base = ENSEMBLE_API_URL if model_id in ENSEMBLE_MODEL_IDS else self.BASE_URL
            url = f"{base}?{urllib.parse.urlencode(params)}"
            try:
                payload = _get_json_polite(url)
                if isinstance(payload, dict) and payload.get("error"):
                    raise ValueError(payload.get("reason") or "Open-Meteo returned an error")
                mf = parse_open_meteo_payload(
                    payload=payload,
                    campsite=campsite,
                    model_id=model_id,
                    model_label=model_label,
                    provider_label=provider_label,
                    fetched_at=fetched,
                )
                return split_past_days(mf)
            except urllib.error.HTTPError as exc:
                # Retry with core variable list if model rejects optional variable
                if exc.code == 400 and hourly_vars is FULL_HOURLY_VARS:
                    continue
                return ModelForecast(
                    model_id=model_id,
                    model_label=model_label,
                    provider=provider_label,
                    campsite_id=campsite.id,
                    fetched_at=fetched,
                    status="error",
                    error_message=f"HTTP {exc.code}: {exc.reason}",
                )
            except Exception as exc:
                return ModelForecast(
                    model_id=model_id,
                    model_label=model_label,
                    provider=provider_label,
                    campsite_id=campsite.id,
                    fetched_at=fetched,
                    status="error",
                    error_message=str(exc),
                )

        return ModelForecast(
            model_id=model_id,
            model_label=model_label,
            provider=provider_label,
            campsite_id=campsite.id,
            fetched_at=fetched,
            status="error",
            error_message="All variable queries failed",
        )

    def fetch_all_models(
        self,
        campsite: Campsite,
        forecast_days: int = DEFAULT_FORECAST_DAYS,
        past_days: int = DEFAULT_PAST_DAYS,
        include_comparison: bool = True,
    ) -> Dict[str, ModelForecast]:
        """Fetch the core models (and, by default, the comparison models) for one campsite."""
        model_list = OPEN_METEO_MODELS + (COMPARISON_MODELS if include_comparison else [])
        # A few requests at a time per campsite keeps the burst polite towards Open-Meteo.
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {
                model_id: pool.submit(
                    self.fetch_model, campsite, model_id, model_label, provider_label, forecast_days, past_days
                )
                for model_id, model_label, provider_label in model_list
            }
            return {model_id: fut.result() for model_id, fut in futures.items()}


def parse_sachet_cap_rss(xml_text: str, district: str = "Chamoli", fetched_at: Optional[str] = None) -> IMDAdvisory:
    """Parse NDMA SACHET / IMD Uttarakhand CAP RSS XML feed for Chamoli / mountain alerts."""
    root = ET.fromstring(xml_text)
    entries = [
        ((item.findtext("title") or "").strip(), (item.findtext("description") or "").strip(), (item.findtext("link") or "").strip())
        for item in root.findall(".//item")
    ]
    return _advisory_from_sachet_entries(entries, district, fetched_at)


def parse_sachet_html_feed(html_text: str, district: str = "Chamoli", fetched_at: Optional[str] = None) -> IMDAdvisory:
    """SACHET's state 'RSS' URL now serves an HTML list of the latest state-wide alerts.

    It is only reached when IMD's own district-warning pages fail, and its titles do not carry a
    reliable district colour or validity window, so this never invents an IMD colour: it reports the
    district warning as unavailable. Current SACHET alerts that cover the campsites are shown
    separately (imd.IMDExtrasProvider.recent_alerts checks their CAP validity and polygons).
    """
    from .imd import parse_sachet_list  # local import: imd.py imports this module

    items = parse_sachet_list(html_text)
    return IMDAdvisory(
        source="NDMA SACHET (IMD page unavailable)",
        status="ok",
        district=district,
        alert_color="UNKNOWN",
        headline=f"IMD {district} district warning unavailable",
        details=(
            "IMD's district warning page could not be reached. "
            f"SACHET lists {len(items)} recent Uttarakhand alerts; ones that cover the campsites are shown under official alerts."
        ),
        fetched_at=fetched_at or now_ist_iso(),
        url=IMD_REGION_METADATA["dehradun_bulletin_url"],
    )


def _advisory_from_sachet_entries(
    entries: List[Tuple[str, str, str]], district: str = "Chamoli", fetched_at: Optional[str] = None
) -> IMDAdvisory:
    fetched = fetched_at or now_ist_iso()
    items = entries
    matching_items: List[Tuple[str, str, str]] = []
    # Only alerts that name the trek area (state-wide items about other districts are ignored)
    keywords = (district.lower(), "joshimath", "auli", "badrinath", "चमोली", "जोशीमठ")
    for title, desc, link in entries:
        combined = f"{title} {desc}".lower()
        if any(k in combined for k in keywords):
            matching_items.append((title, desc, link))

    if not matching_items:
        return IMDAdvisory(
            source="NDMA SACHET CAP (Uttarakhand)",
            status="ok",
            district=district,
            alert_color="GREEN",
            headline="No active IMD/NDMA CAP alerts for Chamoli / Kuari Pass",
            details=f"Checked {len(items)} Uttarakhand CAP bulletin entries; no active snow or severe weather warnings for Chamoli.",
            fetched_at=fetched,
            url=IMD_REGION_METADATA["dehradun_bulletin_url"],
        )

    # Prioritize Chamoli / Joshimath matches
    chamoli_items = [m for m in matching_items if district.lower() in f"{m[0]} {m[1]}".lower() or "joshimath" in f"{m[0]} {m[1]}".lower()]
    chosen = chamoli_items[0] if chamoli_items else matching_items[0]
    text_lower = f"{chosen[0]} {chosen[1]}".lower()

    # Whole words only: "scattered" or "covered" must not read as "red".
    color = "YELLOW"
    if re.search(r"\b(red|extremely|severe)\b", text_lower):
        color = "RED"
    elif re.search(r"\b(orange|very heavy|heavy snow\w*)\b", text_lower):
        color = "ORANGE"

    return IMDAdvisory(
        source="NDMA SACHET CAP (Uttarakhand)",
        status="ok",
        district=district,
        alert_color=color,
        headline=chosen[0][:140],
        details=chosen[1][:400],
        fetched_at=fetched,
        url=_official_link(chosen[2]),
    )


def _official_link(link: str) -> str:
    """Keep a scraped link only if it is an https link to SACHET or IMD; otherwise use IMD Dehradun."""
    try:
        parsed = urllib.parse.urlparse(link or "")
    except ValueError:
        parsed = None
    if parsed and parsed.scheme == "https" and parsed.hostname in {"sachet.ndma.gov.in", "mausam.imd.gov.in"}:
        return link
    return IMD_REGION_METADATA["dehradun_bulletin_url"]


def parse_imd_mausam_district_html(html_text: str, district: str = "Chamoli", fetched_at: Optional[str] = None) -> Optional[IMDAdvisory]:
    """Parse IMD Mausam public Uttarakhand district warning/nowcast HTML for Chamoli."""
    fetched = fetched_at or now_ist_iso()
    # Look for JS/JSON district object: { "title": "CHAMOLI", "id": "549", "color": "#008000", ... }
    pattern = re.compile(
        r'\{\s*"title"\s*:\s*"' + re.escape(district) + r'"[^}]*\}',
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(html_text)
    if not match:
        return None

    block = match.group(0)
    color_m = re.search(r'"color"\s*:\s*"([^"]+)"', block, re.IGNORECASE)
    text_m = re.search(r'"(?:balloonText|info)"\s*:\s*"([^"]+)"', block, re.IGNORECASE)
    hex_color = (color_m.group(1) if color_m else "").strip().lower()
    raw_text = (text_m.group(1) if text_m else "No warning")
    # Clean escaped slashes and HTML tags from balloonText
    cleaned = raw_text.replace(r"\/", "/")
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    color_map = {
        "#008000": "GREEN",
        "#00ff00": "GREEN",
        "green": "GREEN",
        "#ffff00": "YELLOW",
        "#ff0": "YELLOW",
        "yellow": "YELLOW",
        "#ffa500": "ORANGE",
        "orange": "ORANGE",
        "#ff0000": "RED",
        "red": "RED",
    }
    alert_color = color_map.get(hex_color, "UNKNOWN")
    if alert_color == "UNKNOWN":
        low = cleaned.lower()
        if "no warning" in low:
            alert_color = "GREEN"
        elif "red" in low:
            alert_color = "RED"
        elif "orange" in low:
            alert_color = "ORANGE"
        elif "yellow" in low or "warning" in low:
            alert_color = "YELLOW"

    if alert_color == "GREEN":
        headline = f"IMD {district}: No Weather Warning"
    else:
        headline = f"IMD {district} ({alert_color}): {cleaned[:110]}"

    return IMDAdvisory(
        source="IMD Dehradun / Mausam (Public)",
        status="ok",
        district=district,
        alert_color=alert_color,
        headline=headline,
        details=cleaned,
        fetched_at=fetched,
        url="https://mausam.imd.gov.in/dehradun/?lang=en",
    )


class IMDProvider:
    """Fetches IMD warnings via official IMD API (if token set) or public IMD Dehradun/Mausam feeds."""

    WARNING_DISTRICT_URL = "https://api.imd.gov.in/api/v1/warning_district"
    MAUSAM_UTTARAKHAND_WARNING_URL = "https://mausam.imd.gov.in/imd_latest/contents/districtwise-warning_mc.php?id=14"
    MAUSAM_UTTARAKHAND_NOWCAST_URL = "https://mausam.imd.gov.in/imd_latest/contents/districtwisewarnings_mc.php?id=14"

    def __init__(self, bearer_token: Optional[str] = None):
        self.bearer_token = bearer_token or os.environ.get("IMD_BEARER_TOKEN", "").strip() or None

    def fetch_advisory(self) -> IMDAdvisory:
        fetched = now_ist_iso()
        token_err = None
        if self.bearer_token:
            try:
                headers = {"Authorization": f"Bearer {self.bearer_token}"}
                data = _http_get_json(self.WARNING_DISTRICT_URL, headers=headers, timeout=10)
                advisory = self._parse_imd_district_warning(data, fetched)
                if advisory is not None:
                    return advisory
            except Exception as exc:
                token_err = str(exc)

        # Try official public IMD Uttarakhand district warning & nowcast pages
        public_err = None
        for url in (self.MAUSAM_UTTARAKHAND_WARNING_URL, self.MAUSAM_UTTARAKHAND_NOWCAST_URL):
            try:
                html_text = _http_get_text(url, timeout=12)
                advisory = parse_imd_mausam_district_html(html_text, district="Chamoli", fetched_at=fetched)
                if advisory is not None:
                    return advisory
            except Exception as exc:
                public_err = str(exc)

        # Fallback: public NDMA SACHET Uttarakhand CAP RSS feed
        try:
            feed_text = _http_get_text(IMD_REGION_METADATA["sachet_cap_rss_url"], timeout=20)
            try:
                return parse_sachet_cap_rss(feed_text, district="Chamoli", fetched_at=fetched)
            except ET.ParseError:
                return parse_sachet_html_feed(feed_text, district="Chamoli", fetched_at=fetched)
        except Exception as exc:
            detail_msg = (
                "Could not reach IMD Dehradun public district warnings or NDMA SACHET feed. "
                "Check internet connectivity or visit https://mausam.imd.gov.in/dehradun/?lang=en directly."
            )
            if token_err or public_err:
                detail_msg = f"IMD feed unavailable ({public_err or token_err}; CAP: {exc})."
            return IMDAdvisory(
                source="IMD Dehradun",
                status="error",
                district="Chamoli",
                alert_color="UNKNOWN",
                headline="IMD Live Feed Unavailable",
                details=detail_msg,
                fetched_at=fetched,
                url="https://mausam.imd.gov.in/dehradun/?lang=en",
                error_message=str(exc),
            )

    def _parse_imd_district_warning(self, data: Any, fetched: str) -> Optional[IMDAdvisory]:
        entries = data if isinstance(data, list) else data.get("data", []) if isinstance(data, dict) else []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            dist_name = str(entry.get("District") or entry.get("district") or "").lower()
            if "chamoli" in dist_name:
                raw_warn = str(entry.get("Day_1") or entry.get("warning") or "No Warning")
                color_raw = str(entry.get("Color") or entry.get("color") or "").upper()
                if color_raw not in {"GREEN", "YELLOW", "ORANGE", "RED"}:
                    lw = raw_warn.lower()
                    if "red" in lw or "heavy snow" in lw:
                        color_raw = "RED"
                    elif "orange" in lw:
                        color_raw = "ORANGE"
                    elif "yellow" in lw or "snow" in lw or "thunder" in lw:
                        color_raw = "YELLOW"
                    else:
                        color_raw = "GREEN"
                return IMDAdvisory(
                    source="IMD Official API",
                    status="ok",
                    district="Chamoli",
                    alert_color=color_raw,
                    headline=f"IMD Chamoli Bulletin: {raw_warn[:110]}",
                    details=json.dumps(entry, ensure_ascii=False)[:400],
                    fetched_at=fetched,
                    url=IMD_REGION_METADATA["dehradun_bulletin_url"],
                )
        return None


class SampleScenarioProvider:
    """Generates physically coherent multi-model Himalayan forecast scenarios for offline testing & demos."""

    SCENARIOS = {
        "western_disturbance": {
            "label": "Active Western Disturbance (Blizzard & Heavy Snow)",
            "imd_color": "ORANGE",
            "imd_headline": "IMD Orange Alert: Heavy Snowfall & Gusty Winds in Chamoli (>2,800 m)",
            "imd_details": "Active Western Disturbance over Garhwal Himalayas bringing moderate to heavy snowfall above 2,700 m with 50-65 km/h ridge gusts over the next 48 hours.",
        },
        "clear_window": {
            "label": "Post-Storm Clear Window (Crisp Packed Snow)",
            "imd_color": "GREEN",
            "imd_headline": "IMD Green: Dry & Cold Clear Skies over Chamoli",
            "imd_details": "Dry northwesterly flow; cold mornings at Khullara/Tali (-6°C to -9°C) with existing snowpack above 3,100 m and light winds.",
        },
        "rain_to_snow_transition": {
            "label": "Freezing-Line Drop (Wet Rain Turning to Ice/Snow)",
            "imd_color": "YELLOW",
            "imd_headline": "IMD Yellow Watch: Rain-to-Snow Transition & Icing Risk",
            "imd_details": "Freezing level dropping rapidly from 3,600 m to 2,650 m overnight; slippery slush and black ice risk across Akhrotghetta, Khullara, and Tali.",
        },
    }

    def generate_models(self, campsite: Campsite, scenario: str = "western_disturbance", forecast_days: int = 7) -> Dict[str, ModelForecast]:
        fetched = now_ist_iso()
        base_dt = datetime.now(IST).replace(minute=0, second=0, microsecond=0)
        elev_factor = max(0.0, (campsite.elevation_m - 2200) / 1600.0)

        results: Dict[str, ModelForecast] = {}
        model_biases = {
            "ecmwf_ifs025": {"snow_mult": 1.15, "temp_bias": -0.6, "wind_mult": 1.05},
            "gfs_seamless": {"snow_mult": 0.85, "temp_bias": 0.4, "wind_mult": 1.10},
            "icon_seamless": {"snow_mult": 1.02, "temp_bias": -0.2, "wind_mult": 0.95},
        }

        for model_id, model_label, provider_label in OPEN_METEO_MODELS:
            bias = model_biases[model_id]
            hourly: List[HourlyPoint] = []
            # Base accumulated snowpack at start of window
            if scenario == "western_disturbance":
                depth_cm = round(6.0 + elev_factor * 24.0, 1)
            elif scenario == "clear_window":
                depth_cm = round(4.0 + elev_factor * 30.0, 1)
            else:
                depth_cm = round(2.0 + elev_factor * 12.0, 1)

            total_hours = forecast_days * 24
            for h in range(total_hours):
                dt = base_dt + timedelta(hours=h)
                diurnal = math.sin((dt.hour - 8) / 24.0 * 2.0 * math.pi)
                # Base temperature cools ~6.5 C per 1000 m above 2,370 m
                lapse_temp = 5.0 - ((campsite.elevation_m - 2370) / 1000.0) * 6.5

                if scenario == "western_disturbance":
                    storm_wave = math.exp(-((h - 22) ** 2) / 180.0) + 0.55 * math.exp(-((h - 58) ** 2) / 200.0)
                    temp_c = round(lapse_temp - 4.5 + 3.2 * diurnal + bias["temp_bias"] - 1.8 * storm_wave, 1)
                    freezing_m = round(max(1800.0, 2650.0 + 280.0 * diurnal - 420.0 * storm_wave), 1)
                    precip_mm = round(max(0.0, storm_wave * (0.95 + 0.55 * elev_factor) * bias["snow_mult"]), 2)
                    if campsite.elevation_m >= freezing_m - 150:
                        snowfall_cm = round(precip_mm * 0.95, 2)
                        rain_mm = 0.0
                    else:
                        snowfall_cm = round(precip_mm * 0.2, 2)
                        rain_mm = round(precip_mm * 0.7, 2)
                    depth_cm = round(max(0.0, depth_cm + snowfall_cm * 0.72 - (0.04 if temp_c > 2.0 else 0.0)), 1)
                    wind_kmh = round((14.0 + 18.0 * elev_factor + 22.0 * storm_wave) * bias["wind_mult"], 1)
                    gusts_kmh = round(wind_kmh * 1.48, 1)
                    cloud = min(100.0, round(35.0 + 62.0 * storm_wave, 0))
                    wcode = 75 if snowfall_cm >= 1.5 else (73 if snowfall_cm >= 0.4 else (61 if rain_mm > 0.2 else 3))

                elif scenario == "clear_window":
                    temp_c = round(lapse_temp - 1.5 + 4.8 * diurnal + bias["temp_bias"], 1)
                    freezing_m = round(3150.0 + 420.0 * diurnal, 1)
                    precip_mm = 0.0
                    rain_mm = 0.0
                    snowfall_cm = 0.0
                    if temp_c > 3.0:
                        depth_cm = round(max(0.0, depth_cm - 0.08), 1)
                    wind_kmh = round((8.0 + 9.0 * elev_factor) * bias["wind_mult"], 1)
                    gusts_kmh = round(wind_kmh * 1.35, 1)
                    cloud = 15.0
                    wcode = 0 if cloud < 20 else 2

                else:  # rain_to_snow_transition
                    front = math.exp(-((h - 18) ** 2) / 140.0)
                    cooling_shift = min(1.0, h / 28.0)
                    freezing_m = round(3650.0 - 1050.0 * cooling_shift + 180.0 * diurnal, 1)
                    temp_c = round(lapse_temp + 1.5 - 5.2 * cooling_shift + 2.8 * diurnal + bias["temp_bias"], 1)
                    precip_mm = round(max(0.0, front * 2.4 * bias["snow_mult"]), 2)
                    if campsite.elevation_m >= freezing_m - 100:
                        snowfall_cm = round(precip_mm * 0.88, 2)
                        rain_mm = round(precip_mm * 0.1, 2)
                    else:
                        snowfall_cm = 0.0
                        rain_mm = precip_mm
                    depth_cm = round(max(0.0, depth_cm + snowfall_cm * 0.68), 1)
                    wind_kmh = round((12.0 + 14.0 * elev_factor + 14.0 * front) * bias["wind_mult"], 1)
                    gusts_kmh = round(wind_kmh * 1.45, 1)
                    cloud = min(100.0, round(25.0 + 70.0 * front, 0))
                    wcode = 73 if snowfall_cm > 0.3 else (63 if rain_mm > 0.4 else 2)

                apparent_c = round(temp_c - max(0.0, (wind_kmh - 5.0) * 0.18), 1)
                hourly.append(
                    HourlyPoint(
                        timestamp=dt.isoformat(),
                        temperature_c=temp_c,
                        apparent_temperature_c=apparent_c,
                        precipitation_mm=precip_mm,
                        rain_mm=rain_mm,
                        snowfall_cm=snowfall_cm,
                        snow_depth_cm=depth_cm,
                        wind_speed_kmh=wind_kmh,
                        wind_gusts_kmh=gusts_kmh,
                        freezing_level_m=freezing_m,
                        cloud_cover_pct=cloud,
                        weather_code=wcode,
                    )
                )

            # Build daily summaries from hourly
            by_day: Dict[str, List[HourlyPoint]] = {}
            for p in hourly:
                by_day.setdefault(p.timestamp[:10], []).append(p)
            daily: List[DailySummary] = []
            for d_str in sorted(by_day.keys()):
                pts = by_day[d_str]
                daily.append(
                    DailySummary(
                        date=d_str,
                        temp_min_c=min(p.temperature_c for p in pts if p.temperature_c is not None),
                        temp_max_c=max(p.temperature_c for p in pts if p.temperature_c is not None),
                        snowfall_sum_cm=round(sum(p.snowfall_cm or 0.0 for p in pts), 1),
                        precipitation_sum_mm=round(sum(p.precipitation_mm or 0.0 for p in pts), 1),
                        snow_depth_max_cm=max(p.snow_depth_cm or 0.0 for p in pts),
                        wind_gusts_max_kmh=max(p.wind_gusts_kmh or 0.0 for p in pts),
                        freezing_level_min_m=min(p.freezing_level_m or 9999.0 for p in pts),
                        weather_code=max((p.weather_code or 0) for p in pts),
                        **derived_daily_fields(pts),
                    )
                )

            results[model_id] = ModelForecast(
                model_id=model_id,
                model_label=model_label,
                provider=f"{provider_label} (Simulated)",
                campsite_id=campsite.id,
                fetched_at=fetched,
                status="simulated",
                grid_elevation_m=float(campsite.elevation_m),
                hourly=hourly,
                daily=daily,
            )

        return results

    def generate_imd(self, scenario: str = "western_disturbance") -> IMDAdvisory:
        cfg = self.SCENARIOS.get(scenario, self.SCENARIOS["western_disturbance"])
        return IMDAdvisory(
            source="IMD District Warning (Simulated)",
            status="simulated",
            district="Chamoli",
            alert_color=cfg["imd_color"],
            headline=cfg["imd_headline"],
            details=cfg["imd_details"],
            fetched_at=now_ist_iso(),
            url=IMD_REGION_METADATA["dehradun_bulletin_url"],
        )
