"""Shared USGS Water Data clients and calendar-month eligibility rules."""

import calendar
import datetime as dt
import json
import math
import statistics
from collections import defaultdict
from urllib.parse import urlencode

BASE = "https://api.waterdata.usgs.gov/ogcapi/v1/collections/"
SITE_URL = BASE + "monitoring-locations/items"
SERIES_URL = BASE + "time-series-metadata/items"
DAILY_URL = BASE + "daily/items"
STATS_URL = "https://api.waterdata.usgs.gov/statistics/v0/observationIntervals"


def pages(fetch, base, params, cache, label, requests, cache_only=False):
    stats = base == STATS_URL
    query = dict(params) if stats else dict(f="json", limit=10000, **params)
    url = base + "?" + urlencode(query, doseq=True, safe=",")
    seen = set()
    while url:
        if url in seen or url.split("?")[0] != base:
            raise ValueError("Invalid USGS pagination link")
        seen.add(url)
        raw, meta = fetch(url, cache, label, cache_only)
        data = json.loads(raw)
        if data.get("type") != "FeatureCollection":
            raise ValueError("Unexpected USGS response")
        requests.append(meta)
        yield from data["features"]
        if stats:
            token = data["next"]
            url = (
                base + "?" + urlencode(dict(query, next_token=token), doseq=True) if token else None
            )
        else:
            url = next((link["href"] for link in data["links"] if link["rel"] == "next"), None)


def candidate_ids(fetch, cache, requests, cache_only):
    params = dict(
        parameter_code="00060",
        statistic_id="00003",
        computation_period_identifier="Daily",
        properties="monitoring_location_id,begin,end",
    )
    ids = set()
    for feature in pages(fetch, SERIES_URL, params, cache, "series", requests, cache_only):
        p = feature["properties"]
        if (
            p["monitoring_location_id"].startswith("USGS-")
            and (p["begin"] or "")[:10] <= "2025-12-31"
            and (p["end"] or "9999")[:10] >= "2006-01-01"
        ):
            ids.add(p["monitoring_location_id"])
    return sorted(ids)


def location_rows(features):
    for feature in features:
        p = feature["properties"]
        if not feature.get("geometry") or p["original_horizontal_datum"] not in ("NAD83", "WGS84"):
            continue
        lon, lat = feature["geometry"]["coordinates"][:2]
        yield dict(
            agency_cd=p["agency_code"],
            site_tp_cd=p["site_type_code"],
            state_cd=p["state_code"],
            country_cd=p["country_code"],
            site_no=p["monitoring_location_number"],
            station_nm=p["monitoring_location_name"],
            dec_long_va=lon,
            dec_lat_va=lat,
            dec_coord_datum_cd="WGS84",
        )


def interval_rows(features, sites):
    for feature in features:
        p = feature["properties"]
        site = p["monitoring_location_id"].removeprefix("USGS-")
        if (
            site not in sites
            or p["monitoring_location_id"] != "USGS-" + site
            or p["country_code"] != "US"
            or p["site_type_code"] != "ST"
        ):
            raise ValueError("Unexpected station in statistics response")
        for series in p["data"]:
            if series["parameter_code"] != "00060" or series["parent_statistic_id"] != "00003":
                continue
            sid = series["parent_time_series_id"]
            if not sid or series["unit_of_measure"] != "ft^3/s":
                raise ValueError("Missing series or unexpected discharge unit")
            for v in series["values"]:
                if (v["interval_type"], v["computation"], v["approval_status"]) != (
                    "month",
                    "arithmetic_mean",
                    "approved",
                ):
                    continue
                start = dt.date.fromisoformat(v["start_date"])
                days = calendar.monthrange(start.year, start.month)[1]
                if (
                    start.day != 1
                    or v["end_date"] != start.replace(day=days).isoformat()
                    or v.get("sample_count") != days
                    or v["value"] in (None, "")
                ):
                    continue
                value = float(v["value"])
                if not math.isfinite(value):
                    raise ValueError("Nonfinite discharge")
                yield site, sid, start.year, start.month, value


def daily_means(features, year, month):
    days = calendar.monthrange(year, month)[1]
    expected = {dt.date(year, month, i).isoformat() for i in range(1, days + 1)}
    records = defaultdict(dict)
    for feature in features:
        p = feature["properties"]
        if (p["parameter_code"], p["statistic_id"], p["approval_status"]) != (
            "00060",
            "00003",
            "Approved",
        ):
            continue
        if not p["monitoring_location_id"].startswith("USGS-") or p["value"] in (None, ""):
            continue
        key = p["monitoring_location_id"][5:], p["time_series_id"]
        value = float(p["value"])
        if (
            not key[1]
            or p["unit_of_measure"] != "ft^3/s"
            or not math.isfinite(value)
            or p["time"] not in expected
        ):
            raise ValueError("Invalid daily observation")
        if records[key].setdefault(p["time"], value) != value:
            raise ValueError("Conflicting daily observations")
    return {
        k: statistics.fmean(obs.values()) for k, obs in records.items() if obs.keys() == expected
    }


def daily(fetch, cache, requests, year, month, **filters):
    first = dt.date(year, month, 1)
    last = first.replace(day=calendar.monthrange(year, month)[1])
    params = dict(
        parameter_code="00060", statistic_id="00003", datetime=f"{first}/{last}", **filters
    )
    return daily_means(pages(fetch, DAILY_URL, params, cache, "daily", requests), year, month)


def sequence(src, years):
    sequences = {tuple(values.get(year) for year in years) for values in src.values()}
    return sequences.pop() if len(sequences) == 1 else None
