"""Command line interface.

Usage:
    python -m res_forecast backfill               # one-off download of the history (resumable, respects API limits)
    python -m res_forecast hindcast --tune        # tune on the first year, verify D+1..D+6 on the rest
    python -m res_forecast climate                # ERA5 resource climatology (base tables in results/climate)
    python -m res_forecast update                 # daily run: live forecast, archive, website
    python -m res_forecast verify-live --archive-dir <checkout of the forecast-archive branch>
    python -m res_forecast update --help

Cached inputs live in ./data (override with --data-dir or RES_DATA_DIR), committed results in ./results,
README charts in ./docs/img, the archive of issued forecasts in ./archive and the generated website in ./site.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import pickle
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from res_forecast import plots
from res_forecast.archive import COLS, live_verification, load_archive, save_forecast
from res_forecast.calibration import K_MIN
from res_forecast.climate import (
    base_tables,
    daily_wind_curve,
    extend,
    load_base,
    pv_gain,
    save_base,
    summarize,
)
from res_forecast.config import (
    CLIMATE_START_YEAR,
    ERA5_HOURLY_YEARS,
    HINDCAST_MODELS,
    HINDCAST_START,
    ISSUE_HOUR_UTC,
    MULTI_MODEL_START,
    TEST_END,
    TEST_START,
    TZ,
)
from res_forecast.forecast import Live, fetch_members, run_live
from res_forecast.geo import build_grid, capacity_weights, load_capacity
from res_forecast.hindcast import (
    TECHS,
    as_of,
    calibrations_at,
    load_physical,
    run_hindcast,
)
from res_forecast.history import load_era5_daily, load_era5_hourly, load_previous_runs
from res_forecast.openmeteo import OpenMeteo, RateLimiter
from res_forecast.pse import feed_timing, fetch_generation, fetch_plan
from res_forecast.site import build_payload, render
from res_forecast.verify import evaluable, point_rows, rescaled
from res_forecast.verify import summarize as verify_summary

log = logging.getLogger("res_forecast")
DEFAULT_PARAMS = {"pv": {"window": 60, "inflate": 1.0}, "wind": {"window": 60, "inflate": 1.0}, "k_min": K_MIN}


def _om(args, max_wait: float) -> OpenMeteo:
    limiter = RateLimiter(per_day=args.daily_budget, ledger_path=args.data_dir / "openmeteo_ledger.json",
                          max_wait=max_wait)
    return OpenMeteo(limiter=limiter)


def load_params(results_dir: Path) -> dict:
    p = results_dir / "hindcast_params.json"
    return json.loads(p.read_text()) if p.exists() else DEFAULT_PARAMS


# -- backfill --------------------------------------------------------------------------------------------------------

def cmd_backfill(args):
    grid = build_grid()
    om = _om(args, max_wait=26 * 3600)
    today = date.today()
    pse = fetch_generation(HINDCAST_START, today, args.data_dir / "pse")
    log.info("PSE: %d hours %s .. %s", len(pse), pse.index.min(), pse.index.max())
    models = list(HINDCAST_MODELS)
    load_previous_runs(om, grid, models[0], HINDCAST_START, today, args.data_dir / "runs")
    load_era5_daily(om, grid, CLIMATE_START_YEAR, today, args.data_dir / "era5")
    load_era5_hourly(om, grid, ERA5_HOURLY_YEARS, args.data_dir / "era5")
    for model in models[1:]:
        load_previous_runs(om, grid, model, MULTI_MODEL_START, today, args.data_dir / "runs")
    log.info("backfill complete, %.0f weighted calls spent today", om.limiter.spent_today())


# -- hindcast --------------------------------------------------------------------------------------------------------

def _hindcast(phys, actual, params, **kw) -> pd.DataFrame:
    parts = [run_hindcast(phys, actual, window=params[t]["window"], inflate=params[t]["inflate"],
                          k_min=params["k_min"], techs=(t,), **kw) for t in TECHS]
    return pd.concat(parts, ignore_index=True)


def capacity_totals() -> dict:
    """National installed capacity (MW) of the capacity table (URE, June 2026, plus estimated rooftop PV)."""
    cap = load_capacity()
    return {"pv": float(cap["pv_mw"].sum()), "wind": float(cap["wind_mw"].sum())}


def _issue_date(rows: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(rows["ts"]).dt.tz_convert("UTC").dt.normalize() - pd.to_timedelta(rows["lead"], unit="D")


def plan_benchmark(test: pd.DataFrame, actual: pd.DataFrame, plan: pd.DataFrame, capacity: dict) -> pd.DataFrame:
    """Day-ahead scores of the hindcast products and of PSE's plan (PKD) on the hours all of them cover.

    Only hours of the local day after the issue day are kept: the plan of that day is published on the issue day
    (after the 08:40 UTC issue time; ``published_after_issue_h``), later hours belong to the next day's plan.
    """
    d1 = test[test["lead"] == 1].copy()
    ts = pd.to_datetime(d1["ts"])
    target_local = (ts - pd.Timedelta(hours=1)).dt.tz_convert(TZ).dt.tz_localize(None).dt.normalize()
    issue = _issue_date(d1).dt.tz_localize(None)
    d1 = d1[(target_local - issue).dt.days.to_numpy() == 1]
    parts = [d1]
    for tech in TECHS:
        b = d1[(d1["product"] == "multi") & (d1["tech"] == tech)]
        hours = pd.DatetimeIndex(b["ts"])
        parts += [point_rows(b, plan[tech].reindex(hours).to_numpy(), "pse_plan"),
                  point_rows(b, rescaled(plan[tech], actual[tech]).reindex(hours).to_numpy(), "pse_plan_rescaled"),
                  point_rows(b, b["persistence"].to_numpy(), "persistence")]
    ev = evaluable(pd.concat(parts, ignore_index=True))
    # common hours: every product has a forecast for the hour
    n_products = ev.groupby("tech")["product"].nunique()
    count = ev.groupby(["tech", "ts"])["product"].transform("nunique")
    ev = ev[count.to_numpy() == ev["tech"].map(n_products).to_numpy()]
    out = verify_summary(ev, by=("product", "tech"), capacity=capacity)
    hours = pd.DatetimeIndex(ev["ts"].unique())
    pub = plan["published_utc"].reindex(hours)
    issue_time = (hours - pd.Timedelta(hours=1)).normalize() - pd.Timedelta(days=1) + pd.Timedelta(hours=ISSUE_HOUR_UTC)
    after = float(((pub - issue_time).dt.total_seconds() / 3600).median())
    out["published_after_issue_h"] = np.where(out["product"].str.startswith("pse_plan"), after, np.nan)
    out.insert(0, "period", f"{ev['ts'].min():%Y-%m-%d}..{ev['ts'].max():%Y-%m-%d}")
    return out


def cmd_hindcast(args):
    grid = build_grid()
    weights = capacity_weights(grid)
    today = date.today()
    actual = fetch_generation(HINDCAST_START, today, args.data_dir / "pse")
    phys = load_physical(None, args.data_dir, grid, weights, HINDCAST_START, args.test_end, cached_only=True,
                         temperature=False)
    phys = {m: as_of(f) for m, f in phys.items()}
    log.info("models with archived runs: %s", ", ".join(phys))
    split = args.split
    params = json.loads(json.dumps(DEFAULT_PARAMS))
    tuning_rows = []
    if args.tune:
        base = "ecmwf_ifs025"
        for tech in TECHS:
            for window in args.windows:
                for inflate in args.inflates:
                    rows = run_hindcast({base: phys[base]}, actual, window=window, inflate=inflate, techs=(tech,),
                                        last_issue=split - timedelta(days=1), products=("single",))
                    s = verify_summary(rows)
                    tuning_rows.append({"tech": tech, "window": window, "inflate": inflate, "k_min": None,
                                        "crps_mw": s["crps_mw"].mean(), "coverage80_pct": s["coverage80_pct"].mean()})
                    log.info("tune %s window=%d inflate=%.2f: CRPS %.1f MW", tech, window, inflate,
                             tuning_rows[-1]["crps_mw"])
            best = min((r for r in tuning_rows if r["tech"] == tech), key=lambda r: r["crps_mw"])
            params[tech] = {"window": int(best["window"]), "inflate": float(best["inflate"])}
        if len(phys) > 1:
            scores = {}
            for k_min in args.k_mins:
                params["k_min"] = k_min
                rows = _hindcast(phys, actual, params, last_issue=split - timedelta(days=1), products=("multi",))
                s = verify_summary(rows)
                scores[k_min] = (s.groupby("tech")["crps_mw"].mean() / s.groupby("tech")["mean_obs_mw"].mean()).mean()
                tuning_rows.append({"tech": "both", "window": None, "inflate": None, "k_min": k_min,
                                    "crps_mw": s["crps_mw"].mean(), "coverage80_pct": s["coverage80_pct"].mean()})
                log.info("tune k_min=%.2f: relative CRPS %.4f", k_min, scores[k_min])
            params["k_min"] = float(min(scores, key=scores.get))
        args.results_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(tuning_rows).to_csv(args.results_dir / "hindcast_tuning.csv", index=False)
        (args.results_dir / "hindcast_params.json").write_text(json.dumps(
            {**params, "tuned_on": f"issues before {split}"}, indent=2))
    else:
        params = load_params(args.results_dir)
    log.info("parameters: %s", params)
    capacity = capacity_totals()
    rows = _hindcast(phys, actual, params)
    rows.to_parquet(args.data_dir / "hindcast_rows.parquet")
    test = rows[_issue_date(rows) >= pd.Timestamp(split, tz="UTC")]
    summary = verify_summary(test, capacity=capacity)
    ev = evaluable(test)
    summary.insert(0, "period", f"{ev['ts'].min():%Y-%m-%d}..{ev['ts'].max():%Y-%m-%d}")
    summary.to_csv(args.results_dir / "hindcast_summary.csv", index=False, float_format="%.3f")
    # outside benchmark: PSE's day-ahead plan, published after the issue time
    plan = fetch_plan(split - timedelta(days=20), args.test_end + timedelta(days=1), args.data_dir / "pse")
    bench = plan_benchmark(test, actual, plan, capacity)
    bench.to_csv(args.results_dir / "hindcast_benchmark_d1.csv", index=False, float_format="%.3f")
    log.info("\n%s", bench[["product", "tech", "n_hours", "mae_mw", "nmae_pct", "nmae_cap_pct", "crps_mw",
                             "bias_mw"]].round(1).to_string())
    # sensitivity: calibration window, persistence and climatology ending on day I-2 instead of I-1
    rows2 = _hindcast(phys, actual, params, products=("multi",), obs_lag=2)
    test2 = rows2[_issue_date(rows2) >= pd.Timestamp(split, tz="UTC")]
    lag = pd.concat([summary[summary["product"] == "multi"].drop(columns="period").assign(obs_lag=1),
                     verify_summary(test2, capacity=capacity).assign(obs_lag=2)], ignore_index=True)
    lag.to_csv(args.results_dir / "hindcast_obs_lag.csv", index=False, float_format="%.3f")
    by_month = verify_summary(test.assign(month=pd.to_datetime(test["ts"]).dt.strftime("%Y-%m")),
                              by=("product", "tech", "lead", "month"), capacity=capacity)
    by_month[by_month["lead"] == 1].to_csv(args.results_dir / "hindcast_d1_by_month.csv", index=False,
                                            float_format="%.3f")
    log.info("\n%s", summary[summary["lead"].isin([1, 3, 5, 7])][
        ["product", "tech", "lead", "nmae_pct", "crps_mw", "crpss_vs_clim_pct", "coverage80_pct"]].round(1).to_string())
    prod = "multi" if (summary["product"] == "multi").any() else "ecmwf_ifs025"
    plots.hindcast_skill(summary, args.img_dir / "hindcast_skill.png", products=(prod, "ecmwf_ifs025"))
    w = actual["wind"][(actual.index >= pd.Timestamp(split, tz="UTC")) &
                       (actual.index < pd.Timestamp(args.test_end + timedelta(days=1), tz="UTC"))]
    start = w.rolling("10D").std().idxmax() - pd.Timedelta(days=10)
    plots.hindcast_example(rows, prod, start.normalize(), 10, args.img_dir / "hindcast_example.png")


# -- live verification -----------------------------------------------------------------------------------------------

def cmd_verify_live(args):
    """Score the archived live forecasts (D+1) and the as-of hindcast of the same issue days on the same hours."""
    capacity = capacity_totals()
    params = load_params(args.results_dir)
    issues = pd.to_datetime(load_archive(args.archive_dir)["issue_date"]).dt.date
    first, last = issues.min(), issues.max()
    span = timedelta(days=2 * max(params[t]["window"] for t in TECHS) + 20)
    actual = fetch_generation(first - span, date.today(), args.data_dir / "pse")
    _, live = live_verification(args.archive_dir, actual)
    grid = build_grid()
    phys = load_physical(None, args.data_dir, grid, capacity_weights(grid), first - span, last + timedelta(days=2),
                         cached_only=True, temperature=False)
    phys = {m: as_of(f) for m, f in phys.items()}
    hc = _hindcast(phys, actual, params, first_issue=first, last_issue=last, products=("multi",), leads=[1])
    hc = evaluable(hc)
    hc = hc.assign(issue_date=_issue_date(hc).dt.strftime("%Y-%m-%d"))
    both = live.merge(hc[["ts", "tech", "issue_date", "q10", "q50", "q90"]], on=["ts", "tech", "issue_date"])
    rows = []
    for name, lo, mid, hi in (("live ensemble", "p10", "p50", "p90"), ("hindcast, 3 models", "q10", "q50", "q90")):
        for tech, g in both.groupby("tech"):
            err = g[mid] - g["y"]
            rows.append({"product": name, "tech": tech, "days": g["issue_date"].nunique(), "n_hours": len(g),
                         "mean_obs_mw": g["y"].mean(), "mae_mw": err.abs().mean(),
                         "nmae_pct": 100 * err.abs().mean() / g["y"].mean(),
                         "nmae_cap_pct": 100 * err.abs().mean() / capacity[tech], "bias_mw": err.mean(),
                         "coverage80_pct": 100 * ((g["y"] >= g[lo]) & (g["y"] <= g[hi])).mean(),
                         "width80_mw": (g[hi] - g[lo]).mean()})
    out = pd.DataFrame(rows)
    out.insert(0, "period", f"{both['ts'].min():%Y-%m-%d}..{both['ts'].max():%Y-%m-%d}")
    args.results_dir.mkdir(parents=True, exist_ok=True)
    out.to_csv(args.results_dir / "live_verification.csv", index=False, float_format="%.3f")
    timing = feed_timing(args.data_dir / "pse_timing")
    (args.results_dir / "pse_timing.json").write_text(json.dumps(timing, indent=2))
    log.info("\n%s\n%s", out.round(1).to_string(), timing)


# -- climate ---------------------------------------------------------------------------------------------------------

def cmd_climate(args):
    grid = build_grid()
    weights = capacity_weights(grid)
    today = date.today()
    om = _om(args, max_wait=3600) if args.fetch else None
    daily = load_era5_daily(om, grid, CLIMATE_START_YEAR, today, args.data_dir / "era5", cached_only=not args.fetch)
    hourly = load_era5_hourly(om, grid, ERA5_HOURLY_YEARS, args.data_dir / "era5", cached_only=not args.fetch)
    gain, curve = pv_gain(hourly, grid), daily_wind_curve(hourly)
    years = daily.index.year
    full_years = sorted(y for y in set(years) if (years == y).sum() >= 365 and daily[years == y].notna().all(axis=1).sum() >= 365)
    last_full = max(full_years)
    base = base_tables(daily[years <= last_full], grid, weights, gain, curve)
    save_base(base, gain, curve, args.results_dir / "climate")
    recent = base_tables(daily[years > last_full], grid, weights, gain, curve) if (years > last_full).any() else None
    clim = summarize(extend(base, recent) if recent else base, grid, weights)
    _write_climate(clim, args)


def _write_climate(clim: dict, args):
    args.results_dir.mkdir(parents=True, exist_ok=True)
    clim["annual"].round(2).to_csv(args.results_dir / "climate_annual.csv")
    nat = clim["national"].copy()
    nat.index = nat.index.astype(str)
    nat.round(2).to_csv(args.results_dir / "climate_national_monthly.csv", index_label="month")
    ytd = {k: v for k, v in clim["ytd"].items() if k != "series"}
    (args.results_dir / "climate_summary.json").write_text(json.dumps(
        {"data_until": clim["data_until"], "ytd": ytd, "exceedance": clim["exceedance"], "trend": clim["trend"],
         "exceedance_detrended": clim["exceedance_detrended"], "maps": clim["maps"]},
        indent=2, default=float))
    plots.anomaly_maps(clim, args.img_dir / "climate_maps.png")
    plots.annual(clim, args.img_dir / "climate_annual.png")
    plots.monthly_anomalies(clim, args.img_dir / "climate_monthly.png")
    log.info("climate: data until %s, YTD solar %.1f %% wind %.1f %%", clim["data_until"],
             clim["ytd"]["pv_index_pct"], clim["ytd"]["wind_index_pct"])


# -- daily update ----------------------------------------------------------------------------------------------------

def _live_from_archive(archive_dir: Path) -> Live | None:
    """Last archived forecast as a fan-only Live object (used when today's forecast failed)."""
    a = load_archive(archive_dir)
    if a.empty:
        return None
    last = a[a["issue_date"] == a["issue_date"].max()]
    fan = {}
    for tech, g in last.groupby("tech"):
        g = g.set_index(pd.to_datetime(g["ts"], utc=True)).sort_index()
        fan[tech] = g[COLS].set_axis([0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95], axis=1).astype(float)
    times = next(iter(fan.values())).index
    return Live(pd.to_datetime(last["issue_utc"].iloc[0], utc=True), times, fan, pd.DataFrame(), pd.DataFrame())


def cmd_update(args):
    status: dict[str, str] = {}
    params = load_params(args.results_dir)
    grid = build_grid()
    weights = capacity_weights(grid)
    om = None if args.offline else _om(args, max_wait=args.max_wait)
    now = pd.Timestamp.now(tz="UTC")
    today = now.tz_convert(TZ).date()
    max_window = max(params[t]["window"] for t in TECHS)

    actual = None
    try:
        actual = fetch_generation(today - timedelta(days=400), today, args.data_dir / "pse")
        status["PSE generation"] = f"ok, to {actual.index.max().tz_convert(TZ):%d %b %H:%M}"
    except Exception as e:
        status["PSE generation"] = f"failed ({type(e).__name__})"
        log.exception("PSE download failed")

    phys, calibs = {}, {}
    try:
        phys = load_physical(om, args.data_dir, grid, weights, today - timedelta(days=2 * max_window + 20),
                             today + timedelta(days=1), models=args.models, cached_only=args.offline)
        for tech in TECHS:
            c = calibrations_at(phys, actual, today, window=params[tech]["window"], inflate=params[tech]["inflate"])
            calibs.update({k: v for k, v in c.items() if k[1] == tech})
        status["calibration"] = f"ok, {len(calibs)} model/lead fits"
    except Exception as e:
        status["calibration"] = f"failed ({type(e).__name__})"
        log.exception("calibration failed")

    live, stale = None, None
    if calibs:
        try:
            cache = args.data_dir / "live_members.pkl"
            if args.offline and not cache.exists():
                raise RuntimeError("offline run without cached ensemble members")
            if (args.reuse_members or args.offline) and cache.exists():
                with open(cache, "rb") as f:
                    saved = pickle.load(f)  # our own file from an earlier run today
                if saved["day"] != today.isoformat():
                    raise RuntimeError("cached ensemble members are not from today")
                times, raw, now = saved["times"], saved["raw"], saved["issue"]
                status.update(saved["status"])
            else:
                times, raw = fetch_members(om, grid, weights, status, det_models={k[0] for k in calibs})
                with open(cache, "wb") as f:
                    pickle.dump({"day": today.isoformat(), "times": times, "raw": raw, "issue": now,
                                 "status": {k: v for k, v in status.items() if k not in ("PSE generation", "calibration")}}, f)
            live = run_live(raw, times, calibs, now, actual, params["k_min"])
            live.status = status
            save_forecast(args.archive_dir, live)
        except Exception as e:
            status["live forecast"] = f"failed ({type(e).__name__})"
            log.exception("live forecast failed")
    if live is None:
        live = _live_from_archive(args.archive_dir)
        if live is not None:
            stale = f"Showing the last successful forecast, issued {live.issue.tz_convert(TZ):%d %b %H:%M}"

    recent, recent_metrics = None, None
    try:
        # same as-of runs as the hindcast (the calibration above may use every archived run: all are in the past)
        recent_phys = load_physical(None, args.data_dir, grid, weights, today - timedelta(days=2 * max_window + 20),
                                    today + timedelta(days=1), models=args.models, cached_only=True, temperature=False)
        recent_phys = {m: as_of(f) for m, f in recent_phys.items()}
        parts = [run_hindcast(recent_phys, actual, window=params[t]["window"], inflate=params[t]["inflate"],
                              k_min=params["k_min"], techs=(t,), first_issue=today - timedelta(days=30),
                              last_issue=today - timedelta(days=1)) for t in TECHS]
        recent = pd.concat(parts, ignore_index=True)
        recent_metrics = verify_summary(recent)
    except Exception as e:
        status["recent verification"] = f"failed ({type(e).__name__})"
        log.exception("recent verification failed")

    live_metrics = None
    if actual is not None:
        try:
            live_metrics, _ = live_verification(args.archive_dir, actual)
            if len(live_metrics) and live_metrics["days"].min() < args.min_live_days:
                live_metrics = None
        except Exception:
            log.exception("live verification failed")

    clim = None
    try:
        base = load_base(args.results_dir / "climate")
        cur = load_era5_daily(om, grid, base["last_year"] + 1, today, args.data_dir / "era5", cached_only=args.offline)
        tables = base["tables"]
        if len(cur):
            tables = extend(tables, base_tables(cur, grid, weights, base["gain"], base["curve"]))
        clim = summarize(tables, grid, weights)
        status["ERA5"] = f"ok, to {clim['data_until']}"
    except Exception as e:
        status["ERA5"] = f"failed ({type(e).__name__})"
        log.exception("climatology failed")

    hindcast, meta = None, {}
    p = args.results_dir / "hindcast_summary.csv"
    if p.exists():
        hindcast = pd.read_csv(p)
        meta = {"period": hindcast["period"].iloc[0].replace("..", " to "),
                "product": "multi" if (hindcast["product"] == "multi").any() else "ecmwf_ifs025"}
    payload = build_payload(live=live, actual=actual, recent=recent, recent_metrics=recent_metrics,
                            hindcast=hindcast, hindcast_meta=meta, live_metrics=live_metrics, climate=clim,
                            status=status, stale_note=stale)
    out = render(payload, args.site_dir)
    log.info("site written to %s; status: %s", out, status)
    if args.readme_images and live is not None and stale is None:
        plots.fan(live, actual, args.img_dir / "forecast_fan.png")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="res-forecast", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("backfill", "hindcast", "climate", "update", "verify-live"):
        p = sub.add_parser(name)
        p.add_argument("--data-dir", type=Path, default=Path(os.environ.get("RES_DATA_DIR", "data")))
        p.add_argument("--results-dir", type=Path, default=Path("results"))
        p.add_argument("--img-dir", type=Path, default=Path("docs/img"))
        p.add_argument("--daily-budget", type=float, default=9000.0, help="max weighted Open-Meteo calls per UTC day")
        if name == "hindcast":
            p.add_argument("--tune", action="store_true", help="choose window/inflation/k_min on the tuning period")
            p.add_argument("--split", type=date.fromisoformat, default=TEST_START,
                           help="issues before this date tune the method, later ones are the test period")
            p.add_argument("--test-end", type=date.fromisoformat, default=TEST_END,
                           help="last day of the archived runs used, i.e. of the test period")
            p.add_argument("--windows", type=int, nargs="+", default=[45, 60, 90])
            p.add_argument("--inflates", type=float, nargs="+", default=[1.0, 1.1, 1.2])
            p.add_argument("--k-mins", type=float, nargs="+", default=[0.3, 0.5, 0.7, 1.0])
        if name == "climate":
            p.add_argument("--fetch", action="store_true", help="download missing ERA5 years (default: cache only)")
        if name == "verify-live":
            p.add_argument("--archive-dir", type=Path, default=Path("archive"),
                           help="directory with forecasts/*.parquet (a checkout of the forecast-archive branch)")
        if name == "update":
            p.add_argument("--site-dir", type=Path, default=Path("site"))
            p.add_argument("--archive-dir", type=Path, default=Path("archive"))
            p.add_argument("--max-wait", type=float, default=900.0, help="longest wait for the API rate limit, s")
            p.add_argument("--min-live-days", type=int, default=7, help="days of archive before live scores show")
            p.add_argument("--readme-images", action="store_true", help="also redraw docs/img/forecast_fan.png")
            p.add_argument("--offline", action="store_true",
                           help="no Open-Meteo requests: cached runs, ERA5 and ensemble members only (for re-rendering)")
            p.add_argument("--reuse-members", action="store_true",
                           help="reuse today's downloaded ensemble members (data/live_members.pkl) instead of fetching")
            p.add_argument("--models", nargs="+", default=list(HINDCAST_MODELS),
                           help="deterministic models to calibrate (their ensembles are used live)")
    args = ap.parse_args(argv)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S",
                        handlers=[logging.StreamHandler(), logging.FileHandler(args.data_dir / "run.log", encoding="utf-8")])
    np.seterr(all="ignore")
    {"backfill": cmd_backfill, "hindcast": cmd_hindcast, "climate": cmd_climate, "update": cmd_update,
     "verify-live": cmd_verify_live}[args.cmd](args)


if __name__ == "__main__":
    main()
