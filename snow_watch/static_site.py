"""Build a static copy of the snow page for GitHub Pages (no Python server needed).

GitHub Pages only serves files, so a scheduled GitHub Actions job runs `python app.py build-static`
every few hours. It fetches the forecasts, IMD information and satellite pictures, and writes them as
JSON and image files next to the page. The page sees `config.js` (window.SNOW_WATCH_STATIC) and reads
those files instead of calling the API.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .providers import _http_get_json

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
PAGE_FILES = ("forecast.css", "forecast.js", "map.js", "trail.json")
VERSIONED_IN_HTML = ("forecast.css", "map.js", "forecast.js")


def page_version(web_dir: Path = WEB_DIR) -> str:
    """Short fingerprint of the page's code, styles and trail: it changes whenever any of them change."""
    digest = hashlib.sha256()
    for name in PAGE_FILES + ("forecast.html",):
        digest.update(name.encode("utf-8") + b"\0" + (web_dir / name).read_bytes())
    return digest.hexdigest()[:10]


def versioned_html(html: str, version: str, config_tag: str) -> str:
    """Point the page at this build's files.

    GitHub Pages lets browsers reuse files for 10 minutes, and a reload re-checks only the page itself.
    Without a version in the file names, a browser could run old code (e.g. no trek route) after an update.
    """
    for name in VERSIONED_IN_HTML:
        html = re.sub(rf'\b(src|href)="{re.escape(name)}"', rf'\1="{name}?v={version}"', html)
    return html.replace('src="config.js"', f'src="config.js?v={config_tag}"')




def _previous_rainfall(previous_url: str) -> list:
    """IMD only publishes the latest day, so carry the stored history forward from the live site."""
    if not previous_url:
        return []
    try:
        data = _http_get_json(previous_url.rstrip("/") + "/data/imd_rainfall.json", timeout=20)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _previous_status(previous_url: str) -> Optional[Dict[str, Any]]:
    """The forecast snapshot the live site is showing now (None if there is no live site yet)."""
    if not previous_url:
        return None
    try:
        data = _http_get_json(previous_url.rstrip("/") + "/data/status.json", timeout=30)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def forecasts_loaded(status: Dict[str, Any]) -> Tuple[int, int]:
    """(forecasts that loaded, forecasts asked for) across every campsite and model."""
    models = [m for c in status.get("campsites") or [] for m in (c.get("models") or {}).values()]
    return sum(1 for m in models if isinstance(m, dict) and m.get("status") == "ok"), len(models)


def _hours_since(iso: Any) -> Optional[float]:
    try:
        when = datetime.fromisoformat(str(iso))
        return (datetime.now(timezone.utc) - when).total_seconds() / 3600 if when.tzinfo else None
    except ValueError:
        return None


def keep_live_copy(new: Dict[str, Any], live: Optional[Dict[str, Any]], max_live_age_h: float) -> Optional[str]:
    """Reason to keep the live page instead of publishing `new`, or None to publish.

    Weather services have busy spells where many requests fail. Publishing then would replace a
    complete forecast with gaps (whole campsites blank), so the live page stays up while it is
    reasonably fresh; the next hourly check tries again. Once the live page is older than
    `max_live_age_h`, the new build is published even if partial, since old data is worse.
    """
    if not live:
        return None
    new_ok, total = forecasts_loaded(new)
    live_ok, _ = forecasts_loaded(live)
    age = _hours_since(live.get("fetched_at"))
    if new_ok < live_ok and age is not None and age < max_live_age_h:
        return (
            f"only {new_ok} of {total} forecasts loaded, the live page has {live_ok}; "
            f"keeping the live page ({age:.1f} h old) and trying again at the next check"
        )
    return None


def _localise_images(overview: Dict[str, Any], satellite: Any, sat_dir: Path) -> int:
    """Download every image the satellite overview refers to and point its URLs at the local copy."""
    saved = 0

    def localise(url: Optional[str]) -> Optional[str]:
        nonlocal saved
        if not url:
            return None
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        source, kind = q.get("source", [""])[0], q.get("kind", [""])[0]
        date, item = q.get("date", [""])[0], q.get("item", [""])[0]
        try:
            data, ctype = satellite.image(source, kind, date, item)
        except Exception:
            return None
        ext = "png" if ctype == "image/png" else "jpg"
        name = f"{source}_{kind}_{item or date}.{ext}"
        (sat_dir / name).write_bytes(data)
        saved += 1
        return f"data/sat/{name}"

    for day in overview.get("daily") or []:
        if day.get("available"):
            day["photo_url"] = localise(day.get("photo_url"))
            day["snow_url"] = localise(day.get("snow_url"))
            if not day["photo_url"]:
                day.update({"available": False, "status": "no_image"})
    for key in ("sentinel2", "sentinel1", "hls"):
        kept = []
        for scene in overview.get(key) or []:
            scene["photo_url"] = localise(scene.get("photo_url"))
            if "snow_url" in scene:
                scene["snow_url"] = localise(scene.get("snow_url"))
            if scene["photo_url"]:
                kept.append(scene)
        overview[key] = kept
    return saved


def build_static_site(
    out_dir: str | Path,
    service: Any,
    satellite: Any = None,
    previous_url: str = "",
    refresh_hours: int = 3,
) -> Dict[str, Any]:
    """Fetch everything once and write a self-contained site to `out_dir`.

    Writes nothing (and returns published=False) when the fresh forecasts are worse than the
    live page's; see keep_live_copy.
    """
    out = Path(out_dir)
    data_dir = out / "data"
    sat_dir = data_dir / "sat"

    for rec in _previous_rainfall(previous_url):
        if isinstance(rec, dict) and rec.get("date"):
            service.storage.upsert_imd_rainfall("Chamoli", rec, rec.get("fetched_at") or "previous build")

    status = service.refresh(mode="live", notify=False)
    loaded, asked = forecasts_loaded(status)
    reason = keep_live_copy(status, _previous_status(previous_url), max_live_age_h=2 * refresh_hours)
    if reason:
        return {"published": False, "reason": reason, "fetched_at": status.get("fetched_at"), "forecasts_loaded": f"{loaded}/{asked}"}
    sat_dir.mkdir(parents=True, exist_ok=True)

    overview: Dict[str, Any] = {"error": "Satellite check is not enabled"}
    images = 0
    if satellite is not None:
        try:
            overview = satellite.overview()
            images = _localise_images(overview, satellite, sat_dir)
        except Exception as exc:
            overview = {"error": f"Satellite data unavailable: {exc}"}

    (data_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
    (data_dir / "satellite.json").write_text(json.dumps(overview), encoding="utf-8")
    (data_dir / "imd_rainfall.json").write_text(
        json.dumps(service.storage.get_imd_rainfall("Chamoli", limit=90)), encoding="utf-8"
    )

    shutil.copytree(WEB_DIR / "vendor", out / "vendor", dirs_exist_ok=True)
    for name in PAGE_FILES:
        shutil.copy2(WEB_DIR / name, out / name)
    version = page_version()
    config = {"generated_at": status.get("fetched_at"), "refresh_hours": refresh_hours, "page_version": version}
    config_js = f"window.SNOW_WATCH_STATIC = {json.dumps(config)};\n"
    (out / "config.js").write_text(config_js, encoding="utf-8")
    config_tag = hashlib.sha256(config_js.encode("utf-8")).hexdigest()[:10]
    html = versioned_html((WEB_DIR / "forecast.html").read_text(encoding="utf-8"), version, config_tag)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")  # serve files as-is (no Jekyll processing)

    return {
        "published": True,
        "out": str(out),
        "fetched_at": status.get("fetched_at"),
        "forecasts_loaded": f"{loaded}/{asked}",
        "overall_level": status.get("overall_level"),
        "satellite_images": images,
        "page_version": version,
    }
