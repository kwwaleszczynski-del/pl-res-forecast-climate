"""Actual wind and solar generation in the Polish power system from the public PSE reports API.

Endpoint ``his-wlk-cal`` ("wielkości podstawowe") of https://api.raporty.pse.pl/api gives 15-minute system totals,
including ``wi`` (wind) and ``pv`` (solar) in MW, from 14 Jun 2024. It is a near-real-time feed: a quarter-hour is
published about 40 minutes after it ends, and PSE republishes the day with corrected values afterwards (see the README,
"Observations", for the delays and corrections measured on this feed). The data are read with the pse-opendata client
(https://pypi.org/project/pse-opendata/), which caches whole months as Parquet files and downloads a month again until
the revision window of the report (60 days) has passed.

Endpoint ``pdgopkd`` is PSE's day-ahead coordinated plan (PKD) with planned wind (``gen_wi``) and PV (``gen_fv``)
generation, used as an outside benchmark. The plan for day D is published on D-1 after the day-ahead market, i.e.
after the 08:40 UTC issue time of this project's forecast.

Hourly values are means of the four quarter-hours ending at the hour, labelled with the hour END in UTC, which is the
same convention as Open-Meteo's hourly radiation (mean over the preceding hour).

Usage:
    gen = fetch_generation(date(2024, 6, 14), date.today(), cache_dir=Path("data/pse"))   # hourly MW, columns pv, wind
    plan = fetch_plan(date(2025, 10, 1), date(2026, 9, 30), cache_dir=Path("data/pse"))  # + published_utc
"""
from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pandas as pd
import pse_opendata as pse

ENDPOINT = "his-wlk-cal"
PLAN_ENDPOINT = "pdgopkd"
FIRST_DAY = date(2024, 6, 14)
log = logging.getLogger(__name__)


def to_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """pse-opendata frame -> 15-minute frame indexed by interval END (UTC) with columns pv, wind (MW)."""
    if raw.empty:
        return pd.DataFrame(columns=["pv", "wind"], dtype="float64").rename_axis("ts_utc")
    out = pd.DataFrame({"pv": raw["pv"].to_numpy(), "wind": raw["wi"].to_numpy()},
                       index=pd.DatetimeIndex(raw["end_utc"], name="ts_utc"))
    return out.sort_index()


def to_hourly(q: pd.DataFrame) -> pd.DataFrame:
    """Hourly means labelled by hour end; hours with fewer than 4 quarter-hours are dropped."""
    if q.empty:
        return q
    g = q.resample("1h", label="right", closed="right")
    out = g.mean()
    return out[g.count().min(axis=1) == 4]


def fetch_generation(start: date, end: date, cache_dir: Path, refresh: bool = False) -> pd.DataFrame:
    """Hourly pv/wind (MW) for start..end, month by month through the pse-opendata cache in ``cache_dir``."""
    start = max(start, FIRST_DAY)
    client = pse.Client(cache_dir=cache_dir, refresh=refresh)
    frames = []
    for month_start in pd.date_range(date(start.year, start.month, 1), end, freq="MS"):
        m_end = (month_start + pd.offsets.MonthEnd(0)).date()
        raw = client.get(ENDPOINT, month_start.date(), m_end, fields=["pv", "wi"])
        df = to_hourly(to_frame(raw[raw["business_date"] <= end]))
        log.info("PSE %s: %d hours", f"{month_start:%Y-%m}", len(df))
        frames.append(df)
    out = pd.concat(frames).sort_index() if frames else to_hourly(to_frame(pd.DataFrame()))
    lo = pd.Timestamp(start, tz="UTC")
    hi = pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)
    return out[(out.index > lo - pd.Timedelta(hours=2)) & (out.index <= hi + pd.Timedelta(hours=2))]


def fetch_plan(start: date, end: date, cache_dir: Path, refresh: bool = False) -> pd.DataFrame:
    """PSE day-ahead plan (PKD) for wind and PV: hourly MW (hour-end labels) and the publication time of each hour."""
    start = max(start, FIRST_DAY)
    client = pse.Client(cache_dir=cache_dir, refresh=refresh)
    raw = client.get(PLAN_ENDPOINT, start, end, fields=["gen_wi", "gen_fv"], publication=True)
    if raw.empty:
        return pd.DataFrame(columns=["pv", "wind", "published_utc"])
    idx = pd.DatetimeIndex(raw["end_utc"], name="ts_utc")
    q = pd.DataFrame({"pv": raw["gen_fv"].to_numpy(), "wind": raw["gen_wi"].to_numpy()}, index=idx).sort_index()
    out = to_hourly(q)
    pub = pd.Series(raw["publication_utc"].to_numpy(), index=idx).sort_index()
    out["published_utc"] = pub.resample("1h", label="right", closed="right").max().reindex(out.index)
    log.info("PSE plan: %d hours %s .. %s", len(out), out.index.min(), out.index.max())
    return out


def feed_timing(cache_dir: Path, days: int = 12) -> dict:
    """When the his-wlk-cal feed publishes: real-time lag now and the republication time of the last ``days`` days."""
    client = pse.Client(cache_dir=cache_dir, refresh=True)
    now = pd.Timestamp.now(tz="UTC")
    today = now.tz_convert("Europe/Warsaw").date()
    raw = client.get(ENDPOINT, today - pd.Timedelta(days=days), today, fields=["pv", "wi"], publication=True,
                     dropna=True)
    past = raw[raw["business_date"] < today]
    pub = past.groupby("business_date")["publication_utc"].max()
    after = (pub - pd.to_datetime(pd.Series(pub.index, index=pub.index)).dt.tz_localize("Europe/Warsaw")
             .dt.tz_convert("UTC") - pd.Timedelta(days=1)).dt.total_seconds() / 3600
    return {"checked_utc": f"{now:%Y-%m-%d %H:%M}",
            "realtime_lag_min": round((now - raw["end_utc"].max()).total_seconds() / 60),
            "days": len(pub),
            "republished_utc_median": f"{pub.dt.strftime('%H:%M').sort_values().iloc[len(pub) // 2]}",
            "republished_hours_after_day_end_max": round(float(after.max()), 2)}
