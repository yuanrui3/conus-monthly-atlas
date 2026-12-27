#!/usr/bin/env python3
"""Check two published station-months against an independent USGS daily endpoint.

The daily observations verify calendar-month selection and monthly-mean semantics;
they do not independently validate the original USGS measurements. Standard library
only. Run after water_build.py, with an optional --cache-dir outside the repository.
"""

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import water_build as wb
import water_usgs as usgs

ROOT = Path(__file__).resolve().parents[1]
CASES = [("03335500", 2006), ("01646500", 2025)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, required=True)
    args = parser.parse_args()
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    dataset_path = ROOT / "docs/data/water_streamflow.json"
    raw_dataset = dataset_path.read_bytes()
    dataset = json.loads(raw_dataset)
    stations = {s["id"]: s for s in dataset["stations"]}
    checks = []
    for site, year in CASES:
        requests = []
        means = usgs.daily(wb.fetch, args.cache_dir, requests, year, 11,
                           monitoring_location_id="USGS-" + site)
        station = stations["USGS-" + site]
        if dataset["metadata"]["source"]["statisticsUrl"] == usgs.STATS_URL:
            daily_mean = means[site, station["seriesId"]]
        else:
            # The frozen snapshot uses legacy numeric IDs. Only compare unambiguous sites.
            (daily_mean,) = [v for (key, _), v in means.items() if key == site]
        published = station["annualMeansCfs"][station["years"].index(year)]
        # These two source monthly values are reported to whole cubic feet/second.
        # Check agreement at that reported precision, not false decimal equality.
        agrees = published is not None and abs(daily_mean - published) <= 0.5
        checks.append({"station": station["id"], "name": station["name"], "year": year,
                       "month": 11, "approvedDailyCount": 30,
                       "dailyMeanCfs": daily_mean, "publishedMonthlyMeanCfs": published,
                       "absoluteDifferenceCfs": abs(daily_mean - published) if published is not None else None,
                       "toleranceCfs": 0.5, "passed": agrees, "sourceUrl": requests[0]["url"],
                       "sourceSha256": requests[0]["sha256"]})
    report = {"generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(),
              "passed": all(c["passed"] for c in checks),
              "datasetSha256": hashlib.sha256(raw_dataset).hexdigest(),
              "scope": "Two independent endpoint checks of calendar dates, approved daily completeness and monthly aggregation; not a ground-truth validation of measurements or ungauged areas.",
              "cases": checks}
    output = ROOT / "docs/data/hydrology_validation.json"
    output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    if not report["passed"]:
        raise SystemExit("Independent hydrology checks failed")


if __name__ == "__main__":
    main()
