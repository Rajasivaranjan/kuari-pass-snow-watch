import json
import unittest
from pathlib import Path

import shutil
import tempfile

from snow_watch.static_site import PAGE_FILES, WEB_DIR, page_version
from snow_watch.trail import parse_kml_trail, simplify

KML = b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Folder>
  <Placemark><name>Kuari pass 1</name><LineString><coordinates>
    79.60850,30.48540,2221 79.60000,30.47500,2600 79.59000,30.46500,3000 79.58600,30.46000,3380
  </coordinates></LineString></Placemark>
  <Placemark><name>KhullaraToKuariTop</name><MultiGeometry>
    <LineString><coordinates>79.5874,30.4598,3380 79.5830,30.4560,3600</coordinates></LineString>
    <LineString><coordinates>79.5830,30.4560,3600 79.5759,30.4458,3820</coordinates></LineString>
  </MultiGeometry></Placemark>
  <Placemark><name>Water source</name><description>Coords: 30.460054, 79.586 Time: Dec 4, 2020 10:33:12 AM</description>
    <Point><coordinates>79.585999,30.460054,3384</coordinates></Point></Placemark>
  <Placemark><name>No position</name><Point><coordinates>bad</coordinates></Point></Placemark>
</Folder></Document></kml>"""


class TestTrail(unittest.TestCase):
    def test_tracks_waypoints_and_no_recording_times(self):
        trail = parse_kml_trail(KML)
        main, summit = trail["tracks"]
        self.assertTrue(main.get("main"))
        self.assertEqual(main["lines"][0][0], [30.4854, 79.6085, 2221])  # [lat, lon, elevation]
        self.assertEqual((main["min_ele_m"], main["max_ele_m"]), (2221, 3380))
        # the two touching pieces become one line, without repeating the shared point
        self.assertEqual(summit["label"], "Khullara → Kuari Top")
        self.assertEqual(len(summit["lines"]), 1)
        self.assertEqual(len(summit["lines"][0]), 3)
        self.assertGreater(summit["length_km"], 1.0)
        self.assertEqual(trail["waypoints"], [{"name": "Water source", "lat": 30.46005, "lon": 79.586, "ele_m": 3384}])
        self.assertNotIn("2020", json.dumps(trail))

    def test_simplify_drops_points_on_a_straight_line_only(self):
        straight = [(79.0 + i * 0.001, 30.0, 0.0) for i in range(10)]
        self.assertEqual(simplify(straight), [straight[0], straight[-1]])
        bent = straight[:5] + [(79.005, 30.001, 0.0)] + straight[6:]  # one point 110 m off the line
        self.assertIn((79.005, 30.001, 0.0), simplify(bent))

    def test_needs_a_track(self):
        with self.assertRaises(ValueError):
            parse_kml_trail(b'<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark><name>x</name></Placemark></kml>')

    def test_page_version_changes_when_the_trail_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            web = Path(tmp)
            for name in PAGE_FILES + ("forecast.html",):
                shutil.copy2(Path(WEB_DIR) / name, web / name)
            before = page_version(web)
            self.assertEqual(page_version(web), before)
            (web / "trail.json").write_text('{"tracks": [], "waypoints": []}', encoding="utf-8")
            self.assertNotEqual(page_version(web), before)

    def test_trail_file_ships_with_the_page(self):
        self.assertIn("trail.json", PAGE_FILES)
        trail = json.loads((Path(WEB_DIR) / "trail.json").read_text(encoding="utf-8"))
        self.assertTrue(trail["tracks"] and trail["waypoints"])


if __name__ == "__main__":
    unittest.main()
