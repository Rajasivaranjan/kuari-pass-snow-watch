"""Turn a recorded GPS trek (KML) into the small trail file the Map tab draws.

Keeps only what the map needs: each track as [lat, lon, elevation] points, lightly simplified, and
each named waypoint with its position and height. Descriptions (which hold recording times) are
dropped. Pieces of a track that join end to end are merged into one line.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Sequence, Tuple

_KML = "{http://www.opengis.net/kml/2.2}"
Point = Tuple[float, float, float]  # lon, lat, elevation (KML order)


def _distance_m(a: Sequence[float], b: Sequence[float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[1], a[0], b[1], b[0]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def _coords(text: str) -> List[Point]:
    out: List[Point] = []
    for chunk in (text or "").split():
        parts = chunk.split(",")
        try:
            lon, lat = float(parts[0]), float(parts[1])
            ele = float(parts[2]) if len(parts) > 2 else 0.0
        except (IndexError, ValueError):
            continue
        out.append((lon, lat, ele))
    return out


def simplify(points: List[Point], tolerance_m: float = 2.0) -> List[Point]:
    """Douglas-Peucker on a local flat projection: drop points within `tolerance_m` of the line."""
    if len(points) < 3:
        return list(points)
    lat0 = math.radians(sum(p[1] for p in points) / len(points))
    xy = [(p[0] * 111320.0 * math.cos(lat0), p[1] * 110540.0) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        i, j = stack.pop()
        (x1, y1), (x2, y2) = xy[i], xy[j]
        dx, dy = x2 - x1, y2 - y1
        seg = math.hypot(dx, dy)
        worst, worst_k = -1.0, -1
        for k in range(i + 1, j):
            px, py = xy[k]
            d = abs(dy * (px - x1) - dx * (py - y1)) / seg if seg else math.hypot(px - x1, py - y1)
            if d > worst:
                worst, worst_k = d, k
        if worst > tolerance_m:
            keep[worst_k] = True
            stack += [(i, worst_k), (worst_k, j)]
    return [p for p, k in zip(points, keep) if k]


def _label(name: str) -> str:
    """'KhullaraToKuariTop' -> 'Khullara → Kuari Top'; 'JhandiTop_to_Tali' -> 'Jhandi Top → Tali'."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.replace("_", " "))
    return re.sub(r"\s+to\s+", " → ", re.sub(r"\s+", " ", spaced), flags=re.IGNORECASE).strip()


def parse_kml_trail(data: bytes, tolerance_m: float = 2.0, join_m: float = 30.0) -> Dict[str, Any]:
    root = ET.fromstring(data)
    tracks: List[Dict[str, Any]] = []
    waypoints: List[Dict[str, Any]] = []
    for pm in root.iter(f"{_KML}Placemark"):
        name = (pm.findtext(f"{_KML}name") or "").strip()
        lines = [_coords(c.text or "") for ls in pm.iter(f"{_KML}LineString") for c in ls.iter(f"{_KML}coordinates")]
        lines = [ln for ln in lines if len(ln) >= 2]
        if lines:
            merged: List[List[Point]] = [list(lines[0])]
            for ln in lines[1:]:
                if _distance_m(merged[-1][-1], ln[0]) <= join_m:
                    merged[-1].extend(ln[1:] if _distance_m(merged[-1][-1], ln[0]) < 0.5 else ln)
                else:
                    merged.append(list(ln))
            length = sum(_distance_m(ln[i], ln[i + 1]) for ln in merged for i in range(len(ln) - 1))
            eles = [p[2] for ln in merged for p in ln]
            tracks.append({
                "name": name,
                "label": _label(name) or "Track",
                "length_km": round(length / 1000, 2),
                "min_ele_m": round(min(eles)),
                "max_ele_m": round(max(eles)),
                "lines": [[[round(p[1], 5), round(p[0], 5), round(p[2])] for p in simplify(ln, tolerance_m)] for ln in merged],
            })
            continue
        for el in pm.iter(f"{_KML}Point"):
            pts = _coords(el.findtext(f"{_KML}coordinates") or "")
            if pts and name:
                lon, lat, ele = pts[0]
                waypoints.append({"name": name, "lat": round(lat, 5), "lon": round(lon, 5), "ele_m": round(ele)})
            break
    if not tracks:
        raise ValueError("no tracks (LineString) in the KML")
    tracks.sort(key=lambda t: t["length_km"], reverse=True)
    tracks[0]["main"] = True  # the longest track is the main trail
    return {"tracks": tracks, "waypoints": waypoints}
