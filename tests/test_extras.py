"""Tests for the IMD extras, the satellite check and their HTTP endpoints (no network)."""

from __future__ import annotations

import io
import json
import re
import struct
import tempfile
import unittest
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from snow_watch import imd
from snow_watch.campsites import CAMPSITE_BY_ID
from snow_watch.providers import IST, SampleScenarioProvider, parse_sachet_html_feed
from snow_watch.satellite import (
    TILE_DEG,
    TILE_NORTH,
    TILE_WEST,
    SatelliteService,
    S1_GRID_PX,
    S2_BOX,
    analyse_ndsi_tile,
    decode_paletted_png,
    decode_png,
    encode_png_rgba,
    parse_cmr_hls,
    parse_pc_s1_search,
    parse_pc_s2_search,
    scl_shares,
    scl_status,
    wet_snow_map,
    wet_snow_stats,
)
from snow_watch.server import SnowWatchHandler
from snow_watch.service import SnowWatchService
from snow_watch.storage import SnowWatchStorage


# --------------------------------------------------------------------------- fixtures
def _areas_page(areas, extra=""):
    return f'<html><script>{extra}\nvar map = {{"areas": {json.dumps(areas, indent=4)}, "x": 1}};</script></html>'


WARNING_DAY4 = _areas_page(
    [
        {"title": "BAGESHWAR", "id": "513", "color": "#008000", "balloonText": "BAGESHWAR :</br>No warning<p>Updated on:2026-12-07</p>"},
        {
            "title": "CHAMOLI",
            "id": "549",
            "color": "#FFA500",
            "balloonText": "CHAMOLI :</br><img src=warning_images/02.png style='width: 28px'><p>Heavy Snow</p></img>"
            "<img src=warning_images/07.png style='width: 28px'><p>Strong Surface Winds</p></img><p>Updated on:2026-12-07</p>",
        },
    ],
    extra='var check="Day_4";\n<input value="Day_1" checked="true" >December 7, 2026 <input value="Day_4">December 10, 2026',
)
NOWCAST = _areas_page(
    [{"title": "CHAMOLI", "id": "549", "color": "#FFFF00",
      "info": "<p>Light snow <\\/br><\\/br>Time of issue: 2026-12-07<\\/br>1200 Hrs<\\/br> Valid upto: 1500 Hrs <\\/p>"}]
)
RAINFALL = _areas_page(
    [{"title": "CHAMOLI", "id": "549", "color": "#0594FF", "info": "367%",
      "balloonText": "<h6>CHAMOLI</h6> <p><em>Date : 2026-12-06</br>Departure : 367%</br>Actual : 0.5 mm</br>Normal : 0.1 mm</em></p>"}],
    extra="Rainfall Recorded from 0830 hrs of 05-12-2026 to 0830 hrs of 06-12-2026",
)
JOSHIMATH = """
<table><caption>Joshimath</caption><tbody>
<tr>
  <td>7th December, Monday</td>
  <td class="text-center"><strong class="text-primary">4.0</strong> | <strong class="text-danger">16.0</strong></td>
  <td><img src="x.png"></td>
  <td><em>Mainly clear sky</em></td>
</tr>
<tr>
  <td>1st January, Friday</td>
  <td class="text-center"><strong class="text-primary">-2.0</strong> | <strong class="text-danger">9.0</strong></td>
  <td><img src="x.png"></td>
  <td><em>Light snow</em></td>
</tr>
</tbody></table>"""
SACHET_HTML = """
<dl>
<dd><a href="https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier=111">Watch: light rain/snow (2800 meter and above) over Chamoli</a></dd>
<dt><br><span class="comments">Fri, 04 Dec 2026 16:04:42 GMT</span></dt>
<dd><a href="https://sachet.ndma.gov.in/cap_public_website/FetchXMLFile?identifier=222">घना कोहरा हरिद्वार</a></dd>
<dt><br><span class="comments">Sun, 06 Dec 2026 05:07:24 GMT</span></dt>
</dl>"""
CAP_XML = """<?xml version="1.0"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
  <identifier>IN-111</identifier><sender>Uttarakhand-SDMA</sender><sent>2026-12-04T21:21:00+05:30</sent>
  <info><event>Thunderstorm with Lightning</event><urgency>Expected</urgency><severity>Moderate</severity>
    <certainty>Possible</certainty><effective>2026-12-04T21:21:00+05:30</effective><expires>2026-12-05T00:21:00+05:30</expires>
    <headline>Watch: light rain/snow</headline>
    <area><areaDesc>isolated places</areaDesc><polygon>30.0,79.0 30.0,80.0 31.0,80.0 31.0,79.0 30.0,79.0</polygon></area>
  </info>
</alert>"""


def _png(width, height, palette, rows, filters=None):
    """Encode an 8-bit paletted PNG; `filters` gives a PNG filter type per row (default 0)."""
    def paeth(a, b, c):
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        return a if pa <= pb and pa <= pc else (b if pb <= pc else c)

    raw = bytearray()
    prev = bytes(width)
    for y, row in enumerate(rows):
        f = (filters or [0] * height)[y]
        out = bytearray()
        for x in range(width):
            a = row[x - 1] if x else 0
            b = prev[x]
            c = prev[x - 1] if x else 0
            pred = {0: 0, 1: a, 2: b, 3: (a + b) >> 1, 4: paeth(a, b, c)}[f]
            out.append((row[x] - pred) & 255)
        raw += bytes([f]) + out
        prev = bytes(row)

    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)
    plte = b"".join(bytes(rgb) for rgb in palette)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"PLTE", plte) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


PALETTE = [(0, 255, 0), (0, 191, 255), (255, 255, 255), (240, 180, 100)]  # no snow, cloud, fill, snow (NDSI ~50)


def _tile(fill_index, snow_at=None):
    """512x512 GIBS-like tile filled with one class, optionally a 3x3 snow patch at (lat, lon)."""
    rows = [bytearray([fill_index]) * 512 for _ in range(512)]
    if snow_at:
        x = int((snow_at[1] - TILE_WEST) / TILE_DEG)
        y = int((TILE_NORTH - snow_at[0]) / TILE_DEG)
        for yy in range(y - 1, y + 2):
            for xx in range(x - 1, x + 2):
                rows[yy][xx] = 3
    return _png(512, 512, PALETTE, [bytes(r) for r in rows])


# --------------------------------------------------------------------------- IMD
class TestImdParsers(unittest.TestCase):
    def test_warning_page_with_hazards(self):
        w = imd.parse_warning_page(WARNING_DAY4)
        self.assertEqual(w["day"], "Day_4")
        self.assertEqual(w["date"], "2026-12-10")
        self.assertEqual(w["color"], "ORANGE")
        self.assertEqual(w["hazards"], ["Heavy Snow", "Strong Surface Winds"])
        self.assertEqual(w["issued"], "2026-12-07")

    def test_warning_page_without_chamoli_returns_none(self):
        self.assertIsNone(imd.parse_warning_page(_areas_page([{"title": "DEHRADUN", "id": "1"}])))
        self.assertIsNone(imd.parse_warning_page("<html>layout changed</html>"))

    def test_nowcast(self):
        n = imd.parse_nowcast_page(NOWCAST)
        self.assertEqual((n["color"], n["summary"]), ("YELLOW", "Light snow"))
        self.assertEqual((n["issue_date"], n["issued_at"], n["valid_until"]), ("2026-12-07", "12:00", "15:00"))

    def test_rainfall(self):
        r = imd.parse_rainfall_page(RAINFALL)
        self.assertEqual((r["date"], r["actual_mm"], r["normal_mm"]), ("2026-12-06", 0.5, 0.1))
        self.assertIn("2026-12-05", r["period"])

    def test_joshimath_forecast_handles_year_rollover(self):
        rows = imd.parse_joshimath_forecast(JOSHIMATH, today=date(2026, 12, 30))
        self.assertEqual([r["date"] for r in rows], ["2026-12-07", "2027-01-01"])
        self.assertEqual((rows[1]["min_c"], rows[1]["max_c"], rows[1]["remarks"]), (-2.0, 9.0, "Light snow"))

    def test_sachet_html_list_cap_and_polygon(self):
        items = imd.parse_sachet_list(SACHET_HTML)
        self.assertEqual([i["id"] for i in items], ["111", "222"])
        self.assertEqual(items[0]["published"], "2026-12-04T21:34:42+05:30")
        cap = imd.parse_cap_alert(CAP_XML)
        self.assertEqual((cap["event"], cap["severity"], cap["sender"]), ("Thunderstorm with Lightning", "Moderate", "Uttarakhand-SDMA"))
        self.assertEqual(len(cap["polygons"]), 1)
        self.assertEqual(len(imd.campsites_inside(cap["polygons"])), 6)  # the box covers the whole trek
        self.assertEqual(imd.campsites_inside([[(10.0, 10.0), (10.0, 11.0), (11.0, 11.0)]]), [])

    def test_html_feed_fallback_never_invents_a_colour(self):
        adv = parse_sachet_html_feed(SACHET_HTML)
        self.assertEqual(adv.alert_color, "UNKNOWN")  # state-wide list: no district colour, no validity window
        self.assertIn("unavailable", adv.headline)

    def test_rss_colour_uses_whole_words_and_the_trek_area(self):
        from snow_watch.providers import _advisory_from_sachet_entries

        url = "https://sachet.ndma.gov.in/x"
        scattered = _advisory_from_sachet_entries([("Watch: light snow at scattered places over Chamoli district.", "", url)])
        self.assertEqual(scattered.alert_color, "YELLOW")  # 'scattered' is not 'red'
        other = _advisory_from_sachet_entries([("Dense fog likely in Haridwar districts of Uttarakhand", "", url)])
        self.assertEqual(other.alert_color, "GREEN")  # another district: not a Chamoli warning
        red = _advisory_from_sachet_entries([("Red alert: extremely heavy snow over Chamoli", "", url)])
        self.assertEqual(red.alert_color, "RED")

    def test_provider_fails_soft_and_filters_alerts(self):
        now = datetime.now(IST)
        recent = now - timedelta(days=1)
        old = now - timedelta(days=20)
        sachet = SACHET_HTML.replace("Fri, 04 Dec 2026 16:04:42 GMT", recent.strftime("%a, %d %b %Y %H:%M:%S +0530")).replace(
            "Sun, 06 Dec 2026 05:07:24 GMT", old.strftime("%a, %d %b %Y %H:%M:%S +0530"))
        pages = {imd.SACHET_LIST_URL: sachet, imd.SACHET_CAP_URL.format(id="111"): CAP_XML, imd.NOWCAST_URL: NOWCAST}

        def fake_fetch(url):
            if url in pages:
                return pages[url]
            raise OSError("offline")

        x = imd.IMDExtrasProvider(fetch_text=fake_fetch).fetch_all()
        self.assertIn("error", x["warnings"])  # every warning page failed -> soft error, not an exception
        self.assertEqual(x["nowcast"]["summary"], "Light snow")
        self.assertEqual([a["id"] for a in x["alerts"]], ["111"])  # old alert dropped
        self.assertEqual(len(x["alerts"][0]["camps_inside"]), 6)


# --------------------------------------------------------------------------- satellite
class TestSatellite(unittest.TestCase):
    def test_png_decoder_all_filter_types(self):
        rows = [bytes([(x * 7 + y * 13) % 4 for x in range(9)]) for y in range(5)]
        data = _png(9, 5, PALETTE, rows, filters=[0, 1, 2, 3, 4])
        w, h, pal, got = decode_paletted_png(data)
        self.assertEqual((w, h, pal[:4]), (9, 5, PALETTE))
        self.assertEqual(got, rows)

    def test_viirs_flag_greys_are_not_snow(self):
        # Real VIIRS palettes add transparent greys for missing / failed / bad data after "cloud".
        khullara = CAMPSITE_BY_ID["khullara"]
        palette = PALETTE + [(150, 150, 150), (100, 100, 100), (60, 60, 60)]
        rows = [bytearray([1]) * 512 for _ in range(512)]
        x = int((khullara.longitude - TILE_WEST) / TILE_DEG)
        y = int((TILE_NORTH - khullara.latitude) / TILE_DEG)
        for yy in range(y - 1, y + 2):
            for xx in range(x - 1, x + 2):
                rows[yy][xx] = 6  # (60,60,60) "on-board bad data"
        png = _png(512, 512, palette, [bytes(r) for r in rows])
        trns = bytes([0, 0, 0, 255, 0, 0, 0])  # only the NDSI ramp entry (index 3) is opaque
        chunk = struct.pack(">I", len(trns)) + b"tRNS" + trns + struct.pack(">I", zlib.crc32(b"tRNS" + trns) & 0xFFFFFFFF)
        i = png.index(b"IDAT") - 4
        png = png[:i] + chunk + png[i:]
        a = analyse_ndsi_tile(png)
        self.assertNotEqual(a["camps"]["khullara"]["status"], "snow")
        self.assertEqual(a["snow_pct"], 0.0)

    def test_tile_analysis_per_camp(self):
        khullara = CAMPSITE_BY_ID["khullara"]
        a = analyse_ndsi_tile(_tile(1, snow_at=(khullara.latitude, khullara.longitude)))
        self.assertTrue(a["ready"])
        self.assertEqual(a["camps"]["khullara"]["status"], "snow")
        self.assertEqual(a["camps"]["karchi_base"]["status"], "cloud")
        self.assertGreater(a["cloud_pct"], 99)
        clear = analyse_ndsi_tile(_tile(0))
        self.assertEqual(clear["camps"]["tali"]["status"], "no_snow")
        self.assertEqual(clear["clear_pct"], 100.0)
        self.assertFalse(analyse_ndsi_tile(_tile(2))["ready"])  # all fill = not processed yet

    def test_falls_back_to_next_satellite_and_proxies_images(self):
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if "NDSI_Snow_Cover/default" in url:
                return _tile(2) if "VIIRS_NOAA20" in url else _tile(0)  # NOAA-20 not ready, NOAA-21 clear
            if "wms.cgi" in url:
                return b"IMG"
            raise OSError(url)

        sat = SatelliteService(fetch_bytes=fake_fetch)
        day = (datetime.now(IST).date() - timedelta(days=2)).isoformat()
        d = sat._day(day)
        self.assertTrue(d["available"])
        self.assertEqual(d["satellite"], "VIIRS_NOAA21")
        self.assertEqual(d["status"], "clear")
        data, ctype = sat.image("VIIRS_NOAA21", "photo", day)
        sat.image("VIIRS_NOAA21", "photo", day)  # second call served from cache
        self.assertEqual((data, ctype), (b"IMG", "image/jpeg"))
        self.assertEqual(sum(1 for u in calls if "wms.cgi" in u), 1)
        wms = [u for u in calls if "wms.cgi" in u][0]
        self.assertIn("BBOX=30.3%2C79.4%2C30.7%2C79.8", wms)  # WMS 1.3.0 EPSG:4326 = lat,lon order
        for bad in (("../etc", "photo", day), ("VIIRS_NOAA20", "photo", "2020-01-01"), ("VIIRS_NOAA20", "x", day), ("HLS_L30", "snow", day)):
            with self.assertRaises(ValueError):
                sat.image(*bad)

    def test_parse_cmr_hls(self):
        data = {"feed": {"entry": [
            {"producer_granule_id": "HLS.L30.T44RLU.2026330T051223.v2.0", "time_start": "2026-11-26T05:12:23Z", "cloud_cover": "0"},
            {"producer_granule_id": "HLS.S30.T44RLU.2026338T052000.v2.0", "time_start": "2026-12-04T05:20:00Z", "cloud_cover": "35"},
            {"producer_granule_id": "HLS.S30.T44RLV.2026338T052000.v2.0", "time_start": "2026-12-04T05:20:00Z", "cloud_cover": "40"},
            {"producer_granule_id": "something else", "time_start": "2026-12-05T05:00:00Z"},
        ]}}
        scenes = parse_cmr_hls(data)
        self.assertEqual([(s["date"], s["source"]) for s in scenes], [("2026-12-04", "HLS_S30"), ("2026-11-26", "HLS_L30")])
        self.assertEqual(scenes[0]["cloud_pct"], 35.0)
        self.assertEqual(scenes[0]["time_ist"], "10:50")


S2_NEW = "S2C_MSIL2A_20261206T052211_R062_T44RLU_20261206T082102"
S2_OLD = "S2B_MSIL2A_20261201T052159_R062_T44RLU_20261201T090052"
S2_SEARCH = {"features": [
    {"id": S2_OLD, "bbox": [78.9, 29.7, 80.1, 30.7], "properties": {"datetime": "2026-12-01T05:21:59Z", "platform": "sentinel-2b", "eo:cloud_cover": 4.5, "s2:mgrs_tile": "44RLU"}},
    {"id": S2_NEW, "bbox": [78.9, 29.7, 80.1, 30.7], "properties": {"datetime": "2026-12-06T05:22:11Z", "platform": "sentinel-2c", "eo:cloud_cover": 13.8, "s2:mgrs_tile": "44RLU"}},
    # an orbit slice that only clips the west edge of the tile must be ignored
    {"id": "S2C_MSIL2A_20261129T053111_R105_T44RLU_20261129T090000", "bbox": [78.9, 29.7, 79.1, 30.7], "properties": {"datetime": "2026-11-29T05:31:11Z", "platform": "sentinel-2c"}},
    {"id": "not-a-scene", "bbox": [0, 0, 1, 1], "properties": {}},
]}


def _scl_stats(hist_counts, hist_values):
    return {"type": "Feature", "properties": {"statistics": {"SCL_b1": {"histogram": [hist_counts, hist_values]}}}}


class TestSentinel2(unittest.TestCase):
    def test_search_keeps_full_cover_scenes_newest_first(self):
        scenes = parse_pc_s2_search(S2_SEARCH)
        self.assertEqual([s["id"] for s in scenes], [S2_NEW, S2_OLD])
        self.assertEqual((scenes[0]["date"], scenes[0]["time_ist"], scenes[0]["platform"]), ("2026-12-06", "10:52", "Sentinel-2C"))

    def test_scl_shares_and_status(self):
        # Kuari Pass box on 6 Dec: classes 2 (dark), 4 (veg), 5 (bare), 11 (snow)
        sh = scl_shares(_scl_stats([26.0, 1.0, 1155.0, 1356.0], [2.0, 4.0, 5.0, 11.0]))
        self.assertEqual(sh["snow_pct"], 54.0)  # share of the ground it could see (shadow excluded)
        self.assertEqual(scl_status(sh), "snow")
        # 45% cloud + 43% shadow leaves 12% visible: "can't tell", never "no snow"
        hidden = scl_shares(_scl_stats([45.0, 43.0, 12.0], [9.0, 2.0, 5.0]))
        self.assertEqual(hidden["visible_pct"], 12.0)
        self.assertEqual(scl_status(hidden), "cloud")
        self.assertEqual(scl_status(scl_shares(_scl_stats([10.0, 80.0, 10.0], [8.0, 2.0, 5.0]))), "unknown")
        self.assertEqual(scl_status({"snow_pct": 10, "visible_pct": 100, "cloud_pct": 0, "shadow_pct": 0}), "patchy")
        with self.assertRaises(ValueError):
            scl_shares(_scl_stats([5.0], [0.0]))  # only no-data pixels

    def test_service_stats_and_image_allow_list(self):
        posts = []

        def fake_post(url, feature):
            posts.append(url)
            return _scl_stats([80.0, 20.0], [11.0, 5.0]) if S2_NEW in url else _scl_stats([100.0], [5.0])

        def fake_fetch(url):
            if "stac/v1/search" in url:
                return json.dumps(S2_SEARCH).encode()
            if "/item/bbox/" in url:
                return b"\xff\xd8\xff\xe0jpeg"
            raise OSError(url)

        sat = SatelliteService(fetch_bytes=fake_fetch, post_json=fake_post)
        scenes = sat.sentinel2_scenes(today=date(2026, 12, 11))
        self.assertEqual(scenes[0]["camps"]["khullara"]["status"], "snow")
        self.assertEqual(scenes[1]["camps"]["khullara"]["status"], "no_snow")
        self.assertEqual([sc["clear"] for sc in scenes], [True, True])
        self.assertEqual(len(posts), 2 * 7)  # region + 6 camps per scene
        sat.sentinel2_scenes(today=date(2026, 12, 11))  # cached: no new requests
        self.assertEqual(len(posts), 14)
        data, ctype = sat.image("S2", "snow", "", S2_NEW)
        self.assertEqual(ctype, "image/jpeg")
        with self.assertRaises(ValueError):
            sat.image("S2", "photo", "", "S2A_MSIL2A_20990101T000000_R001_T00AAA_20990101T000000")  # not a known scene
        with self.assertRaises(ValueError):
            sat.image("S2", "photo", "", "../../etc/passwd")


class TestLatestClearSentinel2(unittest.TestCase):
    def _service(self, cloud_by_date):
        """Scenes on the given dates (newest first in the catalogue), each with this % cloud over the view."""
        feats = []
        for day, (cloud, tile_cloud) in cloud_by_date.items():
            ymd = day.replace("-", "")
            feats.append({"id": f"S2A_MSIL2A_{ymd}T052211_R062_T44RLU_{ymd}T082102", "bbox": [78.9, 29.7, 80.1, 30.7],
                          "properties": {"datetime": f"{day}T05:22:11Z", "platform": "sentinel-2a", "eo:cloud_cover": tile_cloud}})
        checked = set()

        def fake_post(url, feature):
            day = re.search(r"MSIL2A_(\d{8})", url).group(1)
            checked.add(day)
            cloud = next(c for d, (c, _) in cloud_by_date.items() if d.replace("-", "") == day)
            return _scl_stats([cloud, 100.0 - cloud], [9.0, 5.0])

        fetch = lambda url: json.dumps({"features": feats}).encode()  # noqa: E731
        return SatelliteService(fetch_bytes=fetch, post_json=fake_post), checked

    def test_adds_the_latest_cloud_free_scene_when_recent_ones_are_cloudy(self):
        sat, checked = self._service({
            "2026-12-11": (99.9, 98.8), "2026-12-08": (60.0, 55.0), "2026-12-06": (40.0, 30.0),
            "2026-11-26": (90.0, 85.0),  # tile mostly cloud: not even checked
            "2026-11-21": (2.0, 1.5), "2026-11-18": (0.0, 0.0),
        })
        scenes = sat.sentinel2_scenes(today=date(2026, 12, 11))
        self.assertEqual([sc["date"] for sc in scenes], ["2026-12-11", "2026-12-08", "2026-12-06", "2026-11-21"])
        self.assertEqual([sc["clear"] for sc in scenes], [False, False, False, True])
        self.assertTrue(scenes[-1]["older_clear"])
        self.assertNotIn("20261126", checked)
        self.assertNotIn("20261118", checked)  # stops at the first cloud-free one

    def test_no_extra_scene_when_a_recent_one_is_clear(self):
        sat, checked = self._service({"2026-12-11": (99.9, 98.8), "2026-12-08": (0.0, 2.2), "2026-11-21": (0.0, 1.5)})
        scenes = sat.sentinel2_scenes(today=date(2026, 12, 11))
        self.assertEqual([(sc["date"], sc["clear"]) for sc in scenes], [("2026-12-11", False), ("2026-12-08", True)])
        self.assertNotIn("20261121", checked)  # older than 12 days and not needed


# --------------------------------------------------------------------------- Sentinel-1 radar
def _filtered_png(width, height, color_type, channels, rows, filters=None):
    """Encode an 8-bit PNG of any colour type, with a PNG filter type per row (default 0)."""
    def paeth(a, b, c):
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        return a if pa <= pb and pa <= pc else (b if pb <= pc else c)

    stride, raw, prev = width * channels, bytearray(), bytes(width * channels)
    for y, row in enumerate(rows):
        f = (filters or [0] * height)[y]
        out = bytearray()
        for x in range(stride):
            a = row[x - channels] if x >= channels else 0
            b = prev[x]
            c = prev[x - channels] if x >= channels else 0
            out.append((row[x] - {0: 0, 1: a, 2: b, 3: (a + b) >> 1, 4: paeth(a, b, c)}[f]) & 255)
        raw += bytes([f]) + out
        prev = bytes(row)

    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b"")


def _grey_alpha(width, height, grey, alpha=255):
    return _filtered_png(width, height, 4, 2, [bytes([grey, alpha]) * width for _ in range(height)], [4] * height)


def _grid(values, alphas=None):
    """Rows of grey levels -> the (width, height, grey, alpha) grid wet_snow_map takes."""
    h, w = len(values), len(values[0])
    flat = bytes(v for row in values for v in row)
    alpha = bytes(a for row in alphas for a in row) if alphas else b"\xff" * len(flat)
    return w, h, flat, alpha


def _s1_feature(item_id, when, orbit, ring, direction="ascending"):
    return {"id": item_id, "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"datetime": when, "platform": "sentinel-1d", "sat:relative_orbit": orbit, "sat:orbit_state": direction}}


FULL_RING = [[79.3, 30.2], [79.9, 30.2], [79.9, 30.8], [79.3, 30.8], [79.3, 30.2]]
CAMPS_NOT_SW_RING = [[79.6, 30.2], [79.9, 30.2], [79.9, 30.8], [79.3, 30.8], [79.3, 30.46], [79.42, 30.46], [79.6, 30.2]]  # misses the SW corner only
SW_ONLY_RING = [[79.3, 30.2], [79.5, 30.2], [79.5, 30.42], [79.3, 30.42], [79.3, 30.2]]
EAST_RING = [[79.65, 30.2], [79.9, 30.2], [79.9, 30.8], [79.65, 30.8], [79.65, 30.2]]  # misses the camps
S1_NEW = "S1D_IW_GRDH_1SDV_20261205T124652_20261205T124717_005770_00B19B_rtc"
S1_63 = "S1D_IW_GRDH_1SDV_20261201T004238_20261201T004303_005704_00AF61_rtc"
S1_63_SW = "S1D_IW_GRDH_1SDV_20261201T004303_20261201T004328_005704_00AF61_rtc"
S1_165 = "S1D_IW_GRDH_1SDV_20261208T003431_20261208T003456_005806_00B2E5_rtc"
S1_REF_EARLY = "S1D_IW_GRDH_1SDV_20261006T124653_20261006T124718_004895_0094F0_rtc"
S1_REF_MID = "S1D_IW_GRDH_1SDV_20261018T124653_20261018T124718_005070_009978_rtc"
S1_SEARCH = {"features": [
    _s1_feature(S1_63_SW, "2026-12-01T00:43:16Z", 63, SW_ONLY_RING, "descending"),
    _s1_feature(S1_NEW, "2026-12-05T12:47:04.689750Z", 129, FULL_RING),
    _s1_feature(S1_63, "2026-12-01T00:42:51Z", 63, CAMPS_NOT_SW_RING, "descending"),
    _s1_feature(S1_165, "2026-12-08T00:34:43Z", 165, EAST_RING, "descending"),
    _s1_feature("../../etc/passwd", "2026-12-09T00:00:00Z", 129, FULL_RING),
]}
S1_REF_SEARCH = {"features": [
    _s1_feature(S1_REF_EARLY, "2026-10-06T12:47:05Z", 129, FULL_RING),
    _s1_feature(S1_REF_MID, "2026-10-18T12:47:05Z", 129, FULL_RING),
]}


class TestSentinel1(unittest.TestCase):
    def test_decodes_grey_alpha_and_rgb_pngs_with_every_filter(self):
        rows = [bytes((x * 37 + y * 11) & 255 for x in range(10)) for y in range(5)]
        for color_type, channels in ((4, 2), (2, 3), (6, 4), (0, 1)):
            width = 10 // channels
            data = _filtered_png(width, 5, color_type, channels, [r[: width * channels] for r in rows], [0, 1, 2, 3, 4])
            w, h, ch, got = decode_png(data)
            self.assertEqual((w, h, ch), (width, 5, channels))
            self.assertEqual(got, [r[: width * channels] for r in rows])

    def test_rgba_encoder_round_trips(self):
        pixels = bytes([37, 99, 235, 210, 0, 0, 0, 0] * 6)
        w, h, ch, rows = decode_png(encode_png_rgba(4, 3, pixels))
        self.assertEqual((w, h, ch, b"".join(rows)), (4, 3, 4, pixels))
        with self.assertRaises(ValueError):
            encode_png_rgba(4, 4, pixels)

    def test_wet_snow_needs_a_3_db_drop_and_skips_shadow_and_gaps(self):
        # grey 128 = -10 dB VV / -17 dB VH; grey 85 = 5 dB darker; grey 20 = radar shadow (-22.6 dB)
        ref_vv = _grid([[128] * 6, [128] * 6, [20] + [128] * 5, [128] * 6])
        ref_vh = _grid([[128] * 6] * 4)
        cur = _grid([[85, 85, 85, 128, 128, 128]] * 4, alphas=[[255] * 6] * 3 + [[0] + [255] * 5])
        valid, wet = wet_snow_map(cur, cur, ref_vv, ref_vh)
        self.assertEqual(valid[2 * 6], 0)  # shadow in the reference
        self.assertEqual(valid[3 * 6], 0)  # no radar data on this pass
        self.assertEqual(sum(valid), 22)
        # the 3x3 smoothing: column 2 still averages -3.3 dB (wet), column 3 only -1.7 dB (dry)
        self.assertEqual([wet[6 + x] for x in range(6)], [1, 1, 1, 0, 0, 0])
        unchanged, none = wet_snow_map(ref_vv, ref_vh, ref_vv, ref_vh)
        self.assertEqual(sum(none), 0)
        with self.assertRaises(ValueError):
            wet_snow_map(_grid([[1, 2]]), cur, ref_vv, ref_vh)

    def test_wet_snow_stats_per_camp(self):
        w, h = S1_GRID_PX
        summit = CAMPSITE_BY_ID["kuari_pass_summit"]
        sx = (summit.longitude - S2_BOX["min_lon"]) / (S2_BOX["max_lon"] - S2_BOX["min_lon"]) * w
        sy = (S2_BOX["max_lat"] - summit.latitude) / (S2_BOX["max_lat"] - S2_BOX["min_lat"]) * h
        valid = bytearray([1]) * (w * h)
        # wet snow within about 1.5 km of the summit only
        wet = bytearray(1 if (x - sx) ** 2 + (y - sy) ** 2 <= 20 ** 2 else 0 for y in range(h) for x in range(w))
        st = wet_snow_stats(valid, wet, w, h)
        self.assertEqual(st["camps"]["kuari_pass_summit"], {"wet_pct": 100.0, "valid_pct": 100.0, "status": "wet"})
        self.assertEqual(st["camps"]["karchi_base"]["status"], "no_wet")
        self.assertEqual(st["region"]["status"], "no_wet")  # about 1% of the whole view
        # mostly unusable ground (steep slopes): say we can't tell, never "no wet snow"
        st = wet_snow_stats(bytearray(w * h), bytearray(w * h), w, h)
        self.assertEqual(st["camps"]["khullara"], {"wet_pct": None, "valid_pct": 0.0, "status": "unknown"})
        self.assertIsNone(st["region"]["wet_pct"])

    def test_search_keeps_passes_that_see_every_camp(self):
        passes = parse_pc_s1_search(S1_SEARCH)
        self.assertEqual([p["id"] for p in passes], [S1_NEW, S1_63])  # 165 misses the camps; SW slice dropped
        new, older = passes
        self.assertEqual((new["date"], new["time_ist"], new["pass"], new["platform"], new["orbit"]), ("2026-12-05", "18:17", "evening", "Sentinel-1D", 129))
        self.assertTrue(new["covers_view"])
        self.assertEqual((older["pass"], older["direction"], older["covers_view"]), ("morning", "descending", False))

    def test_service_compares_with_october_on_the_same_orbit(self):
        fetched = []
        cur_png, ref_png = _grey_alpha(*S1_GRID_PX, 85), _grey_alpha(*S1_GRID_PX, 128)

        def fake_fetch(url):
            fetched.append(url)
            if "stac/v1/search" in url:
                return json.dumps(S1_REF_SEARCH if "datetime=2026-10-01" in url else S1_SEARCH).encode()
            if "/item/bbox/" in url and ".png" in url:
                return ref_png if "item=S1D_IW_GRDH_1SDV_202610" in url else cur_png
            if "/item/bbox/" in url and ".jpg" in url:
                return b"\xff\xd8\xff\xe0jpeg"
            raise OSError(url)

        sat = SatelliteService(fetch_bytes=fake_fetch, post_json=lambda url, payload: {})
        passes = sat.sentinel1_scenes()
        self.assertEqual(passes[0]["reference"], {"id": S1_REF_MID, "date": "2026-10-18", "time_ist": "18:17"})
        self.assertEqual(passes[0]["wet_snow"]["camps"]["khullara"]["status"], "wet")
        self.assertEqual(passes[0]["snow_url"], f"/api/satellite/image?source=S1&kind=snow&item={S1_NEW}")
        self.assertIsNone(passes[1]["reference"])  # no October pass on orbit 63: no wet-snow map
        self.assertIsNone(passes[1]["snow_url"])
        renders = [u for u in fetched if "/item/bbox/" in u]
        self.assertEqual(len(renders), 4)  # VV + VH for the pass and for its reference
        self.assertTrue(all("asset_as_band=true" in u and "resampling=average" in u for u in renders))
        n = len(fetched)
        sat.sentinel1_scenes()  # cached
        self.assertEqual(len(fetched), n)

        data, ctype = sat.image("S1", "snow", "", S1_NEW)
        self.assertEqual((ctype, data[:4]), ("image/png", b"\x89PNG"))
        self.assertEqual(sat.image("S1", "photo", "", S1_63)[1], "image/jpeg")
        with self.assertRaises(ValueError):
            sat.image("S1", "snow", "", S1_63)  # no wet-snow map for that pass
        with self.assertRaises(ValueError):
            sat.image("S1", "photo", "", S1_165)  # not a pass we listed
        with self.assertRaises(ValueError):
            sat.image("S1", "photo", "", "../../etc/passwd")


# --------------------------------------------------------------------------- service + HTTP
class _FakeSat:
    def overview(self):
        return {"daily": [], "hls": [], "camps": []}

    def image(self, source, kind, date_str, item=""):
        if source != "VIIRS_NOAA20":
            raise ValueError("unknown image")
        return b"\xff\xd8JPEG", "image/jpeg"


class TestExtrasIntegration(unittest.TestCase):
    def _call(self, service, path):
        handler = SnowWatchHandler.__new__(SnowWatchHandler)
        handler.server = SimpleNamespace(service=service, quiet=True)
        handler.path = path
        handler.headers = {}
        handler.rfile = io.BytesIO(b"")
        handler.wfile = io.BytesIO()
        status = {}
        handler.send_response = lambda code, *a: status.setdefault("code", int(code))
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.do_GET()
        return status["code"], handler.wfile.getvalue()

    def test_satellite_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "t.db"), satellite=_FakeSat())
            code, body = self._call(service, "/api/satellite")
            self.assertEqual(code, 200)
            self.assertIn("daily", json.loads(body))
            code, body = self._call(service, "/api/satellite/image?source=VIIRS_NOAA20&kind=photo&date=2026-12-06")
            self.assertEqual((code, body), (200, b"\xff\xd8JPEG"))
            code, _ = self._call(service, "/api/satellite/image?source=evil&kind=photo&date=2026-12-06")
            self.assertEqual(code, 400)
            plain = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "u.db"))
            self.assertEqual(self._call(plain, "/api/satellite")[0], 404)

    def test_refresh_stores_imd_rainfall_history(self):
        sim = SampleScenarioProvider()

        class FakeOpenMeteo:
            def fetch_all_models(self, campsite, forecast_days=15):
                return sim.generate_models(campsite, scenario="clear_window", forecast_days=forecast_days)

        class FakeIMD:
            def fetch_advisory(self):
                return sim.generate_imd("clear_window")

        class FakeExtras:
            def fetch_all(self):
                return {"warnings": [], "rainfall": {"date": "2026-12-06", "actual_mm": 0.5, "normal_mm": 0.1, "period": "p"},
                        "fetched_at": "2026-12-07T14:00:00+05:30"}

        with tempfile.TemporaryDirectory() as tmp:
            storage = SnowWatchStorage(db_path=Path(tmp) / "t.db")
            service = SnowWatchService(storage=storage, open_meteo=FakeOpenMeteo(), imd_provider=FakeIMD(), imd_extras=FakeExtras())
            snap = service.refresh(mode="live", notify=False)
            self.assertEqual(snap["imd_extras"]["rainfall_history"][0]["actual_mm"], 0.5)
            storage.upsert_imd_rainfall("Chamoli", {"date": "2026-12-06", "actual_mm": 0.7}, "later")
            self.assertEqual(storage.get_imd_rainfall("Chamoli")[0]["actual_mm"], 0.7)  # upsert, no duplicate
            sim_snap = service.refresh(mode="simulated", scenario="clear_window", notify=False)
            self.assertIsNone(sim_snap["imd_extras"])



class TestOpenMeteoPoliteness(unittest.TestCase):
    def test_retries_after_429_then_succeeds(self):
        import urllib.error
        from snow_watch import providers

        calls, sleeps = [], []
        original_get, original_sleep = providers._http_get_json, providers.time.sleep

        def flaky(url, timeout=12):
            calls.append(url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "2"} if len(calls) == 1 else {}, None)
            return {"ok": True}

        providers._http_get_json = flaky
        providers.time.sleep = sleeps.append
        try:
            self.assertEqual(providers._get_json_polite("https://api.open-meteo.com/v1/forecast?x"), {"ok": True})
        finally:
            providers._http_get_json, providers.time.sleep = original_get, original_sleep
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [2.0, 15.0])  # Retry-After first, then the default back-off

    def test_retries_busy_server_and_network_timeouts_but_not_bad_requests(self):
        import urllib.error
        from snow_watch import providers

        calls, sleeps = [], []
        original_get, original_sleep = providers._http_get_json, providers.time.sleep
        failures = [
            urllib.error.HTTPError("u", 503, "Service Unavailable", {}, None),
            urllib.error.URLError(TimeoutError("_ssl.c:994: The handshake operation timed out")),
        ]

        def flaky(url, timeout=12):
            calls.append(url)
            if failures:
                raise failures.pop(0)
            return {"ok": True}

        providers._http_get_json = flaky
        providers.time.sleep = sleeps.append
        try:
            self.assertEqual(providers._get_json_polite("https://api.open-meteo.com/v1/forecast?x"), {"ok": True})
            self.assertEqual((len(calls), sleeps), (3, [5.0, 15.0]))

            calls.clear(), sleeps.clear()
            failures.append(urllib.error.HTTPError("u", 400, "Bad Request", {}, None))
            with self.assertRaises(urllib.error.HTTPError):  # a bad request won't get better by waiting
                providers._get_json_polite("https://api.open-meteo.com/v1/forecast?x")
            self.assertEqual((len(calls), sleeps), (1, []))
        finally:
            providers._http_get_json, providers.time.sleep = original_get, original_sleep


class TestWeatherNextModels(unittest.TestCase):
    def test_weathernext_uses_the_ensemble_api_and_never_drives_alerts(self):
        from snow_watch import providers

        ids = [m[0] for m in providers.COMPARISON_MODELS]
        for model in ("google_weathernext3_ensemble_mean", "google_weathernext2_ensemble_mean"):
            self.assertIn(model, ids)
            self.assertNotIn(model, providers.CORE_MODEL_IDS)

        urls = []
        original = providers._get_json_polite

        def capture(url, timeout=25):
            urls.append(url)
            raise OSError("offline in tests")

        providers._get_json_polite = capture
        try:
            site = CAMPSITE_BY_ID["kuari_pass_summit"]
            om = providers.OpenMeteoProvider()
            mf = om.fetch_model(site, "google_weathernext3_ensemble_mean", "WN3", "Google")
            om.fetch_model(site, "ecmwf_ifs025", "ECMWF", "ECMWF")
        finally:
            providers._get_json_polite = original
        self.assertEqual(mf.status, "error")  # a failure is reported, not raised
        self.assertTrue(urls[0].startswith("https://ensemble-api.open-meteo.com/v1/ensemble?"), urls[0])
        self.assertIn("models=google_weathernext3_ensemble_mean", urls[0])
        self.assertTrue(urls[1].startswith("https://api.open-meteo.com/v1/forecast?"), urls[1])


def _snapshot(ok: int, failed: int, hours_old: float = 0.0) -> dict:
    from datetime import timezone

    when = (datetime.now(timezone.utc) - timedelta(hours=hours_old)).isoformat()
    models = {f"m{i}": {"status": "ok" if i < ok else "error"} for i in range(ok + failed)}
    return {"fetched_at": when, "campsites": [{"models": models}]}


class TestKeepLiveCopy(unittest.TestCase):
    def test_partial_build_does_not_replace_a_complete_recent_page(self):
        from snow_watch.static_site import forecasts_loaded, keep_live_copy

        self.assertEqual(forecasts_loaded(_snapshot(9, 39)), (9, 48))
        reason = keep_live_copy(_snapshot(9, 39), _snapshot(48, 0, hours_old=3), max_live_age_h=6)
        self.assertIn("only 9 of 48 forecasts loaded", reason)
        # publish: as good as the live page, no live page yet, or the live page is too old to keep
        self.assertIsNone(keep_live_copy(_snapshot(48, 0), _snapshot(48, 0, hours_old=3), max_live_age_h=6))
        self.assertIsNone(keep_live_copy(_snapshot(48, 0), _snapshot(9, 39, hours_old=1), max_live_age_h=6))
        self.assertIsNone(keep_live_copy(_snapshot(9, 39), None, max_live_age_h=6))
        self.assertIsNone(keep_live_copy(_snapshot(9, 39), _snapshot(48, 0, hours_old=7), max_live_age_h=6))

    def test_build_writes_nothing_when_keeping_the_live_page(self):
        from snow_watch import static_site

        class FailingOpenMeteo:
            def fetch_all_models(self, campsite, forecast_days=15):
                return {}

        class FakeIMD:
            def fetch_advisory(self):
                return SampleScenarioProvider().generate_imd("clear_window")

        original = static_site._previous_status, static_site._previous_rainfall
        static_site._previous_status = lambda url: _snapshot(48, 0, hours_old=3)
        static_site._previous_rainfall = lambda url: []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                service = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "b.db"), open_meteo=FailingOpenMeteo(), imd_provider=FakeIMD())
                summary = static_site.build_static_site(Path(tmp) / "site", service, None, previous_url="https://example.org/", refresh_hours=3)
                self.assertFalse(summary["published"])
                self.assertEqual(summary["forecasts_loaded"], "0/0")
                self.assertFalse((Path(tmp) / "site").exists())
        finally:
            static_site._previous_status, static_site._previous_rainfall = original


class TestStaticSite(unittest.TestCase):
    def test_build_writes_page_data_and_local_images(self):
        from snow_watch.static_site import build_static_site

        sim = SampleScenarioProvider()

        class FakeOpenMeteo:
            def fetch_all_models(self, campsite, forecast_days=15):
                return sim.generate_models(campsite, scenario="clear_window", forecast_days=forecast_days)

        class FakeIMD:
            def fetch_advisory(self):
                return sim.generate_imd("clear_window")

        class FakeSatellite:
            def overview(self):
                return {
                    "daily": [
                        {"date": "2026-12-06", "available": True, "photo_url": "/api/satellite/image?source=VIIRS_NOAA20&kind=photo&date=2026-12-06",
                         "snow_url": "/api/satellite/image?source=VIIRS_NOAA20&kind=snow&date=2026-12-06"},
                        {"date": "2026-12-05", "available": True, "photo_url": "/api/satellite/image?source=VIIRS_NOAA20&kind=photo&date=2026-12-05",
                         "snow_url": "/api/satellite/image?source=VIIRS_NOAA20&kind=snow&date=2026-12-05"},
                    ],
                    "sentinel2": [{"id": "S2X", "photo_url": "/api/satellite/image?source=S2&kind=photo&item=S2X",
                                   "snow_url": "/api/satellite/image?source=S2&kind=snow&item=S2X"}],
                    "hls": [],
                }

            def image(self, source, kind, date, item=""):
                if date == "2026-12-05":
                    raise OSError("upstream down")
                return (b"PNG", "image/png") if kind == "snow" else (b"JPG", "image/jpeg")

        with tempfile.TemporaryDirectory() as tmp:
            service = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "b.db"), open_meteo=FakeOpenMeteo(), imd_provider=FakeIMD())
            out = Path(tmp) / "site"
            summary = build_static_site(out, service, FakeSatellite(), previous_url="", refresh_hours=3)
            self.assertEqual(summary["satellite_images"], 4)
            for f in ("index.html", "forecast.js", "map.js", "forecast.css", "config.js", ".nojekyll", "vendor/leaflet/leaflet.js",
                      "data/status.json", "data/satellite.json", "data/imd_rainfall.json"):
                self.assertTrue((out / f).exists(), f)
            self.assertIn('"refresh_hours": 3', (out / "config.js").read_text())
            sat = json.loads((out / "data/satellite.json").read_text())
            self.assertEqual(sat["daily"][0]["photo_url"], "data/sat/VIIRS_NOAA20_photo_2026-12-06.jpg")
            self.assertTrue((out / "data/sat/VIIRS_NOAA20_snow_2026-12-06.png").exists())
            self.assertFalse(sat["daily"][1]["available"])  # its image failed -> shown as "no picture", not a broken image
            self.assertEqual(sat["sentinel2"][0]["snow_url"], "data/sat/S2_snow_S2X.png")
            status = json.loads((out / "data/status.json").read_text())
            self.assertEqual(len(status["campsites"]), 6)
            # the page must use relative paths so it works under https://<user>.github.io/<repo>/
            html_text = (out / "index.html").read_text()
            self.assertNotIn('src="/', html_text)
            self.assertNotIn('href="/', html_text)
            # each build names its own code, so browsers never keep running an older copy
            version = summary["page_version"]
            for name in ("map.js", "forecast.js", "forecast.css"):
                self.assertIn(f'"{name}?v={version}"', html_text)
                self.assertNotIn(f'"{name}"', html_text)
            self.assertIn('src="config.js?v=', html_text)
            self.assertIn(f'"page_version": "{version}"', (out / "config.js").read_text())
            self.assertTrue((out / "trail.json").exists())


if __name__ == "__main__":
    unittest.main()
