"""Satellite check of snow over the Kuari Pass region, from NASA GIBS (no login, no API key).

* Daily views (about 250-500 m detail): VIIRS on NOAA-20 / NOAA-21 and MODIS on Aqua / Terra.
  For each day we decode the paletted NDSI snow-cover tile with the standard library, so the app
  can say, per campsite, whether the satellite saw snow, bare ground, or only cloud.
* Sharp views (10 m): Sentinel-2 L2A scenes from Microsoft Planetary Computer (no login), with the
  ESA scene classification (SCL) giving snow / cloud shares around each campsite.
* Sharp views (30 m): Harmonized Landsat 8/9 (HLS) scenes, found through NASA CMR.
  These high-resolution satellites pass only every few days and are often cloudy.
* Radar views: Sentinel-1 terrain-corrected backscatter (RTC) from Planetary Computer. Radar sees
  through cloud and at night. Comparing each pass with a snow-free October pass on the same orbit
  maps wet (melting) snow, which darkens the radar by 3 dB or more. Dry, cold snow is nearly
  invisible to this radar, so "no wet snow" never means "no snow".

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
    "Landsat courtesy of USGS via NASA HLS. Radar views: Copernicus Sentinel-1, radiometrically "
    "terrain corrected by Catalyst/PCI (Planetary Computer sentinel-1-rtc)."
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
S2_CLEAR_CLOUD_PCT = 5.0  # "cloud-free": under 5% of the view is cloud in ESA's scene classification
S2_CLEAR_LOOKBACK_DAYS = 45  # how far back to look for a cloud-free picture when the recent ones are cloudy
S1_ID_RE = re.compile(r"^S1[A-D]_IW_GRDH_1S[DS][VH]_\d{8}T\d{6}_\d{8}T\d{6}_\d{6}_[0-9A-F]{6}_rtc$")
# Wet-snow analysis grid over S2_BOX: about 76 m per pixel, enough to average away radar speckle.
S1_GRID_PX = (380, 352)
# Grey levels 0-255 of the rendered backscatter map linearly onto these dB ranges.
S1_DB_RANGE = {"vv": (-25.0, 5.0), "vh": (-32.0, -2.0)}
S1_WET_DB = -3.0  # Nagler & Rott: 3 dB darker than the snow-free reference = wet snow
S1_REF_MONTHS = ((10, 1), (11, 5))  # snow-free reference: 1 Oct - 5 Nov, nearest to 15 Oct
S1_CAMP_HALF_PX = 6  # camp window: 13 x 13 grid pixels, about 1 km across
S1_WET_RGBA = (37, 99, 235, 210)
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


_PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def decode_png(data: bytes) -> Tuple[int, int, int, List[bytes]]:
    """Decode any 8-bit, non-interlaced PNG -> (width, height, channels, unfiltered rows).

    Rows hold the raw samples (e.g. grey, alpha, grey, alpha ... for colour type 4).
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat = 8, bytearray()
    width = height = channels = 0
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or color_type not in _PNG_CHANNELS or interlace != 0:
                raise ValueError(f"unsupported PNG (depth {depth}, colour type {color_type}, interlace {interlace})")
            channels = _PNG_CHANNELS[color_type]
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
    if not width:
        raise ValueError("PNG has no header")
    raw = zlib.decompress(bytes(idat))
    bpp, stride = channels, width * channels
    rows: List[bytes] = []
    prev = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        ftype = raw[start]
        line = bytearray(raw[start + 1 : start + 1 + stride])
        if ftype == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 255
        elif ftype == 2:
            for x in range(stride):
                line[x] = (line[x] + prev[x]) & 255
        elif ftype == 3:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + ((left + prev[x]) >> 1)) & 255
        elif ftype == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else (b if pb <= pc else c))) & 255
        rows.append(bytes(line))
        prev = line
    return width, height, channels, rows


def encode_png_rgba(width: int, height: int, pixels: bytes) -> bytes:
    """RGBA bytes (row by row) -> PNG. Mostly-transparent overlays compress to a few KB."""
    if len(pixels) != width * height * 4:
        raise ValueError("pixel buffer does not match the size")
    stride = width * 4
    raw = b"".join(b"\x00" + pixels[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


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


# ----------------------------------------------------------------------------- Sentinel-1 wet snow
Grid = Tuple[int, int, bytes, bytes]  # width, height, grey levels, alpha (0 = no radar data)


def s1_grid(png: bytes) -> Grid:
    """Rendered grey+alpha backscatter PNG -> (width, height, grey levels, alpha)."""
    width, height, channels, rows = decode_png(png)
    if channels == 2:
        flat = b"".join(rows)
        return width, height, flat[0::2], flat[1::2]
    if channels == 1:
        flat = b"".join(rows)
        return width, height, flat, b"\xff" * len(flat)
    raise ValueError("expected a grey radar image")


def _db_lut(pol: str) -> List[float]:
    lo, hi = S1_DB_RANGE[pol]
    return [lo + v * (hi - lo) / 255.0 for v in range(256)]


def wet_snow_map(cur_vv: Grid, cur_vh: Grid, ref_vv: Grid, ref_vh: Grid) -> Tuple[bytearray, bytearray]:
    """Change detection after Nagler & Rott: per pixel, is it usable, and is it wet snow?

    The change is the mean of the VV and VH drops (dB) against the snow-free reference, smoothed
    over 3 x 3 pixels to calm radar speckle. Pixels the reference shows as radar shadow (below
    -20 dB) or layover (above +3 dB) are not usable.
    """
    width, height = cur_vv[0], cur_vv[1]
    if any((g[0], g[1]) != (width, height) for g in (cur_vh, ref_vv, ref_vh)):
        raise ValueError("radar grids differ in size")
    vv, vh = _db_lut("vv"), _db_lut("vh")
    n = width * height
    delta: List[Optional[float]] = [None] * n
    cvv, cvh, rvv, rvh = cur_vv[2], cur_vh[2], ref_vv[2], ref_vh[2]
    alphas = (cur_vv[3], cur_vh[3], ref_vv[3], ref_vh[3])
    for i in range(n):
        if not (alphas[0][i] and alphas[1][i] and alphas[2][i] and alphas[3][i]):
            continue
        ref = vv[rvv[i]]
        if ref < -20.0 or ref > 3.0:
            continue
        delta[i] = ((vv[cvv[i]] - ref) + (vh[cvh[i]] - vh[rvh[i]])) / 2.0
    valid, wet = bytearray(n), bytearray(n)
    for y in range(height):
        y0, y1 = max(0, y - 1), min(height, y + 2)
        for x in range(width):
            i = y * width + x
            if delta[i] is None:
                continue
            valid[i] = 1
            total, k = 0.0, 0
            for yy in range(y0, y1):
                base = yy * width
                for xx in range(max(0, x - 1), min(width, x + 2)):
                    d = delta[base + xx]
                    if d is not None:
                        total += d
                        k += 1
            if total / k <= S1_WET_DB:
                wet[i] = 1
    return valid, wet


def wet_status(wet_pct: Optional[float]) -> str:
    if wet_pct is None:
        return "unknown"
    if wet_pct >= 25:
        return "wet"
    if wet_pct >= 5:
        return "some_wet"
    return "no_wet"


def wet_snow_stats(valid: bytearray, wet: bytearray, width: int, height: int) -> Dict[str, Any]:
    """Wet-snow share of the usable ground, for the whole view and about 1 km around each camp."""
    n_valid = sum(valid)
    region_pct = round(100.0 * sum(wet) / n_valid, 1) if n_valid else None
    camps: Dict[str, Dict[str, Any]] = {}
    r = S1_CAMP_HALF_PX
    for c in KUARI_PASS_CAMPSITES:
        cx = int((c.longitude - S2_BOX["min_lon"]) / (S2_BOX["max_lon"] - S2_BOX["min_lon"]) * width)
        cy = int((S2_BOX["max_lat"] - c.latitude) / (S2_BOX["max_lat"] - S2_BOX["min_lat"]) * height)
        cells = [
            y * width + x
            for y in range(max(0, cy - r), min(height, cy + r + 1))
            for x in range(max(0, cx - r), min(width, cx + r + 1))
        ]
        cv = sum(valid[i] for i in cells)
        usable = bool(cells) and cv >= 0.3 * len(cells)  # mostly shadow/layover: say we can't tell
        pct = round(100.0 * sum(wet[i] for i in cells) / cv, 1) if usable else None
        camps[c.id] = {
            "wet_pct": pct,
            "valid_pct": round(100.0 * cv / len(cells), 1) if cells else 0.0,
            "status": wet_status(pct),
        }
    return {
        "region": {"wet_pct": region_pct, "valid_pct": round(100.0 * n_valid / (width * height), 1), "status": wet_status(region_pct)},
        "camps": camps,
    }


def wet_snow_overlay(wet: bytearray, width: int, height: int) -> bytes:
    """Wet snow in blue, everything else transparent."""
    on, off = bytes(S1_WET_RGBA), b"\x00\x00\x00\x00"
    return encode_png_rgba(width, height, b"".join(on if v else off for v in wet))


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
        self._s1: Optional[Tuple[float, float, List[Dict[str, Any]]]] = None  # (time, ttl, passes)
        self._s1_refs: Dict[int, Dict[int, Dict[str, Any]]] = {}  # season year -> orbit -> reference pass
        self._s1_grids: "OrderedDict[Tuple[str, str], Grid]" = OrderedDict()
        self._s1_analysis: Dict[str, Dict[str, Any]] = {}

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
    def sentinel2_scenes(self, days: int = 12, keep: int = 3, today: Optional[date_cls] = None) -> List[Dict[str, Any]]:
        """The newest `keep` scenes of the last `days` days, plus the latest cloud-free one if all of those are cloudy.

        Every scene gets `clear` (under 5% cloud over the view). An older cloud-free scene added from the last
        45 days is marked `older_clear`, so the map always has a picture of the ground to open on.
        """
        now = time.monotonic()
        with self._lock:
            if self._s2 and now - self._s2[0] < self._s2[1]:
                return self._s2[2]
        today = today or datetime.now(IST).date()
        end = today + timedelta(days=1)
        start = end - timedelta(days=S2_CLEAR_LOOKBACK_DAYS + 1)
        params = {
            "collections": "sentinel-2-l2a",
            "bbox": f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}",
            "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T00:00:00Z",
            "limit": "100",
        }
        try:
            import json as _json

            data = _json.loads(self._fetch(f"{PC_STAC_SEARCH_URL}?{urllib.parse.urlencode(params)}").decode("utf-8"))
            found: Optional[List[Dict[str, Any]]] = parse_pc_s2_search(data)
        except Exception:
            found = None
        if found is None:  # keep showing what we had if Planetary Computer is unreachable
            with self._lock:
                old = self._s2[2] if self._s2 else []
                self._s2 = (now, 10 * 60, old)
                return old
        cutoff = (today - timedelta(days=days)).isoformat()
        scenes = [sc for sc in found if sc["date"] >= cutoff][:keep]
        with ThreadPoolExecutor(max_workers=2) as pool:
            stats = list(pool.map(self._scene_stats, [sc["id"] for sc in scenes]))
        for sc, st in zip(scenes, stats):
            sc.update(st or {"region": None, "camps": {}})
        if not any(s2_is_clear(sc) for sc in scenes):
            # All recent pictures are cloudy: add the latest cloud-free one. The tile-wide cloud cover in the
            # catalogue skips the hopeless scenes cheaply; only a few are checked over the trek itself.
            shown = {sc["id"] for sc in scenes}
            candidates = [
                sc for sc in found
                if sc["id"] not in shown and (sc.get("tile_cloud_pct") is None or sc["tile_cloud_pct"] <= 40)
            ][:4]
            for sc in candidates:
                sc.update(self._scene_stats(sc["id"]) or {"region": None, "camps": {}})
                if s2_is_clear(sc):
                    sc["older_clear"] = True
                    scenes.append(sc)
                    break
        for sc in scenes:
            sc["clear"] = s2_is_clear(sc)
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

    # -- Sentinel-1 radar (Planetary Computer)
    def _s1_search(self, start: date_cls, end: date_cls) -> List[Dict[str, Any]]:
        import json as _json

        params = {
            "collections": "sentinel-1-rtc",
            "bbox": f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}",
            "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T00:00:00Z",
            "limit": "100",
        }
        return parse_pc_s1_search(_json.loads(self._fetch(f"{PC_STAC_SEARCH_URL}?{urllib.parse.urlencode(params)}").decode("utf-8")))

    def _s1_reference(self, scene: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Snow-free pass on the same orbit (same viewing geometry), from the October before the scene."""
        when = date_cls.fromisoformat(scene["date"])
        year = when.year if when.month >= 11 else when.year - 1
        with self._lock:
            refs = self._s1_refs.get(year)
        if refs is None:
            (m0, d0), (m1, d1) = S1_REF_MONTHS
            target = date_cls(year, 10, 15)
            best: Dict[int, Tuple[int, Dict[str, Any]]] = {}
            for p in self._s1_search(date_cls(year, m0, d0), date_cls(year, m1, d1) + timedelta(days=1)):
                gap = abs((date_cls.fromisoformat(p["date"]) - target).days)
                if p["orbit"] is not None and (p["orbit"] not in best or gap < best[p["orbit"]][0]):
                    best[p["orbit"]] = (gap, p)
            refs = {orbit: p for orbit, (_, p) in best.items()}
            with self._lock:
                self._s1_refs[year] = refs  # past passes never change
        ref = refs.get(scene["orbit"])
        return ref if ref and ref["id"] != scene["id"] else None

    def _s1_grid(self, item: str, pol: str) -> Grid:
        key = (item, pol)
        with self._lock:
            if key in self._s1_grids:
                self._s1_grids.move_to_end(key)
                return self._s1_grids[key]
        lo, hi = S1_DB_RANGE[pol]
        box = f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}"
        url = (
            f"{PC_DATA_URL}/item/bbox/{box}/{S1_GRID_PX[0]}x{S1_GRID_PX[1]}.png?collection=sentinel-1-rtc"
            f"&item={urllib.parse.quote(item)}&expression=10*log10({pol})&asset_as_band=true"
            f"&rescale={lo:g},{hi:g}&resampling=average"
        )
        grid = s1_grid(self._fetch(url))
        with self._lock:
            self._s1_grids[key] = grid
            while len(self._s1_grids) > 24:
                self._s1_grids.popitem(last=False)
        return grid

    def _s1_analyse(self, scene: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Wet-snow map for one pass. None means "try again later" (a request failed)."""
        item = scene["id"]
        with self._lock:
            if item in self._s1_analysis:
                return self._s1_analysis[item]
        try:
            ref = self._s1_reference(scene)
        except Exception:
            return None
        if not ref:
            out: Dict[str, Any] = {"reference": None, "wet_snow": None, "overlay": None}
        else:
            try:
                jobs = [(item, "vv"), (item, "vh"), (ref["id"], "vv"), (ref["id"], "vh")]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    grids = list(pool.map(lambda job: self._s1_grid(*job), jobs))
                valid, wet = wet_snow_map(*grids)
                width, height = grids[0][0], grids[0][1]
                out = {
                    "reference": {k: ref[k] for k in ("id", "date", "time_ist")},
                    "wet_snow": wet_snow_stats(valid, wet, width, height),
                    "overlay": wet_snow_overlay(wet, width, height),
                }
            except Exception:
                return None
        with self._lock:
            self._s1_analysis[item] = out
        return out

    def sentinel1_scenes(self, days: int = 14, keep: int = 3) -> List[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            if self._s1 and now - self._s1[0] < self._s1[1]:
                return self._s1[2]
        end = datetime.now(IST).date() + timedelta(days=1)
        try:
            scenes: Optional[List[Dict[str, Any]]] = self._s1_search(end - timedelta(days=days + 1), end)[:keep]
        except Exception:
            scenes = None
        if scenes is None:  # keep showing what we had if Planetary Computer is unreachable
            with self._lock:
                old = self._s1[2] if self._s1 else []
                self._s1 = (now, 10 * 60, old)
                return old
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(self._s1_analyse, scenes))
        for sc, res in zip(scenes, results):
            sc["reference"] = res["reference"] if res else None
            sc["wet_snow"] = res["wet_snow"] if res else None
            sc["snow_url"] = f"/api/satellite/image?source=S1&kind=snow&item={sc['id']}" if res and res["overlay"] else None
        complete = all(res is not None for res in results)
        with self._lock:
            self._s1 = (now, 3 * 3600 if complete else 10 * 60, scenes)
        return scenes

    # -- everything for the page
    def overview(self, days: int = 7) -> Dict[str, Any]:
        with ThreadPoolExecutor(max_workers=4) as pool:
            daily_f = pool.submit(self.daily, days)
            hls_f = pool.submit(self.hls_scenes)
            s2_f = pool.submit(self.sentinel2_scenes)
            s1_f = pool.submit(self.sentinel1_scenes)
            daily, hls, s2, s1 = daily_f.result(), hls_f.result(), s2_f.result(), s1_f.result()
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
            "sentinel1": s1,
            "s1_grid_px": S1_GRID_PX,
            "hls": hls,
            "attribution": ATTRIBUTION,
        }

    # -- image proxy (allow-listed layers, fixed boxes)
    def image(self, source: str, kind: str, date: str, item: str = "") -> Tuple[bytes, str]:
        if source == "S2":
            return self._s2_image(kind, item)
        if source == "S1":
            return self._s1_image(kind, item)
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
        return self._pc_jpeg(url)

    def _s1_image(self, kind: str, item: str) -> Tuple[bytes, str]:
        if kind not in ("photo", "snow") or not S1_ID_RE.match(item or ""):
            raise ValueError("unknown image")
        with self._lock:
            known = {sc["id"] for sc in (self._s1[2] if self._s1 else [])}
            analysis = self._s1_analysis.get(item)
        if item not in known:
            raise ValueError("unknown scene")
        if kind == "snow":
            if not analysis or not analysis.get("overlay"):
                raise ValueError("no wet-snow map for this pass")
            return analysis["overlay"], "image/png"
        box = f"{S2_BOX['min_lon']},{S2_BOX['min_lat']},{S2_BOX['max_lon']},{S2_BOX['max_lat']}"
        lo, hi = S1_DB_RANGE["vv"]
        url = (
            f"{PC_DATA_URL}/item/bbox/{box}/{S2_PX[0]}x{S2_PX[1]}.jpg?collection=sentinel-1-rtc"
            f"&item={urllib.parse.quote(item)}&expression=10*log10(vv)&asset_as_band=true"
            f"&rescale={lo:g},{hi:g}&resampling=average"
        )
        return self._pc_jpeg(url)

    def _pc_jpeg(self, url: str) -> Tuple[bytes, str]:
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


def _in_ring(lon: float, lat: float, ring: Sequence[Sequence[float]]) -> bool:
    inside = False
    for i in range(len(ring)):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[i - 1][0], ring[i - 1][1]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _footprint_covers(feat: Dict[str, Any], lon: float, lat: float) -> bool:
    """Is the point inside the scene's footprint? (Radar strips are slanted, so the bbox is not enough.)"""
    geom = feat.get("geometry") or {}
    if geom.get("type") == "Polygon":
        polygons = [geom.get("coordinates") or []]
    elif geom.get("type") == "MultiPolygon":
        polygons = geom.get("coordinates") or []
    else:
        bbox = feat.get("bbox") or []
        return len(bbox) >= 4 and bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]
    return any(poly and _in_ring(lon, lat, poly[0]) for poly in polygons)


def parse_pc_s1_search(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Planetary Computer STAC search -> Sentinel-1 passes that see all six camps, newest first.

    A pass can come as two slices; keep the one that sees the camps and most of the view.
    """
    corners = [(S2_BOX[x], S2_BOX[y]) for x in ("min_lon", "max_lon") for y in ("min_lat", "max_lat")]
    best: Dict[Tuple[str, Any], Tuple[int, Dict[str, Any]]] = {}
    for feat in data.get("features") or []:
        item_id = str(feat.get("id") or "")
        props = feat.get("properties") or {}
        if not S1_ID_RE.match(item_id):
            continue
        if not all(_footprint_covers(feat, c.longitude, c.latitude) for c in KUARI_PASS_CAMPSITES):
            continue
        try:
            when = datetime.fromisoformat(str(props.get("datetime")).replace("Z", "+00:00")).astimezone(IST)
        except ValueError:
            continue
        try:
            orbit: Optional[int] = int(props.get("sat:relative_orbit"))
        except (TypeError, ValueError):
            orbit = None
        platform = str(props.get("platform") or item_id[:3])
        scene = {
            "id": item_id,
            "date": when.date().isoformat(),
            "time_ist": when.strftime("%H:%M"),
            "pass": "morning" if when.hour < 12 else "evening",
            "platform": "Sentinel-" + platform.rsplit("-", 1)[-1].upper().replace("S1", "1"),
            "orbit": orbit,
            "direction": str(props.get("sat:orbit_state") or ""),
            "photo_url": f"/api/satellite/image?source=S1&kind=photo&item={item_id}",
        }
        seen = sum(_footprint_covers(feat, lon, lat) for lon, lat in corners)
        scene["covers_view"] = seen == 4
        key = (scene["date"], orbit)
        if key not in best or seen > best[key][0]:
            best[key] = (seen, scene)
    out = [scene for _, scene in best.values()]
    out.sort(key=lambda s: s["id"][17:32], reverse=True)  # by sensing time in the id
    return out


def s2_is_clear(scene: Dict[str, Any]) -> bool:
    """Cloud-free over the trek: under 5% of the view is cloud (mountain shadow doesn't count)."""
    region = scene.get("region") or {}
    return "cloud_pct" in region and region["cloud_pct"] < S2_CLEAR_CLOUD_PCT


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
