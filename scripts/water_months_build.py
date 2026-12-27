#!/usr/bin/env python3
"""Build twelve station collections from the verified water_build.py cache."""

import argparse, calendar, concurrent.futures, gzip, json
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import water_build as wb
import water_usgs as usgs

OUT = wb.ROOT / "docs/data"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--monthly-cache", "--legacy-cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3, choices=range(1, 9))
    parser.add_argument("--acquire-only", action="store_true")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    states = {
        f["properties"]["GEOID"]: f["properties"]["STUSPS"]
        for f in json.loads((OUT / "states.geojson").read_text())["features"]
    }
    assert len(states) == 49
    manifest = json.loads((OUT / "water_manifest.json").read_text())
    if (
        not manifest["validation"]["passed"]
        or manifest["metadata"]["source"]["statisticsUrl"] != usgs.STATS_URL
        or wb.digest((OUT / "water_streamflow.json").read_bytes()) != manifest["dataset"]["sha256"]
    ):
        raise ValueError("Run the modern national water_build.py first")

    def check(job):
        year, state = job
        requests = []
        means = usgs.daily(
            wb.fetch, args.cache, requests, year, 11, state_code=state, site_type_code="ST"
        )
        return year, means, requests

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        daily = list(pool.map(check, [(year, state) for year in (2006, 2025) for state in states]))
    if not args.acquire_only:
        build(args.monthly_cache, manifest, daily, states)
        print("Leap-February:", verify_leap_february(args.cache), flush=True)


def build(cache, manifest, daily, states):
    out = OUT / "water_months"
    out.mkdir(exist_ok=True)
    inventory = {}
    series = defaultdict(lambda: defaultdict(dict))
    overlap = []
    raw_monthly = 0
    files = 0
    for meta in manifest["requests"]:
        url = meta["url"]
        endpoint = url.split("?")[0]
        label = {usgs.SITE_URL: "inventory", usgs.SERIES_URL: "series", usgs.STATS_URL: "monthly"}[
            endpoint
        ]
        raw, _ = wb.fetch(url, cache, label, cache_only=True)
        if wb.digest(raw) != meta["sha256"] or len(raw) != meta["bytes"]:
            raise ValueError("Cache does not match November manifest")
        if label == "series":
            continue
        features = json.loads(raw)["features"]
        if label == "inventory":
            for r in usgs.location_rows(features):
                if (r["agency_cd"], r["country_cd"], r["site_tp_cd"]) != ("USGS", "US", "ST") or r[
                    "state_cd"
                ] not in states:
                    continue
                lon, lat = r["dec_long_va"], r["dec_lat_va"]
                if not (-125 <= lon <= -66 and 24 <= lat <= 50):
                    continue
                site = r["site_no"]
                inventory[site] = dict(
                    id="USGS-" + site,
                    name=r["station_nm"],
                    lon=lon,
                    lat=lat,
                    state=states[r["state_cd"]],
                    country="US",
                    coordinateDatum=r["dec_coord_datum_cd"],
                )
        else:
            files += 1
            sites = {
                v.removeprefix("USGS-")
                for v in parse_qs(urlsplit(url).query)["monitoring_location_id"]
            }
            for site, ts, y, m, v in usgs.interval_rows(features, sites):
                if y not in wb.YEARS:
                    raise ValueError("Unexpected year")
                if series[(site, m)][ts].setdefault(y, v) != v:
                    raise ValueError("Conflicting monthly means")
                raw_monthly += 1
    for year, means, _ in daily:
        for (site, ts), avg in means.items():
            baseline = series.get((site, 11), {}).get(ts, {}).get(year)
            if baseline is not None:
                overlap.append((site, year, ts, avg, baseline))
    docs = json.loads((OUT / "water_streamflow.json").read_text())
    previous = {r["id"]: r for r in docs["stations"]}
    oldMeta = docs["metadata"]
    report = []
    checks = []
    novs = {}
    selection = "USGS stream sites (ST, discharge parameter 00060) with daily records overlapping January 2006–December 2025 in the 48 contiguous states and DC. Require US country code and valid NAD83 or WGS84 source coordinates. Each month is evaluated independently; conflicting discharge series are omitted for that month."
    method = [
        "Use approved USGS monthly arithmetic means of daily mean discharge (00060/00003) for 2006–2025. Require full calendar bounds and one contributing observation per day for the same series.",
        "Each year has equal weight. Missing years stay null. Conflicting series are omitted.",
        "Annual means are stored in ft³/s. Multiply by 0.028316846592 for m³/s.",
    ]
    for m in range(1, 13):
        stations = []
        ambiguous = []
        full = 0
        counts = Counter()
        perYear = Counter()
        for site, loc in sorted(inventory.items()):
            src = series.get((site, m))
            if not src:
                continue
            values = usgs.sequence(src, wb.YEARS)
            if values is None:
                ambiguous.append("USGS-" + site)
                continue
            assert len(values) == 20 and any(v is not None for v in values)
            n = sum(v is not None for v in values)
            full += n == 20
            counts[n] += 1
            for j, y in enumerate(wb.YEARS):
                perYear[y] += values[j] is not None
            ts = sorted(src)[0]
            r = {**loc, "seriesId": ts, "annualMeansCfs": values}
            if len(src) > 1:
                r["equivalentSeriesIds"] = sorted(src)
            stations.append(r)
            if m == 11:
                novs[r["id"]] = (ts, list(values))
        coverage = {
            "publishedStations": len(stations),
            "completeBaselineStations": full,
            "partialBaselineStations": len(stations) - full,
            "nByValidYears": dict(sorted(counts.items())),
            "annualStationCounts": dict(perYear),
            "unresolvedSeriesCount": len(ambiguous),
            "statesWithPublishedStations": len(set(s["state"] for s in stations)),
        }
        assert (
            len(stations) == len(set(s["id"] for s in stations))
            and full == counts[20]
            and sum(counts.values()) == len(stations)
            and coverage["statesWithPublishedStations"] == 49
        )
        meta = {
            "title": f"Historical {calendar.month_name[m]} streamflow at USGS streamgages",
            "description": f"Approved {calendar.month_name[m]} mean discharge, calculated separately for each year and summarized at individual streamgages.",
            "month": m,
            "baseline": {"month": m, "startYear": 2006, "endYear": 2025, "expectedYears": 20},
            "years": wb.YEARS,
            "source": oldMeta["source"],
            "selectionRule": selection,
            "method": method,
            "coverage": coverage,
            "limitations": [
                "Point observations only; no interpolation to ungauged locations.",
                "These are historical means, not current flow, water depth, speed, ice, flood extent or water quality.",
                "Reservoirs, diversions and other human activities may influence discharge. Zero and negative flows are retained.",
            ],
        }

        def write_gz(path, d):
            b = json.dumps(d, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
                "utf-8"
            )
            path.write_bytes(gzip.compress(b, compresslevel=6, mtime=0))
            return path.stat().st_size, wb.digest(path.read_bytes())

        path = out / f"{m:02}.json.gz"
        size, checksum = write_gz(
            path, {"schemaVersion": 2, "metadata": meta, "stations": stations}
        )
        report.append(
            {
                "month": m,
                "monthName": calendar.month_name[m],
                "file": "water_months/" + path.name,
                "bytes": size,
                "sha256": checksum,
                "coverage": coverage,
                "ambiguousStations": ambiguous,
            }
        )
        print(m, coverage["publishedStations"], full, size, flush=True)
    nov_matches = all(
        novs[site] == (s["seriesId"], s["annualMeansCfs"])
        for site, s in previous.items()
        if site in novs
    )
    nov_diff = sorted(set(previous) ^ set(novs))
    assert nov_matches and not nov_diff, ("November changed", nov_diff[:20])
    assert len(overlap) > 3000
    # Compare independently retrieved November daily-derived means to published November monthly reports.
    within = [
        (s, y, ts, a, b) for s, y, ts, a, b in overlap if abs(a - b) <= max(0.01, 0.005 * abs(b))
    ]
    assert len(within) / len(overlap) > 0.97, (len(within), len(overlap))
    novstats = {
        "matchedStationSeriesYears": len(overlap),
        "withinMaxOf0_01CfsOr0_5Percent": len(within),
        "outsideTolerance": len(overlap) - len(within),
        "tolerancePurpose": "Daily source rounding can differ from published monthly values. This cross-check is descriptive and does not replace source values.",
        "examples": [
            {"station": "USGS-" + s, "year": y, "dailyMeanCfs": a, "reportedMonthlyCfs": b}
            for s, y, ts, a, b in (overlap[0], overlap[-1])
        ],
    }
    check = {
        "sourceChecksumVerification": True,
        "calendarMonthFiltering": True,
        "all12MonthsPublished": len(report) == 12,
        "all20YearPositionsExplicit": True,
        "novemberMatchesExistingStationsSeriesAndAnnualValues": nov_matches and not nov_diff,
        "all49JurisdictionsEachMonth": True,
        "novemberCrossCheckOfDailyAndStatisticsSources": novstats,
        "countNote": "One station may be present in several months. Counts across months are not distinct station totals.",
    }
    wb.json_write(
        OUT / "water_months_validation.json",
        {
            "passed": True,
            "checks": check,
            "months": [{"month": r["month"], **r["coverage"]} for r in report],
        },
        True,
    )
    wb.json_write(
        OUT / "water_months_manifest.json",
        {
            "schemaVersion": 1,
            "generatedAt": wb.utc_now(),
            "baseline": {"years": wb.YEARS, "calendarMonths": list(range(1, 13))},
            "source": oldMeta["source"],
            "dailySource": usgs.DAILY_URL,
            "selectionRule": selection,
            "method": method,
            "eligibleUSInventory": len(inventory),
            "monthlyProvenance": {
                "file": "water_manifest.json",
                "sha256": wb.digest((OUT / "water_manifest.json").read_bytes()),
                "monthlyFilesVerified": files,
                "dateRange": ["2006-01", "2025-12"],
                "rowsRetainedEligibleStations": raw_monthly,
            },
            "additionalRequests": [meta for _, _, pages in daily for meta in pages],
            "validationFile": "water_months_validation.json",
            "months": report,
        },
        True,
    )
    print("PASS:", novstats, flush=True)


def verify_leap_february(cache):
    site = "03335500"
    year = 2020
    month = 2
    requests = []
    means = usgs.daily(
        wb.fetch, cache, requests, year, month, monitoring_location_id="USGS-" + site
    )
    d = json.loads(gzip.decompress((OUT / "water_months/02.json.gz").read_bytes()))
    s = next(x for x in d["stations"] if x["id"] == "USGS-" + site)
    avg = means[(site, s["seriesId"])]
    days = 29
    source = requests[0]
    published = s["annualMeansCfs"][wb.YEARS.index(year)]
    tol = max(0.01, 0.005 * abs(published))
    assert abs(avg - published) <= tol
    case = {
        "station": s["id"],
        "sameSeriesId": s["seriesId"],
        "month": month,
        "year": year,
        "approvedDailyMeans": days,
        "independentDailyMeanCfs": avg,
        "sourceMonthlyMeanCfs": published,
        "absoluteDifferenceCfs": abs(avg - published),
        "toleranceCfs": tol,
        "dailySource": source,
        "passed": True,
    }
    report_path = OUT / "water_months_validation.json"
    report = json.loads(report_path.read_text())
    report["checks"]["independentLeapFebruary"] = case
    wb.json_write(report_path, report, True)
    return case


if __name__ == "__main__":
    main()
