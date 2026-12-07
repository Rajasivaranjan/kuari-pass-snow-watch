"""Satellite check of snow over the Kuari Pass region, from NASA GIBS (no login, no API key).

* Daily views (about 250-500 m detail): VIIRS on NOAA-20 / NOAA-21 and MODIS on Aqua / Terra.
  For each day we decode the paletted NDSI snow-cover tile with the standard library, so the app
  can say, per campsite, whether the satellite saw snow, bare ground, or only cloud.
* Sharp views (10 m): Sentinel-2 L2A scenes from Microsoft Planetary Computer (no login), with the
  ESA scene classification (SCL) giving snow / cloud shares around each campsite.
* Sharp views (30 m): Harmonized Landsat 8/9 (HLS) scenes, found through NASA CMR.
  These high-resolution satellites pass only every few days and are often cloudy.

Missing imagery never returns an HTTP error from GIBS (it serves a black/transparent image), so we
decide whether a picture exists from the decoded tile, never from the HTTP status.
"""

from __future__ import annotations

import re
import struct
import threading
import time
import urllib.parse
import zlib
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date as date_cls
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .campsites import KUARI_PASS_CAMPSITES
from .providers import IST, _http_get_bytes, _http_post_json, now_ist_iso

GIBS_WMS_URL = "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi"
NDSI_TILE_URL = "https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/{prefix}_NDSI_Snow_Cover/default/{date}/500m/7/26/115.png"
CMR_GRANULES_URL = "https://cmr.earthdata.nasa.gov/search/granules.json"
PC_STAC_SEARCH_URL = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
PC_DATA_URL = "https://planetarycomputer.microsoft.com/api/data/v1"
ATTRIBUTION = (
    "Imagery: NASA Global Imagery Browse Services (GIBS), part of NASA's Earth Science Data and "
    "Information System (ESDIS). Daily views: NOAA-20/NOAA-21 VIIRS, Aqua/Terra MODIS. "
    "Sharp views: contains modified Copernicus Sentinel data 2026 via Microsoft Planetary Computer; "
    "Landsat courtesy of USGS via NASA HLS."
)

# The 500 m WMTS tile (level 7, row 26, col 115) spans lon 78.75-81.00, lat 29.25-31.50.
TILE_WEST, TILE_NORTH, TILE_DEG = 78.75, 31.5, 2.25 / 512

# Whole-region view: Joshimath, Auli, all six camps and the big peaks around them.
REGION = {"min_lat": 30.30, "min_lon": 79.40, "max_lat": 30.70, "max_lon": 79.80}
REGION_PX = (345, 400)  # width x height keeps true ground proportions at 30.5 N (cos 30.5 = 0.862)
# Trek close-up for the 30 m scenes.
TREK = {"min_lat": 30.40, "min_lon": 79.52, "max_lat": 30.56, "max_lon": 79.66}
TREK_PX = (452, 600)
# Sentinel-2 view: whole trek + Joshimath/Auli; all of it lies in MGRS tile 44RLU.
S2_BOX = {"min_lat": 30.38, "min_lon": 79.45, "max_lat": 30.62, "max_lon": 79.75}
S2_PX = (760, 705)  # true ground proportions at 30.5 N
S2_ID_RE = re.compile(r"^S2[A-D]_MSIL2A_\d{8}T\d{6}_R\d{3}_T[0-9A-Z]{5}_\d{8}T\d{6}$")
# Sentinel-2 scene classification (SCL) classes
SCL_SNOW = {11}
SCL_CLOUD = {8, 9, 10}
SCL_SHADOW = {2, 3}
SCL_NODATA = {0, 1}

DAILY_SATELLITES = [
    {"prefix": "VIIRS_NOAA20", "label": "NOAA-20 · VIIRS"},
    {"prefix": "VIIRS_NOAA21", "label": "NOAA-21 · VIIRS"},
    {"prefix": "MODIS_Aqua", "label": "Aqua · MODIS"},
    {"prefix": "MODIS_Terra", "label": "Terra · MODIS"},
]
HLS_LAYERS = {
    "HLS_L30": {"layer": "HLS_L30_Nadir_BRDF_Adjusted_Reflectance", "label": "Landsat 8/9 · 30 m"},
    "HLS_S30": {"layer": "HLS_S30_Nadir_BRDF_Adjusted_Reflectance", "label": "Sentinel-2 · 30 m"},
}

# GIBS NDSI colour classes (palette RGB -> class). Any other colour is snow, NDSI 1-100.
_CLASS_BY_RGB = {
    (0, 255, 0): "no_snow",
    (0, 191, 255): "cloud",
    (255, 255, 255): "fill",
    (255, 200, 255): "missing",
    (200, 200, 200): "no_decision",
    (189, 0, 189): "night",
    (0, 0, 255): "water",
    (35, 35, 117): "ocean",
    (170, 0, 0): "saturated",
}
_VIIRS_FLAG_GREYS = {(150, 150, 150), (100, 100, 100), (60, 60, 60)}  # flags 251-253
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ----------------------------------------------------------------------------- PNG decoding (stdlib)
def decode_paletted_png(data: bytes, with_alpha: bool = False):
    """Decode an 8-bit paletted, non-interlaced PNG -> (width, height, palette, rows of indices).

    With `with_alpha`, also returns the palette alphas from tRNS (entries without one are opaque).
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat = 8, bytearray()
    width = height = 0
    palette: List[Tuple[int, int, int]] = []
    trns = b""
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or color_type != 3 or interlace != 0:
                raise ValueError(f"unsupported PNG (depth {depth}, colour type {color_type}, interlace {interlace})")
        elif ctype == b"PLTE":
            palette = [tuple(body[i : i + 3]) for i in range(0, len(body), 3)]  # type: ignore[misc]
        elif ctype == b"tRNS":
            trns = bytes(body)
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
    if not width or not palette:
        raise ValueError("PNG has no header or palette")
    raw = zlib.decompress(bytes(idat))
    stride = width + 1
    rows: List[bytes] = []
    prev = bytearray(width)
    for y in range(height):
        ftype = raw[y * stride]
        line = bytearray(raw[y * stride + 1 : (y + 1) * stride])
        if ftype == 1:
            for x in range(1, width):
                line[x] = (line[x] + line[x - 1]) & 255
        elif ftype == 2:
            for x in range(width):
                line[x] = (line[x] + prev[x]) & 255
        elif ftype == 3:
            for x in range(width):
                left = line[x - 1] if x else 0
                line[x] = (line[x] + ((left + prev[x]) >> 1)) & 255
        elif ftype == 4:
            for x in range(width):
                a = line[x - 1] if x else 0
                b = prev[x]
                c = prev[x - 1] if x else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else (b if pb <= pc else c))) & 255
        rows.append(bytes(line))
        prev = line
    if with_alpha:
        alphas = [trns[i] if i < len(trns) else 255 for i in range(len(palette))]
        return width, height, palette, rows, alphas
    return width, height, palette, rows


def classify_rgb(rgb: Tuple[int, int, int], alpha: int = 255) -> Tuple[str, Optional[int]]:
    """Palette colour -> (class, NDSI 1-100 for snow).

    Only the opaque NDSI ramp is snow. Flag classes are transparent in GIBS palettes; VIIRS adds
    greys for missing L1B data, failed calibration and bad on-board data, which must not read as snow.
    """
    cls = _CLASS_BY_RGB.get(tuple(rgb))  # type: ignore[arg-type]
    if cls:
        return cls, None
    if alpha != 255 or tuple(rgb) in _VIIRS_FLAG_GREYS:
        return "missing", None
    r, g, _ = rgb
    if (r, g) == (255, 0):
        return "snow", 100
    # GIBS NDSI ramp: 1-20 g~240, 21-40 g~210, 41-60 g~180, 61-80 g~150, 81-99 g~120-133
    if g >= 225:
        ndsi = 10
    elif g >= 195:
        ndsi = 30
    elif g >= 165:
        ndsi = 50
    elif g >= 140:
        ndsi = 70
    else:
        ndsi = 90
    return "snow", ndsi


def _pixel(lat: float, lon: float) -> Tuple[int, int]:
    return int((lon - TILE_WEST) / TILE_DEG), int((TILE_NORTH - lat) / TILE_DEG)


def analyse_ndsi_tile(data: bytes) -> Dict[str, Any]:
    """Region cloud/snow shares and a per-campsite verdict from one GIBS NDSI tile."""
    _, _, palette, rows, alphas = decode_paletted_png(data, with_alpha=True)
    lut = [classify_rgb(palette[i], alphas[i]) if i < len(palette) else ("fill", None) for i in range(256)]

    x0, y0 = _pixel(REGION["max_lat"], REGION["min_lon"])
    x1, y1 = _pixel(REGION["min_lat"], REGION["max_lon"])
    counts: Dict[str, int] = {}
    for y in range(y0, y1 + 1):
        row = rows[y]
        for x in range(x0, x1 + 1):
            cls = lut[row[x]][0]
            counts[cls] = counts.get(cls, 0) + 1
    total = sum(counts.values()) or 1
    unusable = counts.get("fill", 0) + counts.get("missing", 0) + counts.get("night", 0)
    seen = total - unusable
    share = lambda k: round(100.0 * counts.get(k, 0) / seen, 1) if seen else 0.0  # noqa: E731

    camps: Dict[str, Dict[str, Any]] = {}
    for c in KUARI_PASS_CAMPSITES:
        cx, cy = _pixel(c.latitude, c.longitude)
        around = [lut[rows[y][x]] for y in range(cy - 1, cy + 2) for x in range(cx - 1, cx + 2)]
        centre = lut[rows[cy][cx]][0]
        snow = [n for k, n in around if k == "snow"]
        if snow:
            camps[c.id] = {"status": "snow", "ndsi": max(n or 0 for n in snow)}
        elif centre == "cloud" or sum(1 for k, _ in around if k == "cloud") >= 5:
            camps[c.id] = {"status": "cloud"}
        elif centre == "no_snow":
            camps[c.id] = {"status": "no_snow"}
        else:
            camps[c.id] = {"status": "unknown"}

    return {
        "ready": seen >= 0.1 * total,
        "cloud_pct": share("cloud"),
        "snow_pct": share("snow"),
        "clear_pct": share("no_snow"),
        "camps": camps,
    }


# ----------------------------------------------------------------------------- service
def _wms_url(layer: str, box: Dict[str, float], size: Tuple[int, int], fmt: str, date: str) -> str:
    params = {
        "SERVICE": "WMS",
        "VERSION": "1.3.0",
        "REQUEST": "GetMap",
        "LAYERS": layer,
        "STYLES": "",
        "CRS": "EPSG:4326",  # WMS 1.3.0 + EPSG:4326 => BBOX is lat,lon order
        "BBOX": f"{box['min_lat']},{box['min_lon']},{box['max_lat']},{box['max_lon']}",
        "WIDTH": str(size[0]),
        "HEIGHT": str(size[1]),
        "FORMAT": fmt,
        "TIME": date,
    }
    return f"{GIBS_WMS_URL}?{urllib.parse.urlencode(params)}"


class SatelliteService:
    """Finds the best daily satellite view per date, lists recent 30 m scenes, and proxies images."""

    def __init__(
        self,
        fetch_bytes: Optional[Callable[[str], bytes]] = None,
        post_json: Optional[Callable[[str, Any], Any]] = None,
        max_images: int = 96,
    ):
        self._fetch = fetch_bytes or (lambda url: _http_get_bytes(url, timeout=40))
        self._post = post_json or (lambda url, payload: _http_post_json(url, payload, timeout=40))
        self._s2: Optional[Tuple[float, float, List[Dict[str, Any]]]] = None  # (time, ttl, scenes)
        self._s2_stats: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._tiles: Dict[Tuple[str, str], Tuple[float, float, Optional[Dict[str, Any]]]] = {}
        self._images: "OrderedDict[str, Tuple[float, float, bytes, str]]" = OrderedDict()
        self._max_images = max_images
        self._hls: Optional[Tuple[float, float, List[Dict[str, Any]]]] = None  # (time, ttl, scenes)

    # -- caching helpers
    @staticmethod
    def _ttl_for(date: str, ready: bool) -> float:
        if not ready:
            return 20 * 60  # not processed yet: look again soon
        days_old = (datetime.now(IST).date() - date_cls.fromisoformat(date)).days
        return 3 * 3600 if days_old <= 1 else 24 * 3600

    def _tile_analysis(self, prefix: str, date: str) -> Optional[Dict[str, Any]]:
        key = (prefix, date)
        now = time.monotonic()
        with self._lock:
            hit = self._tiles.get(key)
            if hit and now - hit[0] < hit[1]:
                return hit[2]
        try:
            result: Optional[Dict[str, Any]] = analyse_ndsi_tile(self._fetch(NDSI_TILE_URL.format(prefix=prefix, date=date)))
            ttl = self._ttl_for(date, bool(result and result["ready"]))
        except Exception:
            result, ttl = None, 10 * 60
        with self._lock:
            self._tiles[key] = (now, ttl, result)
        return result

    # -- daily views
    def _day(self, date: str) -> Dict[str, Any]:
        for sat in DAILY_SATELLITES:
            analysis = self._tile_analysis(sat["prefix"], date)
            if analysis and analysis["ready"]:
                cloud = analysis["cloud_pct"]
                status = "clear" if cloud < 40 else ("partly_cloudy" if cloud < 80 else "cloudy")
                return {
                    "date": date,
                    "available": True,
                    "satellite": sat["prefix"],
                    "satellite_label": sat["label"],
                    "status": status,
                    **{k: analysis[k] for k in ("cloud_pct", "snow_pct", "clear_pct", "camps")},
                    "photo_url": f"/api/satellite/image?source={sat['prefix']}&kind=photo&date={date}",
                    "snow_url": f"/api/satellite/image?source={sat['prefix']}&kind=snow&date={date}",
                }
        return {"date": date, "available": False, "status": "no_image"}

    def daily(self, days: int = 7) -> List[Dict[str, Any]]:
        today = datetime.now(IST).date()
        dates = [(today - timedelta(days=n)).isoformat() for n in range(days, -1, -1)]  # oldest .. today
        with ThreadPoolExecutor(max_workers=4) as pool:
            out = list(pool.map(self._day, dates))
        if out and not out[-1]["available"]:
            out[-1]["status"] = "not_yet"  # today's pass is usually processed by the evening
        return out

    # -- 30 m Landsat / Sentinel-2 (HLS)
    def hls_scenes(self, days: int = 21) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            if self._hls and now - self._hls[0] < self._hls[1]:
                return self._hls[2]
        end = datetime.now(IST).date() + timedelta(days=1)
        start = end - timedelta(days=days + 1)
        params = [
            ("short_name", "HLSL30"),
            ("short_name", "HLSS30"),
            ("bounding_box", f"{TREK['min_lon']},{TREK['min_lat']},{TREK['max_lon']},{TREK['max_lat']}"),
            ("temporal", f"{start.isoformat()}T00:00:00Z,{end.isoformat()}T00:00:00Z"),
            ("page_size", "50"),
            ("sort_key", "-start_date"),
        ]
        try:
            import json as _json

            data = _json.loads(self._fetch(f"{CMR_GRANULES_URL}?{urllib.parse.urlencode(params)}").decode("utf-8"))
            scenes, ttl = parse_cmr_hls(data), 3 * 3600
        except Exception:
            # Keep what we had; otherwise try again in 10 minutes rather than hours.
            with self._lock:
                scenes, ttl = (self._hls[2] if self._hls else []), 10 * 60
        with self._lock:
            self._hls = (now, ttl, scenes)
        return scenes

    # -- 10 m Sentinel-2 (Planetary Computer)
    def sentinel2_scenes(self, days: int = 12, keep: int = 3) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            if self._s2 and now - self._s2[0] < self._s2[1]:
                return self._s2[2]
        end = datetime.now(IST).date() + timedelta(days=1)
        start = end - timedelta(days=days + 1)
        params = {
            "collections": "sentinel-2-l2a",
            "bbox": f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}",
            "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T00:00:00Z",
            "limit": "50",
        }
        try:
            import json as _json

            data = _json.loads(self._fetch(f"{PC_STAC_SEARCH_URL}?{urllib.parse.urlencode(params)}").decode("utf-8"))
            scenes = parse_pc_s2_search(data)[:keep]
        except Exception:
            scenes = None
        if scenes is None:  # keep showing what we had if Planetary Computer is unreachable
            with self._lock:
                old = self._s2[2] if self._s2 else []
                self._s2 = (now, 10 * 60, old)
                return old
        with ThreadPoolExecutor(max_workers=2) as pool:
            stats = list(pool.map(self._scene_stats, [sc["id"] for sc in scenes]))
        for sc, st in zip(scenes, stats):
            sc.update(st or {"region": None, "camps": {}})
        complete = all(sc.get("region") is not None for sc in scenes)
        with self._lock:
            self._s2 = (now, 3 * 3600 if complete else 10 * 60, scenes)
        return scenes

    def _scene_stats(self, item_id: str) -> Optional[Dict[str, Any]]:
        """Snow / cloud shares from ESA's scene classification, for the region and ~1 km around each camp."""
        with self._lock:
            if item_id in self._s2_stats:
                return self._s2_stats[item_id]
        base = f"{PC_DATA_URL}/item/statistics?collection=sentinel-2-l2a&item={urllib.parse.quote(item_id)}&assets=SCL&categorical=true"
        boxes = {"_region": (S2_BOX["min_lon"], S2_BOX["min_lat"], S2_BOX["max_lon"], S2_BOX["max_lat"])}
        for c in KUARI_PASS_CAMPSITES:
            boxes[c.id] = (c.longitude - 0.0052, c.latitude - 0.0045, c.longitude + 0.0052, c.latitude + 0.0045)

        def one(item: Tuple[str, Tuple[float, float, float, float]]):
            key, (x0, y0, x1, y1) = item
            feature = {
                "type": "Feature",
                "properties": {},
                "geometry": {"type": "Polygon", "coordinates": [[[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]]},
            }
            url = base + ("&max_size=1024" if key == "_region" else "")
            try:
                return key, scl_shares(self._post(url, feature))
            except Exception:
                return key, None

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = dict(pool.map(one, boxes.items()))
        if results.get("_region") is None and not any(results.values()):
            return None  # nothing worked: try again next time
        out = {
            "region": results.pop("_region"),
            "camps": {k: dict(v, status=scl_status(v)) for k, v in results.items() if v is not None},
        }
        with self._lock:
            self._s2_stats[item_id] = out
        return out

    # -- everything for the page
    def overview(self, days: int = 7) -> Dict[str, Any]:
        with ThreadPoolExecutor(max_workers=3) as pool:
            daily_f = pool.submit(self.daily, days)
            hls_f = pool.submit(self.hls_scenes)
            s2_f = pool.submit(self.sentinel2_scenes)
            daily, hls, s2 = daily_f.result(), hls_f.result(), s2_f.result()
        return {
            "fetched_at": now_ist_iso(),
            "region": REGION,
            "region_px": REGION_PX,
            "trek": TREK,
            "trek_px": TREK_PX,
            "s2_box": S2_BOX,
            "s2_px": S2_PX,
            "camps": [
                {"id": c.id, "name": c.name, "lat": c.latitude, "lon": c.longitude, "elevation_m": c.elevation_m}
                for c in KUARI_PASS_CAMPSITES
            ],
            "daily": daily,
            "sentinel2": s2,
            "hls": hls,
            "attribution": ATTRIBUTION,
        }

    # -- image proxy (allow-listed layers, fixed boxes)
    def image(self, source: str, kind: str, date: str, item: str = "") -> Tuple[bytes, str]:
        if source == "S2":
            return self._s2_image(kind, item)
        if not _DATE_RE.match(date or ""):
            raise ValueError("bad date")
        day = date_cls.fromisoformat(date)
        if not (datetime.now(IST).date() - timedelta(days=45) <= day <= datetime.now(IST).date() + timedelta(days=1)):
            raise ValueError("date out of range")
        if source in HLS_LAYERS and kind == "photo":
            url = _wms_url(HLS_LAYERS[source]["layer"], TREK, TREK_PX, "image/jpeg", date)
            ctype = "image/jpeg"
        elif any(s["prefix"] == source for s in DAILY_SATELLITES) and kind in ("photo", "snow"):
            if kind == "photo":
                url = _wms_url(f"{source}_CorrectedReflectance_TrueColor", REGION, REGION_PX, "image/jpeg", date)
                ctype = "image/jpeg"
            else:
                url = _wms_url(f"{source}_NDSI_Snow_Cover", REGION, REGION_PX, "image/png", date)
                ctype = "image/png"
        else:
            raise ValueError("unknown image")

        now = time.monotonic()
        with self._lock:
            hit = self._images.get(url)
            if hit and now - hit[0] < hit[1]:
                self._images.move_to_end(url)
                return hit[2], hit[3]
        data = self._fetch(url)
        ttl = self._ttl_for(date, True)
        with self._lock:
            self._images[url] = (now, ttl, data, ctype)
            self._images.move_to_end(url)
            while len(self._images) > self._max_images:
                self._images.popitem(last=False)
        return data, ctype


    def _s2_image(self, kind: str, item: str) -> Tuple[bytes, str]:
        if kind not in ("photo", "snow") or not S2_ID_RE.match(item or ""):
            raise ValueError("unknown image")
        with self._lock:
            known = {sc["id"] for sc in (self._s2[2] if self._s2 else [])}
        if item not in known:
            raise ValueError("unknown scene")
        box = f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}"
        if kind == "photo":
            query = "assets=visual&asset_bidx=visual%7C1,2,3&nodata=0"
        else:  # SWIR false colour: snow cyan, cloud white, vegetation green
            query = "assets=B11&assets=B08&assets=B04&nodata=0&rescale=1000,5000"
        url = (
            f"{PC_DATA_URL}/item/bbox/{box}/{S2_PX[0]}x{S2_PX[1]}.jpg"
            f"?collection=sentinel-2-l2a&item={urllib.parse.quote(item)}&{query}"
        )
        now = time.monotonic()
        with self._lock:
            hit = self._images.get(url)
            if hit:
                self._images.move_to_end(url)
                return hit[2], hit[3]
        data = self._fetch(url)
        if data[:2] != b"\xff\xd8":
            raise ValueError("Planetary Computer did not return an image")
        with self._lock:  # a scene's pixels never change: keep until evicted
            self._images[url] = (now, float("inf"), data, "image/jpeg")
            while len(self._images) > self._max_images:
                self._images.popitem(last=False)
        return data, "image/jpeg"


def parse_pc_s2_search(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Planetary Computer STAC search -> Sentinel-2 scenes that cover the whole S2 box, newest first."""
    out = []
    for feat in data.get("features") or []:
        item_id = str(feat.get("id") or "")
        props = feat.get("properties") or {}
        bbox = feat.get("bbox") or []
        if not S2_ID_RE.match(item_id) or len(bbox) < 4:
            continue
        # skip orbit slices that only clip the edge of the box
        if not (bbox[0] <= S2_BOX["min_lon"] and bbox[1] <= S2_BOX["min_lat"] and bbox[2] >= S2_BOX["max_lon"] and bbox[3] >= S2_BOX["max_lat"]):
            continue
        try:
            when = datetime.fromisoformat(str(props.get("datetime")).replace("Z", "+00:00")).astimezone(IST)
        except ValueError:
            continue
        platform = str(props.get("platform") or item_id[:3])
        out.append({
            "id": item_id,
            "date": when.date().isoformat(),
            "time_ist": when.strftime("%H:%M"),
            "platform": "Sentinel-" + platform.rsplit("-", 1)[-1].upper(),  # "sentinel-2c" -> "Sentinel-2C"
            "tile_cloud_pct": props.get("eo:cloud_cover"),
            "tile": props.get("s2:mgrs_tile"),
            "photo_url": f"/api/satellite/image?source=S2&kind=photo&item={item_id}",
            "snow_url": f"/api/satellite/image?source=S2&kind=snow&item={item_id}",
        })
    out.sort(key=lambda s: s["id"][11:26], reverse=True)  # by sensing time in the id
    return out


def scl_shares(stats: Dict[str, Any]) -> Dict[str, float]:
    """Planetary Computer categorical statistics on SCL -> % snow / cloud / shadow / visible ground."""
    st = ((stats.get("properties") or {}).get("statistics") or {})
    band = next(iter(st.values()), {}) if st else {}
    counts, values = (band.get("histogram") or [[], []])[:2]
    by_class: Dict[int, float] = {}
    for n, v in zip(counts, values):
        by_class[int(round(v))] = by_class.get(int(round(v)), 0.0) + float(n)
    total = sum(n for k, n in by_class.items() if k not in SCL_NODATA)
    if total <= 0:
        raise ValueError("no valid pixels")
    count = lambda keys: sum(by_class.get(k, 0.0) for k in keys)  # noqa: E731
    hidden = count(SCL_CLOUD) + count(SCL_SHADOW)
    visible = total - hidden
    return {
        # snow as a share of the ground the satellite could actually see (cloud and shadow excluded)
        "snow_pct": round(100.0 * count(SCL_SNOW) / visible, 1) if visible > 0 else 0.0,
        "visible_pct": round(100.0 * visible / total, 1),
        "cloud_pct": round(100.0 * count(SCL_CLOUD) / total, 1),
        "shadow_pct": round(100.0 * count(SCL_SHADOW) / total, 1),
    }


def scl_status(shares: Dict[str, float]) -> str:
    if shares.get("visible_pct", 100.0) < 40:
        # Mostly hidden: say why rather than guessing from a sliver of ground
        return "cloud" if shares["cloud_pct"] >= shares["shadow_pct"] else "unknown"
    if shares["snow_pct"] >= 25:
        return "snow"
    if shares["snow_pct"] >= 5:
        return "patchy"
    return "no_snow"


def parse_cmr_hls(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """NASA CMR granule search JSON -> [{date, source, label, cloud_pct, id}] newest first, one per day+sensor."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for entry in (data.get("feed") or {}).get("entry") or []:
        title = str(entry.get("producer_granule_id") or entry.get("title") or "")
        m = re.match(r"HLS\.(L30|S30)\.", title)
        start = str(entry.get("time_start") or "")
        if not m or len(start) < 10:
            continue
        source = f"HLS_{m.group(1)}"
        try:
            # Local (IST) date of the overpass; HLS passes are ~10:30 IST so the UTC date is the same.
            when = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(IST)
        except ValueError:
            continue
        key = (source, when.date().isoformat())
        if key in seen:
            continue
        seen.add(key)
        try:
            cloud = float(entry.get("cloud_cover"))
        except (TypeError, ValueError):
            cloud = None
        out.append({
            "date": when.date().isoformat(),
            "time_ist": when.strftime("%H:%M"),
            "source": source,
            "label": HLS_LAYERS[source]["label"],
            "cloud_pct": cloud,
            "id": title,
            "photo_url": f"/api/satellite/image?source={source}&kind=photo&date={when.date().isoformat()}",
        })
    out.sort(key=lambda s: s["date"], reverse=True)
    return out
