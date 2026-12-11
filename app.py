#!/usr/bin/env python3
"""Kuari Pass Snow Watch CLI & Web Server entrypoint."""

from __future__ import annotations

import argparse
import json
import sys
import time
import webbrowser
from pathlib import Path

from snow_watch.imd import IMDExtrasProvider
from snow_watch.satellite import SatelliteService
from snow_watch.server import run_server
from snow_watch.service import SnowWatchService
from snow_watch.storage import SnowWatchStorage


def _print_report(report: dict) -> None:
    print(f"\n=== Kuari Pass Snow Watch ({report['mode']}) ===")
    print(f"Verdict: {report.get('verdict_title', report['overall_level'])}")
    print(f"Summary: {report.get('verdict_description', '')}")
    print(
        f"Next 3 Days Snow: up to {report['peak_snow_72h_cm']} cm | "
        f"Snow on Ground: up to {report['peak_snow_depth_cm']} cm | "
        f"Alerts: {report['active_alert_count']}"
    )
    print("-" * 92)
    print(f"{'Day / Stop':<14} {'Campsite':<24} {'Altitude':>9} {'Status':<15} {'Plain-English Outlook'}")
    print("-" * 92)
    for rep in report["campsites"]:
        c = rep["campsite"]
        m = rep["metrics"]
        r = rep["readiness"]
        plain = r.get("plain", {})
        status_label = r.get("badge_label", r["level"])
        snow_txt = plain.get("snow_3day_text", f"{m['snowfall_72h_mean_cm']} cm")
        cold_txt = plain.get("cold_text", "")
        print(
            f"{c['itinerary_day']:<14} {c['name']:<24} {c['elevation_ft']:>6} ft "
            f"{status_label:<15} {snow_txt}; {cold_txt}"
        )

    alerts = [a for rep in report["campsites"] for a in rep["alerts"]]
    if alerts:
        print("\nImportant Safety Warnings & Packing Tips:")
        for a in alerts:
            print(f"  - [{a['campsite_name']}] {a['title']}")
            print(f"    What's happening: {a['message']}")
            print(f"    What to do:       {a['gear_advice']}")
    else:
        print("\nAll clear — no special snow or storm warnings right now.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kuari Pass Trek Snow Watch & Alert App")
    parser.add_argument("--db", default="snow_watch.db", help="Path to SQLite state DB")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Start the Snow Watch web dashboard & REST API")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--auto-refresh", type=int, default=30, help="Background refresh interval in minutes (0 to disable)")
    p_serve.add_argument("--open", action="store_true", help="Open browser automatically")
    p_serve.add_argument("--demo", choices=["western_disturbance", "clear_window", "rain_to_snow_transition"], help="Seed initial dashboard with a scenario")

    p_check = sub.add_parser("check", help="Run a one-shot snow watch check and print report")
    p_check.add_argument("--demo", choices=["western_disturbance", "clear_window", "rain_to_snow_transition"], help="Run against a built-in meteorological scenario")
    p_check.add_argument("--json", action="store_true", help="Output raw JSON")

    p_build = sub.add_parser("build-static", help="Build a static copy of the page (for GitHub Pages)")
    p_build.add_argument("--out", default="_site", help="Output folder (default: _site)")
    p_build.add_argument("--previous-url", default="", help="URL of the deployed site, to carry IMD rainfall history forward")
    p_build.add_argument("--refresh-hours", type=int, default=3, help="How often the hosted copy is rebuilt (shown on the page)")

    p_trail = sub.add_parser("import-trail", help="Convert a recorded GPS trek (KML) into web/trail.json for the Map tab")
    p_trail.add_argument("kml", help="Path to the .kml file")
    p_trail.add_argument("--out", default=str(Path(__file__).resolve().parent / "web" / "trail.json"))

    p_watch = sub.add_parser("watch", help="Continuously poll forecasts and dispatch alerts")
    p_watch.add_argument("--interval", type=int, default=1800, help="Polling interval in seconds (default 1800)")
    p_watch.add_argument("--demo", choices=["western_disturbance", "clear_window", "rain_to_snow_transition"])

    args = parser.parse_args(argv)
    cmd = args.command or "serve"

    if cmd == "import-trail":
        from snow_watch.trail import parse_kml_trail

        trail = parse_kml_trail(Path(args.kml).read_bytes())
        Path(args.out).write_text(json.dumps(trail, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
        for t in trail["tracks"]:
            print(f"{t['label']}: {t['length_km']} km, {t['min_ele_m']}-{t['max_ele_m']} m, {sum(len(ln) for ln in t['lines'])} points")
        print(f"{len(trail['waypoints'])} waypoints -> {args.out}")
        return 0

    if cmd == "build-static":
        import tempfile

        from snow_watch.static_site import build_static_site

        with tempfile.TemporaryDirectory() as tmp:  # never touches the local snow_watch.db
            build_service = SnowWatchService(
                storage=SnowWatchStorage(Path(tmp) / "build.db"), imd_extras=IMDExtrasProvider(), satellite=SatelliteService()
            )
            summary = build_static_site(
                args.out, build_service, build_service.satellite, args.previous_url, args.refresh_hours
            )
        print(json.dumps(summary, indent=2))
        return 0
    storage = SnowWatchStorage(args.db)
    service = SnowWatchService(storage=storage, imd_extras=IMDExtrasProvider(), satellite=SatelliteService())

    if cmd == "check":
        mode = "simulated" if args.demo else "live"
        report = service.refresh(mode=mode, scenario=args.demo or "western_disturbance", notify=True)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            _print_report(report)
        return 0

    if cmd == "watch":
        mode = "simulated" if args.demo else "live"
        print(f"Starting Kuari Pass Snow Watch daemon (mode={mode}, interval={args.interval}s)...")
        try:
            while True:
                report = service.refresh(mode=mode, scenario=args.demo or "western_disturbance", notify=True)
                _print_report(report)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nStopped watch.")
            return 0

    # serve
    if getattr(args, "demo", None):
        service.refresh(mode="simulated", scenario=args.demo, notify=False)

    server = run_server(
        host=args.host,
        port=args.port,
        service=service,
        auto_refresh_minutes=getattr(args, "auto_refresh", 30),
    )
    url = f"http://{args.host}:{args.port}"
    print(f"Kuari Pass Snow Watch running at {url}")
    if getattr(args, "open", False):
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
