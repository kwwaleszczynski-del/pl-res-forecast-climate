from datetime import date

import numpy as np
import pandas as pd

from res_forecast.config import ISSUE_HOUR_UTC, RUN_DELAY_H
from res_forecast.hindcast import as_of, calibrations_at, run_hindcast
from res_forecast.verify import summarize


def synthetic(days=150, seed=0):
    """Wind-like physical forecast x and generation y = 2x + noise, hourly, for two lead days."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01 01:00", periods=24 * days, freq="h", tz="UTC")
    truth = 2000 + 1500 * np.sin(np.arange(len(idx)) / 37.0) + rng.normal(0, 300, len(idx)).cumsum() * 0.02
    truth = np.clip(truth, 50, None)
    y = pd.DataFrame({"wind": 2 * truth + rng.normal(0, 150, len(idx)), "pv": np.nan}, index=idx)
    phys = pd.DataFrame({f"wind|{lead}": truth + rng.normal(0, 100 * lead, len(idx)) for lead in (1, 2)}, index=idx)
    return {"ecmwf_ifs025": phys}, y


def test_hindcast_is_calibrated_on_synthetic_data():
    phys, y = synthetic()
    rows = run_hindcast(phys, y, window=30, techs=("wind",), leads=[1, 2])
    s = summarize(rows[rows["product"] == "ecmwf_ifs025"]).set_index("lead")
    assert set(rows["product"]) == {"ecmwf_ifs025", "multi"}  # with one model the published product equals it
    m = rows[rows["product"] == "multi"]
    np.testing.assert_allclose(m["q50"].to_numpy(), rows[rows["product"] == "ecmwf_ifs025"]["q50"].to_numpy())
    assert 70 < s.loc[1, "coverage80_pct"] < 90
    assert s.loc[1, "crps_mw"] < s.loc[2, "crps_mw"]  # longer lead, noisier forecast
    assert s.loc[1, "crpss_vs_clim_pct"] > 0


def test_no_look_ahead():
    """Changing observations after an issue day must not change forecasts issued on or before it."""
    phys, y = synthetic()
    cut = pd.Timestamp("2025-04-01", tz="UTC")
    a = run_hindcast(phys, y, window=30, techs=("wind",), leads=[1], last_issue=date(2025, 3, 30))
    y2 = y.copy()
    y2.loc[y2.index >= cut, "wind"] *= 3
    b = run_hindcast(phys, y2, window=30, techs=("wind",), leads=[1], last_issue=date(2025, 3, 30))
    np.testing.assert_allclose(a["q50"].to_numpy(), b["q50"].to_numpy())


def test_multi_model_product_weights_the_better_model():
    phys, y = synthetic()
    rng = np.random.default_rng(5)
    noisy = phys["ecmwf_ifs025"] + rng.normal(0, 800, phys["ecmwf_ifs025"].shape)
    rows = run_hindcast({"ecmwf_ifs025": phys["ecmwf_ifs025"], "icon_seamless": noisy}, y, window=30,
                        techs=("wind",), leads=[1])
    assert {"ecmwf_ifs025", "icon_seamless", "multi"} <= set(rows["product"])
    s = summarize(rows).set_index("product")
    # the skill weighting keeps the combination close to the good model, far from the noisy one
    assert s.loc["multi", "mae_mw"] < 0.5 * (s.loc["ecmwf_ifs025", "mae_mw"] + s.loc["icon_seamless", "mae_mw"])


def test_calibrations_at_returns_one_fit_per_model_and_lead():
    phys, y = synthetic()
    c = calibrations_at(phys, y, date(2025, 5, 1), window=30, leads=[1, 2])
    assert set(c) == {("ecmwf_ifs025", "wind", 1), ("ecmwf_ifs025", "wind", 2)}
    assert c[("ecmwf_ifs025", "wind", 1)].coef[0] > 1.5


def test_as_of_uses_only_runs_published_by_the_issue_time():
    """Previous Runs column N at valid time t comes from a run started t - N days; it must be out by 08:40 UTC."""
    idx = pd.date_range("2025-06-01", periods=24 * 5, freq="h", tz="UTC")
    phys = pd.DataFrame({f"pv|{n}": float(n) for n in (1, 2, 3)}, index=idx)
    out = as_of(phys)
    assert list(out.columns) == ["pv|1", "pv|2"]  # pv|3 would need a four-day column
    for col in out.columns:
        lead = int(col.split("|")[1])
        used = out[col].to_numpy().astype(int)                       # the archived lead each hour came from
        run_start = idx - pd.to_timedelta(used, unit="D")
        issue = idx.normalize() - pd.Timedelta(days=lead) + pd.Timedelta(hours=ISSUE_HOUR_UTC)
        assert (run_start + pd.Timedelta(hours=RUN_DELAY_H) <= issue).all()
        assert set(used[idx.hour < 2]) == {lead} and set(used[idx.hour >= 2]) == {lead + 1}


def test_obs_lag_two_ignores_the_day_before_the_issue_day():
    """With obs_lag=2 the observations of day I-1 must not change the forecast issued on day I."""
    phys, y = synthetic()
    issue = pd.Timestamp("2025-04-15", tz="UTC")
    a = run_hindcast(phys, y, window=30, techs=("wind",), leads=[1], last_issue=issue.date(), obs_lag=2)
    y2 = y.copy()
    y2.loc[(y2.index > issue - pd.Timedelta(days=1)) & (y2.index <= issue), "wind"] *= 3   # day I-1 (hour-end labels)
    b = run_hindcast(phys, y2, window=30, techs=("wind",), leads=[1], last_issue=issue.date(), obs_lag=2)
    last = a["ts"] >= issue + pd.Timedelta(days=1)
    np.testing.assert_allclose(a.loc[last, "q50"].to_numpy(), b.loc[last, "q50"].to_numpy())
    c = run_hindcast(phys, y2, window=30, techs=("wind",), leads=[1], last_issue=issue.date(), obs_lag=1)
    assert not np.allclose(a.loc[last, "q50"].to_numpy(), c.loc[c["ts"] >= issue + pd.Timedelta(days=1), "q50"])
