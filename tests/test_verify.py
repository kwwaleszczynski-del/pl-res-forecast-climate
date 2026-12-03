import numpy as np
import pandas as pd
import pytest

from res_forecast.verify import point_rows, rescaled, summarize


def _rows(n=48):
    ts = pd.date_range("2025-06-01 01:00", periods=n, freq="h", tz="UTC")
    y = np.full(n, 100.0)
    return pd.DataFrame({"product": "multi", "tech": "wind", "lead": 1, "ts": ts, "y": y, "q10": y - 20,
                         "q50": y + 5, "q90": y + 20, "crps": 3.0, "persistence": y + 10, "crps_clim": 6.0,
                         "daylight": True})


def test_point_forecast_crps_is_its_absolute_error_and_has_no_coverage():
    base = _rows()
    p = point_rows(base, np.full(len(base), 130.0), "pse_plan")
    s = summarize(pd.concat([base, p]), by=("product", "tech"), capacity={"wind": 1000.0}).set_index("product")
    assert s.loc["pse_plan", "crps_mw"] == pytest.approx(30.0)
    assert s.loc["pse_plan", "mae_mw"] == pytest.approx(30.0)
    assert np.isnan(s.loc["pse_plan", "coverage80_pct"])
    assert s.loc["multi", "coverage80_pct"] == pytest.approx(100.0)
    assert s.loc["multi", "nmae_cap_pct"] == pytest.approx(0.5)            # MAE 5 MW of 1000 MW
    assert s.loc["pse_plan", "crpss_vs_clim_pct"] == pytest.approx(-400.0)  # 1 - 30 / 6


def test_rescaled_plan_uses_only_days_ending_two_days_before():
    idx = pd.date_range("2025-06-01 01:00", periods=24 * 30, freq="h", tz="UTC")
    plan = pd.Series(200.0, index=idx)
    actual = pd.Series(100.0, index=idx)
    day = (idx - pd.Timedelta(hours=1)).normalize()
    actual[day >= pd.Timestamp("2025-06-20", tz="UTC")] = 1000.0   # a level change on 20 June
    r = rescaled(plan, actual, days=14, gap=2)
    assert r[day < pd.Timestamp("2025-06-15", tz="UTC")].isna().all()       # fewer than 14 days of history
    assert r[day == pd.Timestamp("2025-06-21", tz="UTC")].eq(100.0).all()   # factor from 5-18 June only
    assert r[day == pd.Timestamp("2025-06-22", tz="UTC")].gt(100.0).all()   # 20 June enters two days later
