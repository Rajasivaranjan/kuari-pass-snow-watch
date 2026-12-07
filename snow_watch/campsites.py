"""Kuari Pass Trek campsites & waypoints based on the Indiahikes quick itinerary."""

from dataclasses import dataclass, asdict
from typing import List, Dict, Any


@dataclass(frozen=True)
class Campsite:
    id: str
    name: str
    itinerary_day: str
    elevation_m: int
    elevation_ft: int
    latitude: float
    longitude: float
    exposure: str  # "valley", "forest", "meadow", "ridge"
    description: str
    indiahikes_url: str = "https://indiahikes.com/kuari-pass#quick-itinerary"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# Coordinates and elevations verified along the Garhwal Himalaya (Chamoli, Uttarakhand)
# Kuari Pass / Lord Curzon Trail corridor near Joshimath -> Karchi -> Khullara -> Kuari Pass -> Tali -> Auli.
KUARI_PASS_CAMPSITES: List[Campsite] = [
    Campsite(
        id="karchi_base",
        name="Karchi / Joshimath Base",
        itinerary_day="Day 1 & 6",
        elevation_m=2370,
        elevation_ft=7776,
        latitude=30.4981,
        longitude=79.6128,
        exposure="valley",
        description="Roadhead & staging village above Joshimath/Dhak along the Dhauliganga valley.",
    ),
    Campsite(
        id="akhrotghetta_gulling",
        name="Akhrotghetta / Gulling",
        itinerary_day="Day 2",
        elevation_m=2820,
        elevation_ft=9252,
        latitude=30.4786,
        longitude=79.5892,
        exposure="forest",
        description="First forest campsite nestled in oak, walnut, and rhododendron clearings.",
    ),
    Campsite(
        id="khullara",
        name="Khullara Campsite",
        itinerary_day="Day 3",
        elevation_m=3350,
        elevation_ft=10991,
        latitude=30.4606,
        longitude=79.5858,
        exposure="meadow",
        description="Primary high-altitude alpine meadow base camp beneath the Kuari Pass ridge.",
    ),
    Campsite(
        id="kuari_pass_summit",
        name="Kuari Pass Summit",
        itinerary_day="Day 4 (Summit)",
        elevation_m=3815,
        elevation_ft=12516,
        latitude=30.4475,
        longitude=79.5664,
        exposure="ridge",
        description="Exposed high mountain pass (Lord Curzon Trail) facing Nanda Devi & Dronagiri.",
    ),
    Campsite(
        id="tali",
        name="Tali Forest Camp",
        itinerary_day="Day 4 & 5",
        elevation_m=3300,
        elevation_ft=10827,
        latitude=30.4828,
        longitude=79.5667,
        exposure="forest",
        description="High forest campsite near Tali Lake and the traverse toward Gorson Bugyal.",
    ),
    Campsite(
        id="gorson_auli",
        name="Gorson Bugyal / Auli",
        itinerary_day="Day 5 Exit",
        elevation_m=2950,
        elevation_ft=9678,
        latitude=30.5150,
        longitude=79.5620,
        exposure="meadow",
        description="Expansive alpine bugyal ridge descending toward Auli ski slopes.",
    ),
]

CAMPSITE_BY_ID: Dict[str, Campsite] = {c.id: c for c in KUARI_PASS_CAMPSITES}

IMD_REGION_METADATA: Dict[str, Any] = {
    "state": "Uttarakhand",
    "district": "Chamoli",
    "nearest_imd_station": "Joshimath",
    "station_latitude": 30.5564,
    "station_longitude": 79.5650,
    "dehradun_bulletin_url": "https://mausam.imd.gov.in/dehradun/",
    "sachet_cap_rss_url": "https://sachet.ndma.gov.in/cap_public_website/rss/rss_uttarakhand.xml",
}
