"""Data models for Snow Watch multi-model forecasts and alerts."""

from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any


@dataclass
class HourlyPoint:
    timestamp: str  # ISO 8601 local timestamp (Asia/Kolkata)
    temperature_c: Optional[float] = None
    apparent_temperature_c: Optional[float] = None
    precipitation_mm: Optional[float] = None
    rain_mm: Optional[float] = None
    snowfall_cm: Optional[float] = None
    snow_depth_cm: Optional[float] = None
    wind_speed_kmh: Optional[float] = None
    wind_gusts_kmh: Optional[float] = None
    freezing_level_m: Optional[float] = None
    cloud_cover_pct: Optional[float] = None
    weather_code: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DailySummary:
    date: str
    temp_min_c: Optional[float] = None
    temp_max_c: Optional[float] = None
    snowfall_sum_cm: Optional[float] = None
    precipitation_sum_mm: Optional[float] = None
    snow_depth_max_cm: Optional[float] = None
    wind_gusts_max_kmh: Optional[float] = None
    freezing_level_min_m: Optional[float] = None
    weather_code: Optional[int] = None
    # Derived from hourly data (None when the model does not provide the variable)
    rain_sum_mm: Optional[float] = None
    apparent_temp_min_c: Optional[float] = None
    snow_depth_end_cm: Optional[float] = None
    # Hours of the local day (0-24) with a snowfall value; < 20 means the model does not cover the whole day
    hours_covered: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ModelForecast:
    model_id: str          # e.g., "ecmwf_ifs025", "gfs_seamless", "icon_seamless"
    model_label: str       # Human-readable name
    provider: str          # e.g., "ECMWF via Open-Meteo"
    campsite_id: str
    fetched_at: str
    status: str = "ok"     # "ok" | "error" | "simulated"
    error_message: Optional[str] = None
    grid_elevation_m: Optional[float] = None
    hourly: List[HourlyPoint] = field(default_factory=list)
    daily: List[DailySummary] = field(default_factory=list)
    # Model estimates for the days BEFORE today (what already fell), oldest first
    past_daily: List[DailySummary] = field(default_factory=list)

    def to_dict(self, hourly_limit: Optional[int] = None) -> Dict[str, Any]:
        """Serialize; `hourly_limit` trims hourly points to keep stored snapshots small."""
        hourly = self.hourly if hourly_limit is None else self.hourly[:hourly_limit]
        return {
            "model_id": self.model_id,
            "model_label": self.model_label,
            "provider": self.provider,
            "campsite_id": self.campsite_id,
            "fetched_at": self.fetched_at,
            "status": self.status,
            "error_message": self.error_message,
            "grid_elevation_m": self.grid_elevation_m,
            "hourly": [h.to_dict() for h in hourly],
            "daily": [d.to_dict() for d in self.daily],
            "past_daily": [d.to_dict() for d in self.past_daily],
        }


@dataclass
class IMDAdvisory:
    source: str             # "IMD Official API" | "NDMA SACHET CAP (Uttarakhand)" | "Unavailable"
    status: str             # "ok" | "not_configured" | "error" | "simulated"
    district: str
    alert_color: str        # "GREEN" | "YELLOW" | "ORANGE" | "RED" | "UNKNOWN"
    headline: str
    details: str
    fetched_at: str
    valid_until: Optional[str] = None
    url: Optional[str] = None
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SnowAlert:
    id: str
    campsite_id: str
    campsite_name: str
    rule_code: str          # e.g., "HEAVY_SNOWFALL", "BLIZZARD_RIDGE", "FREEZING_LINE"
    severity: str           # "WATCH" | "ADVISORY" | "WARNING"
    title: str
    message: str
    gear_advice: str
    triggered_at: str
    models_supporting: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    acknowledged: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
