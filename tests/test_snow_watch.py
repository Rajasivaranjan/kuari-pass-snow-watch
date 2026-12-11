"""Unit & integration tests for Kuari Pass Snow Watch."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from snow_watch.alerts import compute_ensemble_metrics, evaluate_campsite_alerts
from snow_watch.campsites import CAMPSITE_BY_ID, KUARI_PASS_CAMPSITES
from snow_watch.providers import (
    CORE_MODEL_IDS,
    IMDProvider,
    SampleScenarioProvider,
    parse_imd_mausam_district_html,
    parse_open_meteo_payload,
    parse_sachet_cap_rss,
    split_past_days,
)
from snow_watch.server import SnowWatchHandler
from snow_watch.service import SnowWatchService
from snow_watch.storage import SnowWatchStorage


class TestCampsites(unittest.TestCase):
    def test_indiahikes_campsites_present(self):
        ids = {c.id for c in KUARI_PASS_CAMPSITES}
        self.assertEqual(len(KUARI_PASS_CAMPSITES), 6)
        self.assertTrue({"karchi_base", "akhrotghetta_gulling", "khullara", "kuari_pass_summit", "tali", "gorson_auli"}.issubset(ids))
        self.assertEqual(CAMPSITE_BY_ID["kuari_pass_summit"].elevation_m, 3821)
        self.assertEqual(CAMPSITE_BY_ID["khullara"].elevation_m, 3384)


class TestProvidersParsing(unittest.TestCase):
    def test_open_meteo_payload_normalization(self):
        camp = CAMPSITE_BY_ID["khullara"]
        payload = {
            "elevation": 3350.0,
            "hourly": {
                "time": ["2026-12-07T00:00", "2026-12-07T01:00"],
                "temperature_2m": [-2.0, -3.5],
                "precipitation": [1.5, 2.0],
                "snowfall": [1.4, 2.1],
                "snow_depth": [0.18, 0.20],  # meters -> should become 18.0, 20.0 cm
                "wind_speed_10m": [15.0, 22.0],
                "wind_gusts_10m": [28.0, 40.0],
                "weather_code": [73, 75],
            },
            "daily": {
                "time": ["2026-12-07"],
                "temperature_2m_min": [-3.5],
                "temperature_2m_max": [-2.0],
                "snowfall_sum": [3.5],
                "precipitation_sum": [3.5],
                "wind_gusts_10m_max": [40.0],
                "weather_code": [75],
            },
        }
        mf = parse_open_meteo_payload(
            payload=payload,
            campsite=camp,
            model_id="ecmwf_ifs025",
            model_label="ECMWF IFS 0.25°",
            provider_label="ECMWF via Open-Meteo",
        )
        self.assertEqual(mf.status, "ok")
        self.assertEqual(len(mf.hourly), 2)
        self.assertEqual(mf.hourly[0].snow_depth_cm, 18.0)
        self.assertEqual(mf.hourly[1].snow_depth_cm, 20.0)
        # Freezing level estimated via lapse rate when absent
        self.assertIsNotNone(mf.hourly[0].freezing_level_m)
        self.assertLess(mf.hourly[0].freezing_level_m, camp.elevation_m)
        self.assertEqual(mf.daily[0].snow_depth_max_cm, 20.0)

    def test_parse_sachet_cap_rss_chamoli_orange(self):
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>SACHET Uttarakhand</title>
          <item>
            <title>Orange Alert: Heavy Snowfall in Chamoli District</title>
            <description>Heavy snowfall expected above 2800m in Chamoli and Joshimath over next 48 hours.</description>
            <link>https://mausam.imd.gov.in/dehradun/</link>
          </item>
        </channel></rss>"""
        adv = parse_sachet_cap_rss(rss_xml, district="Chamoli")
        self.assertEqual(adv.status, "ok")
        self.assertEqual(adv.alert_color, "ORANGE")
        self.assertIn("Chamoli", adv.headline)

    def test_parse_imd_district_warning(self):
        prov = IMDProvider(bearer_token="dummy-token")
        adv = prov._parse_imd_district_warning(
            [{"District": "Chamoli", "Day_1": "Heavy snow warning", "Color": "RED"}],
            fetched="2026-12-07T12:00:00+05:30",
        )
        self.assertIsNotNone(adv)
        assert adv is not None
        self.assertEqual(adv.alert_color, "RED")
        self.assertEqual(adv.source, "IMD Official API")

    def test_parse_imd_mausam_public_html(self):
        sample_html = """
        {
            "title": "CHAMOLI",
            "id": "549",
            "color": "#008000",
            "balloonText": "CHAMOLI :<\\/br>No warning<p>Updated on:2026-12-07<\\/p>"
        }
        """
        adv = parse_imd_mausam_district_html(sample_html, district="Chamoli")
        self.assertIsNotNone(adv)
        assert adv is not None
        self.assertEqual(adv.status, "ok")
        self.assertEqual(adv.alert_color, "GREEN")
        self.assertIn("No Weather Warning", adv.headline)


class TestAlertEngine(unittest.TestCase):
    def test_western_disturbance_triggers_warnings(self):
        sim = SampleScenarioProvider()
        khullara = CAMPSITE_BY_ID["khullara"]
        models = sim.generate_models(khullara, scenario="western_disturbance")
        imd = sim.generate_imd(scenario="western_disturbance")
        metrics = compute_ensemble_metrics(khullara, models)
        alerts, readiness = evaluate_campsite_alerts(khullara, metrics, imd=imd)

        self.assertEqual(readiness["level"], "WARNING")
        self.assertGreater(metrics.snowfall_72h_mean_cm, 15.0)
        rule_codes = {a.rule_code for a in alerts}
        self.assertIn("IMD_ORANGE", rule_codes)
        self.assertTrue("HEAVY_SNOWFALL_24H" in rule_codes or "SNOW_STORM_72H" in rule_codes)
        self.assertIn("BLIZZARD_WHITEOUT", rule_codes)

    def test_clear_window_has_high_safety_score(self):
        sim = SampleScenarioProvider()
        gulling = CAMPSITE_BY_ID["akhrotghetta_gulling"]
        models = sim.generate_models(gulling, scenario="clear_window")
        imd = sim.generate_imd(scenario="clear_window")
        metrics = compute_ensemble_metrics(gulling, models)
        alerts, readiness = evaluate_campsite_alerts(gulling, metrics, imd=imd)

        self.assertEqual(metrics.snowfall_72h_mean_cm, 0.0)
        self.assertGreaterEqual(readiness["score"], 85)
        self.assertEqual(readiness["level"], "CLEAR")
        self.assertEqual(len(alerts), 0)

    def test_rain_to_snow_triggers_freezing_line_crossing(self):
        sim = SampleScenarioProvider()
        khullara = CAMPSITE_BY_ID["khullara"]
        models = sim.generate_models(khullara, scenario="rain_to_snow_transition")
        imd = sim.generate_imd(scenario="rain_to_snow_transition")
        metrics = compute_ensemble_metrics(khullara, models)
        alerts, _ = evaluate_campsite_alerts(khullara, metrics, imd=imd)
        rule_codes = {a.rule_code for a in alerts}
        self.assertIn("FREEZING_LINE_CROSSING", rule_codes)


class TestStorageAndHTTPHandlers(unittest.TestCase):
    def _invoke_handler(self, service: SnowWatchService, method: str, path: str, body: dict | None = None):
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        handler = SnowWatchHandler.__new__(SnowWatchHandler)
        handler.server = SimpleNamespace(service=service, quiet=True)
        handler.path = path
        handler.command = method
        handler.request_version = "HTTP/1.1"
        handler.headers = {"Content-Length": str(len(raw_body))}
        handler.rfile = io.BytesIO(raw_body)
        handler.wfile = io.BytesIO()
        status_holder = {}

        def send_response(code, message=None):
            status_holder["code"] = code

        def send_header(k, v):
            status_holder.setdefault("headers", {})[k] = v

        def end_headers():
            pass

        handler.send_response = send_response
        handler.send_header = send_header
        handler.end_headers = end_headers

        if method == "GET":
            handler.do_GET()
        else:
            handler.do_POST()
        return status_holder["code"], handler.wfile.getvalue()

    def test_service_storage_and_http_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test_snow.db"
            storage = SnowWatchStorage(db_path=db_path)
            service = SnowWatchService(storage=storage)

            # Seed simulated snapshot
            snap = service.refresh(mode="simulated", scenario="western_disturbance", notify=False)
            self.assertGreater(snap["total_alert_count"], 0)
            self.assertEqual(snap["overall_level"], "WARNING")

            # 1. HTML root serves cleanly
            code, raw_html = self._invoke_handler(service, "GET", "/")
            self.assertEqual(code, 200)
            self.assertIn("Kuari Pass Snow Watch", raw_html.decode("utf-8"))

            # 2. GET /api/status
            code, raw_status = self._invoke_handler(service, "GET", "/api/status")
            self.assertEqual(code, 200)
            status_data = json.loads(raw_status.decode("utf-8"))
            self.assertEqual(len(status_data["campsites"]), 6)

            # 3. Acknowledge first alert
            first_alert_id = status_data["campsites"][2]["alerts"][0]["id"]
            code, raw_ack = self._invoke_handler(
                service, "POST", f"/api/alerts/{first_alert_id}/ack", {"acknowledged": True}
            )
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(raw_ack.decode("utf-8"))["acknowledged"])

            # 4. Update alert rules via POST /api/rules
            code, raw_rules = self._invoke_handler(
                service, "POST", "/api/rules", {"rules": {"snow_watch_24h_cm": 3.5}}
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw_rules.decode("utf-8"))["rules"]["snow_watch_24h_cm"], 3.5)

            # 5. Switch scenario via POST /api/refresh
            code, raw_ref = self._invoke_handler(
                service, "POST", "/api/refresh", {"mode": "simulated", "scenario": "clear_window"}
            )
            self.assertEqual(code, 200)
            ref_res = json.loads(raw_ref.decode("utf-8"))
            self.assertEqual(ref_res["mode"], "simulated:clear_window")
            self.assertEqual(ref_res["overall_level"], "ADVISORY" if ref_res["active_alert_count"] > 0 else "CLEAR")



class TestPastDaysAndComparisonModels(unittest.TestCase):
    def _payload(self, days, snow_per_hour, depth_m=0.1, null_tail_hours=0):
        times = [f"{d}T{h:02d}:00" for d in days for h in range(24)]
        n = len(times)
        snow = [snow_per_hour] * n
        for i in range(n - null_tail_hours, n):
            snow[i] = None
        return {
            "elevation": 3350.0,
            "hourly": {
                "time": times,
                "temperature_2m": [-3.0] * n,
                "apparent_temperature": [-8.0] * n,
                "snowfall": snow,
                "rain": [0.0] * n,
                "snow_depth": [depth_m] * n,
            },
            "daily": {"time": list(days)},
        }

    def test_split_past_days_moves_history_out_of_forecast(self):
        camp = CAMPSITE_BY_ID["khullara"]
        payload = self._payload(["2026-12-05", "2026-12-06", "2026-12-07"], 0.5)
        mf = parse_open_meteo_payload(payload, camp, "ecmwf_ifs025", "ECMWF IFS 0.25°", "ECMWF via Open-Meteo")
        split_past_days(mf, today="2026-12-07")
        self.assertEqual([d.date for d in mf.past_daily], ["2026-12-05", "2026-12-06"])
        self.assertEqual([d.date for d in mf.daily], ["2026-12-07"])
        # Forecast hourly window still starts at today 00:00, so alert windows are unchanged
        self.assertEqual(len(mf.hourly), 24)
        self.assertTrue(mf.hourly[0].timestamp.startswith("2026-12-07T00"))
        past = mf.past_daily[0]
        self.assertEqual(past.hours_covered, 24)
        self.assertEqual(past.snowfall_sum_cm, 12.0)
        self.assertEqual(past.snow_depth_end_cm, 10.0)
        self.assertEqual(past.rain_sum_mm, 0.0)
        self.assertEqual(past.apparent_temp_min_c, -8.0)
        self.assertEqual(mf.to_dict()["past_daily"][1]["date"], "2026-12-06")

    def test_model_horizon_end_is_marked_incomplete(self):
        camp = CAMPSITE_BY_ID["khullara"]
        payload = self._payload(["2026-12-07", "2026-12-08"], 0.2, null_tail_hours=10)
        mf = parse_open_meteo_payload(payload, camp, "meteofrance_seamless", "Météo-France", "Météo-France via Open-Meteo")
        self.assertEqual(mf.daily[0].hours_covered, 24)
        self.assertEqual(mf.daily[1].hours_covered, 14)  # page shows "—" for days under 20 hours

    def test_comparison_models_are_returned_but_never_drive_alerts(self):
        sim = SampleScenarioProvider()

        class FakeOpenMeteo:
            def fetch_all_models(self, campsite, forecast_days=15):
                models = sim.generate_models(campsite, scenario="clear_window", forecast_days=forecast_days)
                gem = sim.generate_models(campsite, scenario="clear_window", forecast_days=forecast_days)["ecmwf_ifs025"]
                gem.model_id, gem.status = "gem_seamless", "ok"
                for p in gem.hourly:
                    p.snowfall_cm = 5.0  # absurd blizzard only in the comparison model
                models["gem_seamless"] = gem
                return models

        class FakeIMD:
            def fetch_advisory(self):
                return sim.generate_imd("clear_window")

        with tempfile.TemporaryDirectory() as tmp:
            service = SnowWatchService(
                storage=SnowWatchStorage(db_path=Path(tmp) / "t.db"), open_meteo=FakeOpenMeteo(), imd_provider=FakeIMD()
            )
            snap = service.refresh(mode="live", notify=False)
        self.assertEqual(snap["alert_model_ids"], list(CORE_MODEL_IDS))
        for rep in snap["campsites"]:
            self.assertIn("gem_seamless", rep["models"])  # shown in the grids
            self.assertNotIn("gem_seamless", rep["metrics"]["models_available"])  # not in the alert ensemble
            self.assertEqual(rep["metrics"]["snowfall_24h_max_cm"], 0.0)
            # The comparison model's blizzard must not trigger snowfall or disagreement alerts
            # (DEEP_SNOWPACK can still fire: the clear-window scenario has old snow on the ground).
            fired = {a["rule_code"] for a in rep["alerts"]}
            self.assertFalse(fired & {"HEAVY_SNOWFALL_24H", "FRESH_SNOW_WATCH_24H", "SNOW_STORM_72H", "MODEL_DIVERGENCE"})
            # Stored snapshot keeps only the first 96 hourly points per model
            self.assertLessEqual(len(rep["models"]["ecmwf_ifs025"]["hourly"]), 96)


class TestReviewFixes(unittest.TestCase):
    def test_zero_feels_like_is_kept(self):
        camp = CAMPSITE_BY_ID["khullara"]
        payload = {"hourly": {"time": ["2026-12-07T06:00"], "temperature_2m": [6.0], "apparent_temperature": [0.0], "snowfall": [0.0]}}
        mf = parse_open_meteo_payload(payload, camp, "ecmwf_ifs025", "ECMWF", "x")
        self.assertEqual(mf.hourly[0].apparent_temperature_c, 0.0)

    def test_alert_windows_look_ahead_from_the_current_hour(self):
        from datetime import datetime, timedelta
        from snow_watch.providers import IST
        from snow_watch.service import _from_hour

        sim = SampleScenarioProvider()
        mf = sim.generate_models(CAMPSITE_BY_ID["khullara"], scenario="clear_window", forecast_days=3)["ecmwf_ifs025"]
        start = datetime.fromisoformat(mf.hourly[0].timestamp)
        # 30 cm fell in the first hours; at +10 h it is in the past and must not count as "next 24 h"
        for p in mf.hourly[:6]:
            p.snowfall_cm = 5.0
        key = (start + timedelta(hours=10)).strftime("%Y-%m-%dT%H")
        later = _from_hour(mf, key)
        self.assertTrue(later.hourly[0].timestamp.startswith(key))
        self.assertEqual(len(mf.hourly) - len(later.hourly), 10)
        self.assertEqual(compute_ensemble_metrics(CAMPSITE_BY_ID["khullara"], {"m": later}).snowfall_24h_max_cm, 0.0)

    def test_alerts_seen_first_by_a_silent_refresh_are_notified_later(self):
        import snow_watch.service as service_mod

        sent = []
        original = service_mod.dispatch_notifications
        service_mod.dispatch_notifications = lambda alerts, cfg: sent.extend(a.id for a in alerts) or {"dispatched": len(alerts), "alert_ids": [a.id for a in alerts]}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                service = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "n.db"))
                first = service.refresh(mode="simulated", scenario="western_disturbance", notify=False)  # page refresh
                self.assertEqual(sent, [])
                service.refresh(mode="simulated", scenario="western_disturbance", notify=True)  # background
                self.assertEqual(len(sent), first["total_alert_count"])
                sent.clear()
                service.refresh(mode="simulated", scenario="western_disturbance", notify=True)
                self.assertEqual(sent, [])  # already sent: not again
        finally:
            service_mod.dispatch_notifications = original

    def test_static_files_stay_inside_web(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = SnowWatchService(storage=SnowWatchStorage(db_path=Path(tmp) / "s.db"))
            for path in ("/.", "/./", "/../web", "/../app.py", "/../snow_watch/server.py", "/..%2Fapp.py"):
                code, _ = self._get(service, path)
                self.assertEqual(code, 404, path)
            self.assertEqual(self._get(service, "/forecast")[0], 200)
            self.assertEqual(self._get(service, "/config.js")[0], 200)

    def _get(self, service, path):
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


if __name__ == "__main__":
    unittest.main()
