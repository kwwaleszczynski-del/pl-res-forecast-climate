"""Forecast verification metrics.

    MAE, RMSE, bias       of the median (P50) in MW
    nMAE                  MAE / mean observed generation of the evaluated hours
    nMAE of capacity      MAE / installed capacity (when a capacity is given)
    CRPS                  continuous ranked probability score of the full predictive distribution (MW)
    CRPSS                 1 - CRPS / CRPS of the 30-day hourly climatology (positive = better than climatology)
    MAE skill             1 - MAE / MAE of persistence (same hour of the last observed day)
    coverage80, width80   share of observations inside [P10, P90] (ideal 80 %) and its mean width (not defined for
                          a point forecast, whose CRPS equals its absolute error)

PV is evaluated on daylight hours only (sun above the horizon at the centre of Poland), in the hindcast and in the
live verification alike.

Usage:
    table = summarize(hindcast_rows, by=["product", "tech", "lead"], capacity={"pv": 26762, "wind": 11395})
    plan = point_rows(base_rows, plan_mw, "pse_plan")       # a point forecast on the hours of hindcast rows
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _metrics(g: pd.DataFrame) -> pd.Series:
    err = g["q50"] - g["y"]
    mae = err.abs().mean()
    clim = g["crps_clim"].notna()
    pers = g["persistence"].notna()
    mae_pers = (g.loc[pers, "persistence"] - g.loc[pers, "y"]).abs().mean()
    mae_on_pers = err[pers].abs().mean()
    return pd.Series({
        "n_hours": len(g),
        "mean_obs_mw": g["y"].mean(),
        "mae_mw": mae,
        "rmse_mw": float(np.sqrt((err ** 2).mean())),
        "bias_mw": err.mean(),
        "nmae_pct": 100 * mae / g["y"].mean(),
        "crps_mw": g["crps"].mean(),
        "crpss_vs_clim_pct": 100 * (1 - g.loc[clim, "crps"].mean() / g.loc[clim, "crps_clim"].mean()),
        "mae_skill_vs_persistence_pct": 100 * (1 - mae_on_pers / mae_pers),
        "coverage80_pct": 100 * ((g["y"] >= g["q10"]) & (g["y"] <= g["q90"])).mean() if g["q10"].notna().any()
        else np.nan,
        "width80_mw": (g["q90"] - g["q10"]).mean(),
    })


def evaluable(rows: pd.DataFrame) -> pd.DataFrame:
    ok = rows["y"].notna() & rows["q50"].notna() & rows["crps"].notna()
    daylight = (rows["tech"] != "pv") | rows["daylight"].astype(bool)
    return rows[ok & daylight]


def summarize(rows: pd.DataFrame, by=("product", "tech", "lead"), capacity: dict | None = None) -> pd.DataFrame:
    df = evaluable(rows)
    out = df.groupby(list(by)).apply(_metrics, include_groups=False).reset_index()
    if capacity is not None:
        out.insert(out.columns.get_loc("nmae_pct") + 1, "nmae_cap_pct", 100 * out["mae_mw"] / out["tech"].map(capacity))
    return out


def point_rows(base: pd.DataFrame, forecast, product: str) -> pd.DataFrame:
    """Rows of a point forecast on the hours of ``base`` (hindcast rows): q50 = forecast, CRPS = |forecast - y|."""
    f = np.asarray(forecast, dtype=float)
    return base.assign(product=product, q50=f, q10=np.nan, q90=np.nan, crps=np.abs(f - base["y"].to_numpy()))


def rescaled(plan: pd.Series, actual: pd.Series, days: int = 14, gap: int = 2) -> pd.Series:
    """``plan`` times actual / plan summed over the ``days`` days that end ``gap`` days before each hour's day.

    With ``gap=2`` the factor for day D uses days up to D-2, all complete at the 08:40 UTC issue time on D-1.
    """
    a = actual.reindex(plan.index)
    both = a.notna() & plan.notna()
    day = (plan.index - pd.Timedelta(hours=1)).normalize()
    da = a.where(both).groupby(day).sum()
    dp = plan.where(both).groupby(day).sum()
    full = pd.date_range(da.index.min(), da.index.max(), freq="D")

    def roll(s: pd.Series) -> pd.Series:
        return s.reindex(full).fillna(0).rolling(days, min_periods=days).sum().shift(gap)

    factor = (roll(da) / roll(dp)).reindex(day).to_numpy()
    return plan * factor
