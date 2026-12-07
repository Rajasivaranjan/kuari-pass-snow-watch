"""Extra official information for Chamoli district (Kuari Pass) from IMD and NDMA SACHET.

Sources (public web pages, no API key):
  * IMD district-wise warnings for the next 5 days (MC Dehradun page, district id 549 = Chamoli)
  * IMD district-wise nowcast (next ~3 hours)
  * IMD 7-day forecast for Joshimath town (pilgrimage map)
  * IMD measured district rainfall for Chamoli (24 h to 08:30 IST, latest day only)
  * NDMA SACHET CAP alerts (IMD / Uttarakhand SDMA) whose area covers the trek

These are undocumented pages that can change without notice, so every parser returns None or
an empty list on unexpected input and every fetch is cached and fails soft.
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_cls
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .campsites import KUARI_PASS_CAMPSITES
from .providers import IST, _http_get_text, now_ist_iso

CHAMOLI_ID = "549"
CHAMOLI_TITLE = "CHAMOLI"

WARNING_URL = "https://mausam.imd.gov.in/imd_latest/contents/districtwise-warning_mc.php?id=14"
NOWCAST_URL = "https://mausam.imd.gov.in/imd_latest/contents/districtwisewarnings_mc.php?id=14"
RAINFALL_URL = "https://mausam.imd.gov.in/responsive/rainfallinformation.php"
JOSHIMATH_FORECAST_URL = "https://mausam.imd.gov.in/responsive/LIP/pilgrimage_fcwr.php?id=Joshimath"
DISTRICT_FORECAST_PDF_URL = "https://mausam.imd.gov.in/dehradun/mcdata/DISTRICT_FORECAST.pdf"
DEHRADUN_PAGE_URL = "https://mausam.imd.gov.in/dehradun/"
SACHET_LIST_URL = "https://sachet.ndma.gov.in/cap_public_website/rss/rss_uttarakhand.xml"
SACHET_CAP_URL = "https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier={id}"
SACHET_POLYGON_URL = "https://sachet.ndma.gov.in/cap_public_website/FetchPolygonXMLFile?identifier={id}"

IMD_COLORS = {
    "#008000": "GREEN",
    "#00ff00": "GREEN",
    "#ffff00": "YELLOW",
    "#ff0": "YELLOW",
    "#ffa500": "ORANGE",
    "#ff0000": "RED",
    "#f00": "RED",
}
_MONTHS = {
    name: i
    for i, name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"],
        start=1,
    )
}
# Words that tie an alert to the trek area (English and Hindi)
_AREA_WORDS = ("chamoli", "चमोली", "joshimath", "जोशीमठ", "auli", "औली")


# ----------------------------------------------------------------------------- helpers
def extract_json_array(text: str, key: str = '"areas"') -> List[Any]:
    """Return the JSON array that follows `key` in a page (string-aware bracket matching)."""
    i = text.find(key)
    if i < 0:
        return []
    j = text.find("[", i)
    if j < 0:
        return []
    depth = 0
    in_str = False
    escaped = False
    for k in range(j, len(text)):
        ch = text[k]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    value = json.loads(text[j : k + 1])
                except ValueError:
                    return []
                return value if isinstance(value, list) else []
    return []


def find_district(areas: Sequence[Any], district_id: str = CHAMOLI_ID, title: str = CHAMOLI_TITLE) -> Optional[Dict[str, Any]]:
    for area in areas:
        if not isinstance(area, dict):
            continue
        if str(area.get("id", "")).strip() == district_id or str(area.get("title", "")).strip().upper() == title:
            return area
    return None


def clean_text(fragment: str) -> str:
    """HTML fragment -> plain text on one line."""
    s = str(fragment or "").replace("<\\/", "</")
    s = re.sub(r"<\s*/?\s*br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def color_name(hex_color: Any) -> str:
    return IMD_COLORS.get(str(hex_color or "").strip().lower(), "UNKNOWN")


def _month_date(text: str) -> Optional[str]:
    """'December 7, 2026' -> '2026-12-07'."""
    m = re.match(r"\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})", text or "")
    if not m or m.group(1).lower() not in _MONTHS:
        return None
    try:
        return date_cls(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()
    except ValueError:
        return None


def _day_month_near(text: str, today: date_cls) -> Optional[str]:
    """'7th December, Monday' -> ISO date in the year that puts it closest to `today`."""
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)", text or "")
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    day, month = int(m.group(1)), _MONTHS[m.group(2).lower()]
    best = None
    for year in (today.year - 1, today.year, today.year + 1):
        try:
            cand = date_cls(year, month, day)
        except ValueError:
            continue
        if best is None or abs((cand - today).days) < abs((best - today).days):
            best = cand
    return best.isoformat() if best else None


def point_in_polygon(lat: float, lon: float, polygon: Sequence[Tuple[float, float]]) -> bool:
    """Ray casting; polygon is a list of (lat, lon)."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / ((yj - yi) or 1e-15) + xi
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


# ----------------------------------------------------------------------------- page parsers
def parse_warning_page(text: str) -> Optional[Dict[str, Any]]:
    """One day of the IMD district-wise warning page -> Chamoli's warning for that day."""
    area = find_district(extract_json_array(text))
    if area is None:
        return None
    m_day = re.search(r'var check="(Day_\d)"', text)
    day_key = m_day.group(1) if m_day else "Day_1"
    dates = {k: _month_date(v) for k, v in re.findall(r'value="(Day_\d)"[^>]*>\s*([A-Za-z]+ \d{1,2}, \d{4})', text)}
    balloon = str(area.get("balloonText") or "")
    hazards = [clean_text(h) for _, h in re.findall(r"warning_images/(\d+)\.png[^>]*>\s*<p>([^<]+)</p>", balloon)]
    issued = re.search(r"Updated on:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", balloon)
    summary = clean_text(re.sub(r"<p>\s*Updated on:[^<]*</p>", " ", balloon))
    summary = re.sub(r"^\s*CHAMOLI\s*:?\s*", "", summary, flags=re.I).strip()
    if hazards:
        summary = ", ".join(hazards)
    return {
        "day": day_key,
        "date": dates.get(day_key),
        "color": color_name(area.get("color")),
        "hazards": hazards,
        "summary": summary or "No warning",
        "issued": issued.group(1) if issued else None,
    }


def parse_nowcast_page(text: str) -> Optional[Dict[str, Any]]:
    """IMD district-wise nowcast page -> Chamoli's nowcast (next ~3 hours)."""
    area = find_district(extract_json_array(text))
    if area is None:
        return None
    plain = clean_text(area.get("info") or area.get("balloonText") or "")
    plain = re.sub(r"^\s*CHAMOLI\s*", "", plain, flags=re.I)
    m = re.search(
        r"Time of issue:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})\s*([0-9]{1,4})\s*Hrs\s*Valid upto:\s*([0-9]{1,4})\s*Hrs",
        plain,
        re.I,
    )
    summary = plain.split("Time of issue")[0].strip() or "No warning"

    def hhmm(v: str) -> str:
        v = v.zfill(4)
        return f"{v[:2]}:{v[2:]}"

    return {
        "color": color_name(area.get("color")),
        "summary": summary,
        "issue_date": m.group(1) if m else None,
        "issued_at": hhmm(m.group(2)) if m else None,
        "valid_until": hhmm(m.group(3)) if m else None,
    }


def parse_rainfall_page(text: str) -> Optional[Dict[str, Any]]:
    """IMD district rainfall page -> Chamoli's measured district-average rainfall (latest day)."""
    area = find_district(extract_json_array(text))
    if area is None:
        return None
    bt = clean_text(area.get("balloonText") or "")
    d = re.search(r"Date\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", bt)
    actual = re.search(r"Actual\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*mm", bt)
    normal = re.search(r"Normal\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*mm", bt)
    if not d:
        return None
    period = re.search(
        r"Rainfall Recorded from\s*(\d{4})\s*hrs of\s*(\d{2})-(\d{2})-(\d{4})\s*to\s*(\d{4})\s*hrs of\s*(\d{2})-(\d{2})-(\d{4})",
        text,
    )
    period_text = None
    if period:
        g = period.groups()
        period_text = f"{g[0][:2]}:{g[0][2:]} IST {g[3]}-{g[2]}-{g[1]} to {g[4][:2]}:{g[4][2:]} IST {g[7]}-{g[6]}-{g[5]}"
    return {
        "date": d.group(1),
        "actual_mm": float(actual.group(1)) if actual else None,
        "normal_mm": float(normal.group(1)) if normal else None,
        "period": period_text,
    }


def parse_joshimath_forecast(text: str, today: Optional[date_cls] = None) -> List[Dict[str, Any]]:
    """IMD pilgrimage-map fragment -> 7-day forecast rows for Joshimath town."""
    ref = today or datetime.now(IST).date()
    rows = re.findall(
        r"<tr>\s*<td>([^<]+)</td>\s*<td[^>]*>\s*<strong[^>]*>\s*(-?[0-9.]+)\s*</strong>\s*\|\s*<strong[^>]*>\s*(-?[0-9.]+)\s*</strong>.*?<em>([^<]*)</em>",
        text,
        re.S,
    )
    out = []
    for date_text, tmin, tmax, remark in rows:
        iso = _day_month_near(date_text, ref)
        if not iso:
            continue
        try:
            out.append({"date": iso, "min_c": float(tmin), "max_c": float(tmax), "remarks": clean_text(remark)})
        except ValueError:
            continue
    return out


def parse_sachet_list(text: str) -> List[Dict[str, Any]]:
    """SACHET state feed -> [{id, title, published}]. Handles the current HTML list and real RSS."""
    items: List[Dict[str, Any]] = []
    pattern = re.compile(
        r'<a href="(?:https?://sachet\.ndma\.gov\.in)?/cap_public_website/FetchXMLFile\?identifier=(\d+)">(.*?)</a>'
        r'.*?<span class="comments">([^<]+)</span>',
        re.S,
    )
    for ident, title, published in pattern.findall(text):
        items.append({"id": ident, "title": clean_text(title), "published": _rfc2822_to_ist(published)})
    if items:
        return items
    try:  # a real RSS feed, if SACHET restores it
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    for item in root.iter("item"):
        link = item.findtext("link") or ""
        m = re.search(r"identifier=(\d+)", link)
        if not m:
            continue
        items.append({
            "id": m.group(1),
            "title": clean_text(item.findtext("title") or ""),
            "published": _rfc2822_to_ist(item.findtext("pubDate") or ""),
        })
    return items


def _rfc2822_to_ist(value: str) -> Optional[str]:
    try:
        return parsedate_to_datetime(value.strip()).astimezone(IST).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, IndexError):
        return None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_cap_alert(xml_text: str) -> Dict[str, Any]:
    """CAP 1.2 XML -> the fields we show (namespace-agnostic)."""
    root = ET.fromstring(xml_text)
    found: Dict[str, str] = {}
    wanted = {"identifier", "sender", "sent", "event", "urgency", "severity", "certainty", "effective", "onset",
              "expires", "senderName", "headline", "description", "instruction", "areaDesc"}
    for el in root.iter():
        name = _local_name(el.tag)
        if name in wanted and name not in found and el.text and el.text.strip():
            found[name] = el.text.strip()
    polygons = parse_polygons(xml_text)
    return {
        "event": found.get("event"),
        "severity": found.get("severity"),
        "urgency": found.get("urgency"),
        "certainty": found.get("certainty"),
        "effective": found.get("effective") or found.get("onset") or found.get("sent"),
        "expires": found.get("expires"),
        "headline": found.get("headline"),
        "description": found.get("description"),
        "sender": found.get("senderName") or found.get("sender"),
        "area": found.get("areaDesc"),
        "polygons": polygons,
    }


def parse_polygons(xml_text: str) -> List[List[Tuple[float, float]]]:
    """Every <polygon> ('lat,lon lat,lon ...') in a CAP or SACHET polygon XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    polygons = []
    for el in root.iter():
        if _local_name(el.tag) != "polygon" or not el.text:
            continue
        pts = []
        for pair in el.text.split():
            try:
                lat_s, lon_s = pair.split(",")[:2]
                pts.append((float(lat_s), float(lon_s)))
            except ValueError:
                continue
        if len(pts) >= 3:
            polygons.append(pts)
    return polygons


def campsites_inside(polygons: Sequence[Sequence[Tuple[float, float]]]) -> List[str]:
    return [c.id for c in KUARI_PASS_CAMPSITES if any(point_in_polygon(c.latitude, c.longitude, p) for p in polygons)]


# ----------------------------------------------------------------------------- provider
class IMDExtrasProvider:
    """Fetches and caches the extra IMD / SACHET information. All methods fail soft."""

    TTL = {"warnings": 2 * 3600, "nowcast": 20 * 60, "rainfall": 3 * 3600, "joshimath": 3 * 3600, "sachet": 30 * 60}
    ERROR_TTL = 10 * 60

    def __init__(self, fetch_text: Optional[Callable[[str], str]] = None):
        self._fetch = fetch_text or (lambda url: _http_get_text(url, timeout=30))
        self._cache: Dict[str, Tuple[float, float, Any]] = {}
        self._alert_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _cached(self, key: str, ttl: float, loader: Callable[[], Any]) -> Any:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < hit[1]:
                return hit[2]
        try:
            value, keep = loader(), ttl
        except Exception as exc:  # network error, layout change...
            value, keep = {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}, self.ERROR_TTL
        with self._lock:
            self._cache[key] = (now, keep, value)
        return value

    # -- individual sources
    def warnings(self) -> Any:
        def load():
            urls = [WARNING_URL] + [f"{WARNING_URL}&day=Day_{n}" for n in range(2, 6)]
            with ThreadPoolExecutor(max_workers=3) as pool:
                pages = list(pool.map(self._safe_fetch, urls))
            days = [parse_warning_page(p) if p else None for p in pages]
            got = [d for d in days if d]
            if not got:
                raise ValueError("Chamoli not found on the IMD warning pages")
            return got
        return self._cached("warnings", self.TTL["warnings"], load)

    def nowcast(self) -> Any:
        return self._cached("nowcast", self.TTL["nowcast"], lambda: parse_nowcast_page(self._fetch(NOWCAST_URL)))

    def rainfall(self) -> Any:
        return self._cached("rainfall", self.TTL["rainfall"], lambda: parse_rainfall_page(self._fetch(RAINFALL_URL)))

    def joshimath_forecast(self) -> Any:
        return self._cached("joshimath", self.TTL["joshimath"], lambda: parse_joshimath_forecast(self._fetch(JOSHIMATH_FORECAST_URL)))

    def recent_alerts(self, days: int = 7) -> Any:
        def load():
            items = parse_sachet_list(self._fetch(SACHET_LIST_URL))
            cutoff = (datetime.now(IST) - timedelta(days=days)).isoformat()
            recent = [it for it in items if it.get("published") and it["published"] >= cutoff]
            out = []
            for it in recent:
                detail = self._alert_detail(it["id"])
                text = f"{it['title']} {detail.get('headline') or ''} {detail.get('description') or ''}".lower()
                inside = detail.get("camps_inside") or []
                if not inside and not any(w in text for w in _AREA_WORDS):
                    continue
                out.append({
                    "id": it["id"],
                    "title": it["title"],
                    "published": it["published"],
                    "event": detail.get("event"),
                    "severity": detail.get("severity"),
                    "effective": detail.get("effective"),
                    "expires": detail.get("expires"),
                    "sender": detail.get("sender"),
                    "camps_inside": inside,
                    "url": SACHET_CAP_URL.format(id=it["id"]),
                })
            return out
        return self._cached("sachet", self.TTL["sachet"], load)

    def _alert_detail(self, ident: str) -> Dict[str, Any]:
        with self._lock:
            if ident in self._alert_cache:
                return self._alert_cache[ident]
        detail: Dict[str, Any] = {}
        try:
            cap = parse_cap_alert(self._fetch(SACHET_CAP_URL.format(id=ident)))
            polygons = cap.pop("polygons", [])
            if not polygons:
                polygons = parse_polygons(self._fetch(SACHET_POLYGON_URL.format(id=ident)))
            cap["camps_inside"] = campsites_inside(polygons)
            detail = cap
        except Exception:
            return detail  # not cached: try again next time
        with self._lock:
            self._alert_cache[ident] = detail
        return detail

    def _safe_fetch(self, url: str) -> Optional[str]:
        try:
            return self._fetch(url)
        except Exception:
            return None

    # -- everything at once
    def fetch_all(self) -> Dict[str, Any]:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {
                "warnings": pool.submit(self.warnings),
                "nowcast": pool.submit(self.nowcast),
                "rainfall": pool.submit(self.rainfall),
                "joshimath_forecast": pool.submit(self.joshimath_forecast),
                "alerts": pool.submit(self.recent_alerts),
            }
            result: Dict[str, Any] = {k: f.result() for k, f in futures.items()}
        result["district"] = "Chamoli"
        result["fetched_at"] = now_ist_iso()
        result["links"] = {
            "district_forecast_pdf": DISTRICT_FORECAST_PDF_URL,
            "dehradun": DEHRADUN_PAGE_URL,
            "warnings": WARNING_URL,
            "rainfall": RAINFALL_URL,
        }
        return result
