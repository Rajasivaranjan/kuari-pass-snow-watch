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


# Kuari Pass / Lord Curzon Trail (Chamoli, Uttarakhand): Karchi -> Akhrotghetta -> Khullara -> Kuari Pass -> Tali
# -> Gorson Bugyal -> Auli. Positions and heights are the campsite waypoints of a recorded GPS track of the trek
# (kuaripass_latest_2025.kml, the same track drawn on the map from web/trail.json).
KUARI_PASS_CAMPSITES: List[Campsite] = [
    Campsite(
        id="karchi_base",
        name="Karchi / Joshimath Base",
        itinerary_day="Day 1 & 6",
        elevation_m=2259,
        elevation_ft=7411,
        latitude=30.4854,
        longitude=79.6084,
        exposure="valley",
        description="Roadhead & staging village above Joshimath/Dhak along the Dhauliganga valley.",
    ),
    Campsite(
        id="akhrotghetta_gulling",
        name="Akhrotghetta / Gulling",
        itinerary_day="Day 2",
        elevation_m=2842,
        elevation_ft=9324,
        latitude=30.4696,
        longitude=79.6022,
        exposure="forest",
        description="First forest campsite nestled in oak, walnut, and rhododendron clearings.",
    ),
    Campsite(
        id="khullara",
        name="Khullara Campsite",
        itinerary_day="Day 3",
        elevation_m=3384,
        elevation_ft=11102,
        latitude=30.4601,
        longitude=79.5862,
        exposure="meadow",
        description="Primary high-altitude alpine meadow base camp beneath the Kuari Pass ridge.",
    ),
    Campsite(
        id="kuari_pass_summit",
        name="Kuari Pass Summit",
        itinerary_day="Day 4 (Summit)",
        elevation_m=3821,
        elevation_ft=12536,
        latitude=30.4458,
        longitude=79.5759,
        exposure="ridge",
        description="Exposed high mountain pass (Lord Curzon Trail) facing Nanda Devi & Dronagiri.",
    ),
    Campsite(
        id="tali",
        name="Tali Forest Camp",
        itinerary_day="Day 4 & 5",
        elevation_m=3340,
        elevation_ft=10958,
        latitude=30.4742,
        longitude=79.5727,
        exposure="forest",
        description="High forest campsite near Tali Lake and the traverse toward Gorson Bugyal.",
    ),
    Campsite(
        id="gorson_auli",
        name="Gorson Bugyal / Auli",
        itinerary_day="Day 5 Exit",
        elevation_m=3498,
        elevation_ft=11476,
        latitude=30.4966,
        longitude=79.5802,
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
