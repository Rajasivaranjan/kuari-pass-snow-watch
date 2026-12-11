"""Multi-model snow consensus analyzer and alert rule engine for Kuari Pass."""

from __future__ import annotations

import hashlib
import statistics
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple, Any

from .campsites import Campsite
from .models import HourlyPoint, IMDAdvisory, ModelForecast, SnowAlert
from .providers import now_ist_iso


DEFAULT_ALERT_RULES: Dict[str, float] = {
    "snow_watch_24h_cm": 5.0,
    "heavy_snow_24h_cm": 15.0,
    "snow_storm_72h_cm": 25.0,
    "deep_snow_depth_cm": 20.0,
    "blizzard_gust_kmh": 45.0,
    "extreme_cold_apparent_c": -12.0,
    "model_divergence_72h_cm": 12.0,
}


@dataclass
class EnsembleMetrics:
    campsite_id: str
    models_available: List[str]
    snowfall_24h_mean_cm: float
    snowfall_24h_max_cm: float
    snowfall_72h_min_cm: float
    snowfall_72h_mean_cm: float
    snowfall_72h_max_cm: float
    snowfall_7d_mean_cm: float
    current_snow_depth_cm: float
    peak_snow_depth_72h_cm: float
    min_temp_72h_c: Optional[float]
    min_apparent_temp_72h_c: Optional[float]
    max_wind_gust_72h_kmh: Optional[float]
    min_freezing_level_72h_m: Optional[float]
    max_precip_72h_mm: float
    model_spread_72h_cm: float
    model_agreement_pct: int
    per_model_72h_snow_cm: Dict[str, float]
    per_model_peak_depth_cm: Dict[str, float]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _sum_window(points: List[HourlyPoint], hours: int, attr: str) -> float:
    vals = [getattr(p, attr) for p in points[:hours] if getattr(p, attr) is not None]
    return round(sum(vals), 2) if vals else 0.0


def _max_window(points: List[HourlyPoint], hours: int, attr: str) -> Optional[float]:
    vals = [getattr(p, attr) for p in points[:hours] if getattr(p, attr) is not None]
    return round(max(vals), 1) if vals else None


def _min_window(points: List[HourlyPoint], hours: int, attr: str) -> Optional[float]:
    vals = [getattr(p, attr) for p in points[:hours] if getattr(p, attr) is not None]
    return round(min(vals), 1) if vals else None


def compute_ensemble_metrics(campsite: Campsite, model_forecasts: Dict[str, ModelForecast]) -> EnsembleMetrics:
    """Compute multi-model consensus & spread across ECMWF, GFS, and ICON."""
    healthy = [m for m in model_forecasts.values() if m.status in ("ok", "simulated") and m.hourly]
    if not healthy:
        return EnsembleMetrics(
            campsite_id=campsite.id,
            models_available=[],
            snowfall_24h_mean_cm=0.0,
            snowfall_24h_max_cm=0.0,
            snowfall_72h_min_cm=0.0,
            snowfall_72h_mean_cm=0.0,
            snowfall_72h_max_cm=0.0,
            snowfall_7d_mean_cm=0.0,
            current_snow_depth_cm=0.0,
            peak_snow_depth_72h_cm=0.0,
            min_temp_72h_c=None,
            min_apparent_temp_72h_c=None,
            max_wind_gust_72h_kmh=None,
            min_freezing_level_72h_m=None,
            max_precip_72h_mm=0.0,
            model_spread_72h_cm=0.0,
            model_agreement_pct=0,
            per_model_72h_snow_cm={},
            per_model_peak_depth_cm={},
        )

    sf24_list: List[float] = []
    sf72_list: List[float] = []
    sf7d_list: List[float] = []
    cur_depths: List[float] = []
    peak_depths: List[float] = []
    min_temps: List[float] = []
    min_app_temps: List[float] = []
    max_gusts: List[float] = []
    min_freezes: List[float] = []
    precip72_list: List[float] = []
    per_model_72h: Dict[str, float] = {}
    per_model_depth: Dict[str, float] = {}

    for m in healthy:
        pts = m.hourly
        s24 = _sum_window(pts, 24, "snowfall_cm")
        s72 = _sum_window(pts, 72, "snowfall_cm")
        s7d = _sum_window(pts, 168, "snowfall_cm")
        p72 = _sum_window(pts, 72, "precipitation_mm")
        sf24_list.append(s24)
        sf72_list.append(s72)
        sf7d_list.append(s7d)
        precip72_list.append(p72)
        per_model_72h[m.model_id] = round(s72, 1)

        cur_d = pts[0].snow_depth_cm if pts[0].snow_depth_cm is not None else 0.0
        cur_depths.append(cur_d)
        pk_d = _max_window(pts, 72, "snow_depth_cm")
        if pk_d is not None:
            peak_depths.append(pk_d)
            per_model_depth[m.model_id] = pk_d

        mt = _min_window(pts, 72, "temperature_c")
        if mt is not None:
            min_temps.append(mt)
        mat = _min_window(pts, 72, "apparent_temperature_c")
        if mat is not None:
            min_app_temps.append(mat)
        mg = _max_window(pts, 72, "wind_gusts_kmh")
        if mg is not None:
            max_gusts.append(mg)
        mf = _min_window(pts, 72, "freezing_level_m")
        if mf is not None:
            min_freezes.append(mf)

    # Agreement on whether meaningful snow (>= 2.0 cm over 72h) occurs
    snow_flags = [val >= 2.0 for val in sf72_list]
    majority_snow = sum(1 for f in snow_flags if f)
    agree_count = max(majority_snow, len(snow_flags) - majority_snow)
    agreement_pct = round((agree_count / len(snow_flags)) * 100)

    sf72_min = round(min(sf72_list), 1)
    sf72_max = round(max(sf72_list), 1)

    return EnsembleMetrics(
        campsite_id=campsite.id,
        models_available=[m.model_id for m in healthy],
        snowfall_24h_mean_cm=round(sum(sf24_list) / len(sf24_list), 1),
        snowfall_24h_max_cm=round(max(sf24_list), 1),
        snowfall_72h_min_cm=sf72_min,
        snowfall_72h_mean_cm=round(sum(sf72_list) / len(sf72_list), 1),
        snowfall_72h_max_cm=sf72_max,
        snowfall_7d_mean_cm=round(sum(sf7d_list) / len(sf7d_list), 1),
        current_snow_depth_cm=round(statistics.median(cur_depths), 1) if cur_depths else 0.0,
        peak_snow_depth_72h_cm=round(statistics.median(peak_depths), 1) if peak_depths else 0.0,
        min_temp_72h_c=round(statistics.median(min_temps), 1) if min_temps else None,
        min_apparent_temp_72h_c=round(statistics.median(min_app_temps), 1) if min_app_temps else None,
        max_wind_gust_72h_kmh=round(statistics.median(max_gusts), 1) if max_gusts else None,
        min_freezing_level_72h_m=round(statistics.median(min_freezes), 1) if min_freezes else None,
        max_precip_72h_mm=round(statistics.median(precip72_list), 1) if precip72_list else 0.0,
        model_spread_72h_cm=round(sf72_max - sf72_min, 1),
        model_agreement_pct=agreement_pct,
        per_model_72h_snow_cm=per_model_72h,
        per_model_peak_depth_cm=per_model_depth,
    )


def _alert_id(campsite_id: str, rule_code: str, date_key: str) -> str:
    raw = f"{campsite_id}:{rule_code}:{date_key}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def describe_snow_depth_plain(depth_cm: float) -> str:
    if depth_cm < 2.0:
        return "Bare trail (little to no snow)"
    if depth_cm < 10.0:
        return f"Light dusting (~{depth_cm:.0f} cm, boot-sole deep)"
    if depth_cm < 25.0:
        return f"Ankle-deep snow (~{depth_cm:.0f} cm)"
    if depth_cm < 50.0:
        return f"Shin-to-knee deep (~{depth_cm:.0f} cm)"
    return f"Deep snow (~{depth_cm:.0f} cm — waist/knee drifts)"


def describe_snowfall_plain(snow_cm: float) -> str:
    if snow_cm < 1.0:
        return "No fresh snow expected"
    if snow_cm < 5.0:
        return f"Light dusting (~{snow_cm:.0f} cm)"
    if snow_cm < 15.0:
        return f"Moderate snowfall (~{snow_cm:.0f} cm)"
    if snow_cm < 30.0:
        return f"Heavy snowfall (~{snow_cm:.0f} cm)"
    return f"Major snowstorm (~{snow_cm:.0f} cm)"


def describe_wind_plain(gust_kmh: Optional[float]) -> str:
    if gust_kmh is None:
        return "Wind data unavailable"
    if gust_kmh < 25:
        return f"Calm to gentle breeze (up to {gust_kmh:.0f} km/h)"
    if gust_kmh < 45:
        return f"Breezy on open meadows (gusts {gust_kmh:.0f} km/h)"
    if gust_kmh < 70:
        return f"Strong mountain winds (gusts {gust_kmh:.0f} km/h)"
    return f"Dangerous storm gusts ({gust_kmh:.0f} km/h — unsafe on ridges)"


def describe_cold_plain(apparent_c: Optional[float], air_c: Optional[float]) -> str:
    val = apparent_c if apparent_c is not None else air_c
    if val is None:
        return "Temperature data unavailable"
    if val >= 2:
        return f"Cool & comfortable ({val:.0f}°C feels-like)"
    if val >= -5:
        return f"Chilly night ({val:.0f}°C feels-like — wear fleece & light down)"
    if val >= -12:
        return f"Freezing cold ({val:.0f}°C feels-like — warm down jacket & -10°C bag)"
    return f"Bitterly cold ({val:.0f}°C feels-like — high frostbite/chill risk)"


def evaluate_campsite_alerts(
    campsite: Campsite,
    metrics: EnsembleMetrics,
    imd: Optional[IMDAdvisory] = None,
    rules: Optional[Dict[str, float]] = None,
    triggered_at: Optional[str] = None,
) -> Tuple[List[SnowAlert], Dict[str, Any]]:
    """Evaluate snow & weather rules for a campsite and return (alerts, readiness_summary)."""
    cfg = {**DEFAULT_ALERT_RULES, **(rules or {})}
    ts = triggered_at or now_ist_iso()
    date_key = ts[:10]
    alerts: List[SnowAlert] = []
    gear: List[str] = []

    if not metrics.models_available:
        return [], {
            "level": "UNKNOWN",
            "badge_label": "Offline",
            "score": 0,
            "summary": "Could not reach weather servers. Check your internet connection or choose a Preview Scenario.",
            "plain": {
                "badge_label": "Offline",
                "snow_3day_text": "Weather data unavailable",
                "snow_ground_text": "Weather data unavailable",
                "cold_text": "Weather data unavailable",
                "wind_text": "Weather data unavailable",
            },
            "gear_checklist": ["Check live forecast before starting your trek"],
        }

    # 1. 24h Snowfall Watch / Heavy Snow Warning
    if metrics.snowfall_24h_max_cm >= cfg["heavy_snow_24h_cm"]:
        supporting = [mid for mid, v in metrics.per_model_72h_snow_cm.items() if v >= cfg["heavy_snow_24h_cm"]]
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "HEAVY_SNOWFALL_24H", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="HEAVY_SNOWFALL_24H",
                severity="WARNING",
                title=f"Heavy Snowfall Warning at {campsite.name}",
                message=(
                    f"Models project up to {metrics.snowfall_24h_max_cm:.1f} cm new snow in 24h "
                    f"(ensemble mean {metrics.snowfall_24h_mean_cm:.1f} cm) at {campsite.elevation_m} m."
                ),
                gear_advice="Delay summit push; reinforce tent guylines; snow shovels, gaiters & crampons/microspikes required.",
                triggered_at=ts,
                models_supporting=supporting or metrics.models_available,
                metrics={"snowfall_24h_max_cm": metrics.snowfall_24h_max_cm, "snowfall_24h_mean_cm": metrics.snowfall_24h_mean_cm},
            )
        )
        gear.extend(["Gaiters", "Microspikes / Crampons", "Snow Shovel (Camp)", "4-Season Tent Check"])
    elif metrics.snowfall_24h_max_cm >= cfg["snow_watch_24h_cm"]:
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "FRESH_SNOW_WATCH_24H", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="FRESH_SNOW_WATCH_24H",
                severity="WATCH",
                title=f"Fresh Snow Watch at {campsite.name}",
                message=(
                    f"Expect {metrics.snowfall_24h_mean_cm:.1f}–{metrics.snowfall_24h_max_cm:.1f} cm fresh snow "
                    f"within the next 24h ({campsite.itinerary_day})."
                ),
                gear_advice="Pack waterproof gaiters, microspikes, and waterproof shell layers; expect slippery forest trails.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"snowfall_24h_max_cm": metrics.snowfall_24h_max_cm},
            )
        )
        gear.extend(["Waterproof Gaiters", "Microspikes", "Hardshell Jacket & Pants"])

    # 2. 72h Multi-day Snow Storm Accumulation
    if metrics.snowfall_72h_mean_cm >= cfg["snow_storm_72h_cm"]:
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "SNOW_STORM_72H", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="SNOW_STORM_72H",
                severity="WARNING",
                title=f"72h Multi-Day Snow Storm at {campsite.name}",
                message=(
                    f"72-hour cumulative snowfall ensemble mean is {metrics.snowfall_72h_mean_cm:.1f} cm "
                    f"(range {metrics.snowfall_72h_min_cm:.1f}–{metrics.snowfall_72h_max_cm:.1f} cm)."
                ),
                gear_advice="High trail-breaking effort and route-finding risk between Khullara, Tali & Kuari Pass; keep buffer days.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"snowfall_72h_mean_cm": metrics.snowfall_72h_mean_cm},
            )
        )

    # 3. Blizzard / Whiteout Risk on Meadow & Ridge Camps
    if (
        metrics.max_wind_gust_72h_kmh is not None
        and metrics.max_wind_gust_72h_kmh >= cfg["blizzard_gust_kmh"]
        and metrics.snowfall_72h_max_cm >= 3.0
    ):
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "BLIZZARD_WHITEOUT", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="BLIZZARD_WHITEOUT",
                severity="WARNING",
                title=f"Blizzard & Whiteout Gust Risk ({campsite.exposure.title()})",
                message=(
                    f"Wind gusts up to {metrics.max_wind_gust_72h_kmh:.0f} km/h coinciding with blowing snow "
                    f"at {campsite.name} ({campsite.elevation_m} m)."
                ),
                gear_advice="Avoid exposed Kuari Pass ridge & Gorson traverse during peak gusts; carry ski goggles & GPS track.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"max_wind_gust_72h_kmh": metrics.max_wind_gust_72h_kmh},
            )
        )
        gear.extend(["UV Ski Goggles", "Balaclava & Windproof Mittens", "Offline GPX Track"])

    # 4. Deep Snowpack Advisory
    if metrics.peak_snow_depth_72h_cm >= cfg["deep_snow_depth_cm"]:
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "DEEP_SNOWPACK", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="DEEP_SNOWPACK",
                severity="ADVISORY",
                title=f"Deep Snowpack on Trail ({metrics.peak_snow_depth_72h_cm:.0f} cm)",
                message=(
                    f"Accumulated snow depth reaches {metrics.peak_snow_depth_72h_cm:.1f} cm "
                    f"(currently {metrics.current_snow_depth_cm:.1f} cm) at {campsite.name}."
                ),
                gear_advice="High-ankle waterproof boots, gaiters, microspikes, and trekking poles with snow baskets required.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"peak_snow_depth_72h_cm": metrics.peak_snow_depth_72h_cm},
            )
        )
        gear.extend(["Snow Baskets on Poles", "High-Ankle Waterproof Boots", "Microspikes"])

    # 5. Freezing-Line Crossing (Rain / Slush turning to Snow & Black Ice)
    if (
        metrics.min_freezing_level_72h_m is not None
        and metrics.min_freezing_level_72h_m <= campsite.elevation_m + 150
        and metrics.max_precip_72h_mm >= 4.0
    ):
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "FREEZING_LINE_CROSSING", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="FREEZING_LINE_CROSSING",
                severity="ADVISORY",
                title=f"Freezing-Line Drop & Ice Risk at {campsite.name}",
                message=(
                    f"0°C freezing level drops to {metrics.min_freezing_level_72h_m:.0f} m "
                    f"(campsite at {campsite.elevation_m} m) with {metrics.max_precip_72h_mm:.1f} mm of rain and snow (as water) "
                    f"in 72h: expect wet snow turning to ice."
                ),
                gear_advice="Beware black ice on shaded oak/rhododendron sections and dawn Khullara climbs; keep microspikes accessible.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"min_freezing_level_72h_m": metrics.min_freezing_level_72h_m},
            )
        )
        gear.append("Accessible Microspikes (Daypack Top)")

    # 6. Subzero Cold / Wind-Chill Advisory
    if (
        metrics.min_apparent_temp_72h_c is not None
        and metrics.min_apparent_temp_72h_c <= cfg["extreme_cold_apparent_c"]
    ):
        sev = "WARNING" if metrics.min_apparent_temp_72h_c <= -22.0 else "ADVISORY"
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "EXTREME_COLD", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="EXTREME_COLD",
                severity=sev,
                title=f"Subzero Wind-Chill ({metrics.min_apparent_temp_72h_c:.1f}°C feels-like)",
                message=(
                    f"Feels-like temperature drops to {metrics.min_apparent_temp_72h_c:.1f}°C "
                    f"(air temp {metrics.min_temp_72h_c:.1f}°C) at {campsite.name}."
                ),
                gear_advice="Carry -10°C/-15°C comfort sleeping bag, insulated Nalgene/thermos, and keep batteries inside sleeping bag.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"min_apparent_temp_72h_c": metrics.min_apparent_temp_72h_c},
            )
        )
        gear.extend(["-12°C Sleeping Bag + Liner", "Down Belay Jacket", "Insulated Water Bottle"])

    # 7. Model Divergence (ECMWF vs GFS vs ICON spread)
    if metrics.model_spread_72h_cm >= cfg["model_divergence_72h_cm"]:
        alerts.append(
            SnowAlert(
                id=_alert_id(campsite.id, "MODEL_DIVERGENCE", date_key),
                campsite_id=campsite.id,
                campsite_name=campsite.name,
                rule_code="MODEL_DIVERGENCE",
                severity="WATCH",
                title=f"ECMWF / GFS / ICON Forecast Divergence ({metrics.model_spread_72h_cm:.1f} cm spread)",
                message=(
                    f"Models disagree on 72h snowfall at {campsite.name}: "
                    + ", ".join(f"{k.split('_')[0].upper()} {v:.1f} cm" for k, v in metrics.per_model_72h_snow_cm.items())
                    + ". Monitor next 12h model run."
                ),
                gear_advice="Prepare for the upper-bound snow scenario and re-check forecast before leaving Joshimath/Karchi.",
                triggered_at=ts,
                models_supporting=metrics.models_available,
                metrics={"model_spread_72h_cm": metrics.model_spread_72h_cm},
            )
        )

    # 8. IMD Official District Alert (Chamoli) — optionally emitted once at route level
    # (still factored into every campsite's readiness level & safety score below)
    if imd and imd.alert_color in ("YELLOW", "ORANGE", "RED"):
        if campsite.id == "khullara":
            sev = "WARNING" if imd.alert_color in ("ORANGE", "RED") else "ADVISORY"
            alerts.append(
                SnowAlert(
                    id=_alert_id("chamoli_region", f"IMD_{imd.alert_color}", date_key),
                    campsite_id=campsite.id,
                    campsite_name="Chamoli / Kuari Pass Corridor",
                    rule_code=f"IMD_{imd.alert_color}",
                    severity=sev,
                    title=f"IMD {imd.alert_color} Alert — Chamoli District",
                    message=imd.headline,
                    gear_advice="Cross-check local forest checkpost & Joshimath road advisories before moving camp.",
                    triggered_at=ts,
                    models_supporting=["imd"],
                    metrics={"imd_color": imd.alert_color},
                )
            )

    # Compute overall readiness level & score (100 = ideal calm window, 0 = severe storm)
    severities = {a.severity for a in alerts}
    if imd and imd.alert_color in ("ORANGE", "RED"):
        severities.add("WARNING")
    elif imd and imd.alert_color == "YELLOW":
        severities.add("ADVISORY")
    if "WARNING" in severities:
        level = "WARNING"
    elif "ADVISORY" in severities:
        level = "ADVISORY"
    elif "WATCH" in severities:
        level = "WATCH"
    else:
        level = "CLEAR"

    penalty = 0.0
    penalty += min(45.0, metrics.snowfall_72h_mean_cm * 1.4)
    penalty += min(25.0, max(0.0, (metrics.max_wind_gust_72h_kmh or 0.0) - 20.0) * 0.7)
    if metrics.min_apparent_temp_72h_c is not None and metrics.min_apparent_temp_72h_c < -5.0:
        penalty += min(15.0, abs(metrics.min_apparent_temp_72h_c + 5.0) * 1.1)
    if imd and imd.alert_color == "ORANGE":
        penalty += 12.0
    elif imd and imd.alert_color == "RED":
        penalty += 22.0
    score = max(5, min(100, round(100.0 - penalty)))

    if not gear:
        gear = ["Standard 3-Layer Trekking Kit", "Fleece / Light Down", "Trekking Poles"]
    # Deduplicate preserving order
    seen_g = set()
    unique_gear = [g for g in gear if not (g in seen_g or seen_g.add(g))]

    summary_map = {
        "CLEAR": "Good conditions to trek. Trail looks dry and manageable.",
        "WATCH": "Light snow or shifting weather ahead. Pack traction and rain/snow shells.",
        "ADVISORY": "Challenging winter conditions (bitter cold, icy trails, or deep snow). Proper winter gear required.",
        "WARNING": "Unsafe mountain weather (heavy snow, extreme gusts, or severe cold). Delay summit push or hold at camp.",
    }
    badge_label_map = {
        "CLEAR": "Good to Go",
        "WATCH": "Stay Alert",
        "ADVISORY": "Winter Caution",
        "WARNING": "Unsafe / Hold",
    }

    plain_summary = {
        "badge_label": badge_label_map[level],
        "snow_3day_text": describe_snowfall_plain(metrics.snowfall_72h_mean_cm),
        "snow_ground_text": describe_snow_depth_plain(metrics.peak_snow_depth_72h_cm),
        "cold_text": describe_cold_plain(metrics.min_apparent_temp_72h_c, metrics.min_temp_72h_c),
        "wind_text": describe_wind_plain(metrics.max_wind_gust_72h_kmh),
    }

    return alerts, {
        "level": level,
        "badge_label": badge_label_map[level],
        "score": score,
        "summary": summary_map[level],
        "plain": plain_summary,
        "gear_checklist": unique_gear,
    }
