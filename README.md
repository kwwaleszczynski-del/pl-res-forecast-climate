# Wind & solar outlook for Poland

![tests](https://github.com/kwwaleszczynski-del/pl-res-forecast-climate/actions/workflows/ci.yml/badge.svg)

A **probabilistic forecast of national wind and solar generation in Poland for the next seven days**, built only
from open data: ensemble weather forecasts (ECMWF, DWD, NOAA via Open-Meteo) are turned into power with physical
models, calibrated every day against the generation reported by the transmission system operator PSE, and published
as a fan of P10/P50/P90 on a static website that refreshes itself with GitHub Actions. A rolling-origin
**hindcast** shows how good the method is, and an **ERA5 resource climatology** puts the current year in a 35-year
context (anomaly maps, "how was this year for renewables", P50/P90 of annual yield).

**Live site:** https://kwwaleszczynski-del.github.io/pl-res-forecast-climate/ (refreshed every morning)

![website](docs/img/site.png)

## Key results

- **Day-ahead accuracy in the hindcast** (Oct 2025 - Sep 2026, out of sample, only model runs out by the 08:40 UTC
  issue time). The hindcast replays the method on a **three-model ensemble** of archived deterministic runs (ECMWF,
  ICON, GFS) dressed with their own errors, not on the 122-member ensemble the site publishes, whose members are not
  archived. Solar MAE **11.3 %** of mean generation (**2.1 %** of installed capacity), wind **19.8 %** (**4.2 %**);
  CRPS **57 %** (solar) and **65 %** (wind) better than a 30-day climatology; **84 %** and **82 %** of observed hours
  inside the 80 % range, so the solar range is a little too wide.
- **Against PSE's own day-ahead plan** (PKD), published about 6 h after the issue time with the market results:
  the plan is better for wind (MAE 400 against 478 MW, 370 MW once rescaled for its level bias), the hindcast is
  better than the plan as published for solar (561 against 649 MW) and level with the rescaled plan (558 MW).
- **First five weeks of live forecasts** (27 Oct - 3 Dec 2026, 36 days, day-ahead): MAE 17.0 % (solar) and
  11.6 % (wind) of mean generation, against 18.1 % and 13.4 % for the three-model hindcast on the same hours. The
  live 80 % range held 84 % (solar) and 94 % (wind) of the hours: the wind range was too wide in this short,
  late-autumn sample.
- **Multi-model beats single-model** in the hindcast: for solar the skill-weighted combination of ECMWF, ICON and
  GFS is 9 % better in CRPS than ECMWF alone; for wind it matches ECMWF and widens its too-narrow range
  (77 % -> 82 % coverage).
- **Useful horizon**: wind skill falls to 17 % at D+5 and 9 % at D+6; solar still has 23 % skill at D+6.
- **2026 so far** (to 27 Nov): the sunniest year but one since 1991 (+6.3 % solar yield) and a weak wind year
  (-8.0 %, 29th of 36), with a calm, bright March (-19 % wind speed, +17 % irradiance).
- **Year-to-year risk**: P90/P50 of annual yield is **96.5 %** for solar and **90.3 %** for wind (1991-2025);
  wind varies about twice as much from year to year. Solar yield has a trend of +1.7 % per decade, so for today's
  climate P50 is about 3.5 % and P90 about 4 % higher than the 1991-2025 values (detrended P90/P50 97.0 %).

![forecast fan](docs/img/forecast_fan.png)

## How it works

```
Open-Meteo ensembles ──► 48 grid points ──► pvlib / fleet power curve ──► national physical MW per member
(ECMWF 51, ICON 40,      (1° lattice,        (capacity-weighted by          │
 GEFS 31 members)         public capacity)    voivodeship)                   ▼
                                                              daily MOS per model and lead, refitted on the
PSE his-wlk-cal (actual wind & PV) ─────────────────────────► last observed days + out-of-sample errors
                                                                             │
                                                                             ▼
                                              dressed multi-model ensemble ─► P05..P95 fan, daily energy, risk
```

1. **Grid and capacity.** A 1° lattice clipped to Poland gives 48 points, each placed at the centroid of the
   Polish part of its cell. Each point represents a share of the public installed capacity of the voivodeships it
   overlaps: URE's register (11.4 GW wind, 12.8 GW licensed PV, June 2026) plus about 14 GW of rooftop PV
   distributed by population. No individual plant locations are used.
2. **Weather to power.** Solar: hourly GHI is split into beam and diffuse (Erbs), transposed onto a mix of
   south-facing and east/west planes (Hay-Davies), corrected for incidence angle and cell temperature (Faiman) and
   converted with a PVWatts-style model with inverter clipping (pvlib). Wind: 80/100 m wind is shifted to a 100 m hub
   height and passed through a generic turbine curve smoothed over the spread of speeds within a cell (a
   multi-turbine power curve).
3. **Calibration (MOS).** For every model and lead day, `y = x·(a + b·min(x, x_max) + c·f) + d` maps the physical
   output `x` onto PSE generation `y`; for solar, `f` are the sun's azimuth and a low-sun indicator, which let the
   fit correct the daily profile (row shading in winter, orientation mix). The fit is redone every day on the
   latest observed window, so the fleet's growth, curtailment and model biases are absorbed without a capacity time
   series.
4. **Uncertainty.** The errors of earlier out-of-sample forecasts, grouped by output level, form an empirical error
   distribution. Every calibrated ensemble member is dressed with the errors of its own model, scaled by
   `k = sqrt(max(k_min², 1 − s²/σ²))` (`s` = ensemble spread, `σ` = typical error): a single deterministic run gets
   the full error distribution, a widely spread ensemble only a fraction of it. Models are weighted by the inverse
   square of their recent out-of-sample error, so a weaker model (ICON's 80 m wind, GEFS radiation) counts less.
5. **Products.** Hourly quantiles P05...P95 for today to D+7, daily energy with ranges, the solar peak, and the
   probability that a day will be among the weakest 10 % of wind + solar days of the past year. Within each day the
   quantiles of the current and the next lead day's calibration are blended linearly, so the fan has no steps at
   midnight.

## Verification

A **rolling-origin hindcast** replays the whole method day by day on archived deterministic runs (Open-Meteo
Previous Runs API) and scores it against PSE generation. Each morning only data available at the 08:40 UTC issue
time are used:

- **Model runs.** For a valid hour the API's `*_previous_dayN` variable is the value predicted N x 24 h earlier,
  i.e. from the run started about N days before that hour (checked against ECMWF IFS single runs). For the D+N
  forecast of a valid hour after 01 UTC this is a 06, 12 or 18 UTC run of the issue day, published after 08:40.
  With a run counted as published 7 h after its start (Open-Meteo states 4-6 h for global models; the rule of
  [pl-forecast-bench](https://github.com/kwwaleszczynski-del/pl-forecast-bench)), the hindcast takes the D+N value
  for 00-01 UTC and the (N+1)-day value, a run of the day before the issue day, for every later hour
  (`hindcast.as_of`, tested in `tests/test_hindcast.py`). For those hours the live forecast uses the 00 UTC run of
  the issue day, 6 to 18 h younger; it also uses the full ensembles instead of three deterministic runs, so the
  hindcast scores are not a bound on the live scores in either direction (see "Live verification" below). D+7 would
  need an eight-day archive and is not scored.
  The archived day-1 temperature has the same timing problem, so the hindcast PV model uses monthly climatological
  air temperature. (The daily calibration of the live forecast fits on past days only, whose runs were all
  published by then.)
- **Observations.** The calibration window ends the day before the issue day and the error distribution comes from
  forecasts that had already been verified. A test checks that changing future observations does not change past
  forecasts. The day before is public at the issue time: PSE's `his-wlk-cal` is a near-real-time feed (45 minutes
  behind on 3 December 2026) and every day is republished in full at about 01:52 UTC the next morning
  (`results/pse_timing.json`, from `verify-live`); the October 2026 values downloaded on 31 October and on 3 December
  were identical. The hindcast still uses the values as published later, which can differ from the real-time ones
  (PSE republished 2024-2025 in bulk on 18 January 2026). Ending the calibration window, the persistence and the
  climatology on the day before that (`obs_lag=2`, `results/hindcast_obs_lag.csv`) changes the day-ahead nMAE by
  less than 0.15 points (solar 11.28 -> 11.32 %, wind 19.76 -> 19.87 %).

Window lengths (60 days for solar, 90 for wind), error inflation and `k_min` were chosen on issues before 1 October
2025 (ECMWF from June 2024, ICON and GFS from March 2025); the scores below are for the following **twelve months,
02 Oct 2025 to 30 Sep 2026**, which played no part in the tuning. The product scored is the three-model ensemble of
deterministic runs described above. Solar is scored on daylight hours (sun above the horizon at the centre of
Poland), in the hindcast and in the live verification alike. nMAE is the mean absolute error of the median relative
to mean generation; "of capacity" divides it by the installed capacity of the capacity table (11.4 GW wind, 26.8 GW
solar, June 2026); the CRPS skill score compares the full distribution with a 30-day hourly climatology; the 80 %
range should contain 80 % of the observations.

| Lead | Solar nMAE | of capacity | Solar CRPS skill | Solar in 80 % range | Wind nMAE | of capacity | Wind CRPS skill | Wind in 80 % range |
|---|---|---|---|---|---|---|---|---|
| D+1 | 11.3 % | 2.1 % | 57 % | 84 % | 19.8 % | 4.2 % | 65 % | 82 % |
| D+2 | 13.1 % | 2.4 % | 52 % | 83 % | 24.9 % | 5.3 % | 55 % | 81 % |
| D+3 | 14.5 % | 2.7 % | 48 % | 83 % | 31.7 % | 6.8 % | 44 % | 81 % |
| D+4 | 16.6 % | 3.1 % | 41 % | 83 % | 38.7 % | 8.3 % | 31 % | 81 % |
| D+5 | 20.0 % | 3.7 % | 31 % | 83 % | 47.6 % ¹ | 10.1 % ¹ | 17 % ¹ | 79 % ¹ |
| D+6 | 22.7 % | 4.2 % | 23 % | 79 % | 52.3 % ¹ | 11.1 % ¹ | 9 % ¹ | 78 % ¹ |

¹ Multi-model wind at these leads is ECMWF alone (the scores equal the ECMWF row): GFS has no hub-height wind and
ICON's archived 80 m wind reaches D+4 under the as-of rule. In the live forecast the same holds at D+6 and D+7,
because the ICON-EPS ensemble carries 80 m wind for about five days.

![hindcast skill](docs/img/hindcast_skill.png)

- **Day-ahead**: solar MAE 564 MW on a mean of 5.0 GW, wind 480 MW on
  2.4 GW. Against persistence (the same hour of the last observed day) the median cuts the
  error by 60 % for solar and 71 % for wind.
- **Skill fades with lead time** as weather predictability does: wind is useful to about four or five days (CRPS
  skill 31 % at D+4, 17 % at D+5); solar keeps 23 % skill at D+6 because the daily cycle is known in advance.
- **The ranges are close to calibrated over the year, not month by month**: 78.2-81.9 % of wind and 79.5-83.6 % of
  solar observations fall inside the 80 % range at the different leads (solar slightly too wide up to D+5), but the
  day-ahead coverage of single months ranges from 69 % (wind, February 2026) to 88 %. A single model dressed with its
  own errors is too narrow (75-79 %); the spread between models carries real information about uncertainty.
- **Seasons** (day-ahead, `results/hindcast_d1_by_month.csv`): solar nMAE is 9.8-11.9 % from March to October and
  15.9-21.7 % from November to February (snow on modules, fog and low sun). Wind errors are of the same order in MW
  all year (316-648 MW a month), so they are larger in relative terms from February to September (19.6-26.5 %) than
  from October to January (14.2-16.4 %).

**Day-ahead against single models and outside references** (`results/hindcast_benchmark_d1.csv`; the hours of the
local day after the issue day that every forecast covers: 4 429 solar and 8 526 wind hours). PSE's day-ahead
coordinated plan (PKD, report `pdgopkd`, `gen_fv` and `gen_wi`) is published on the issue day after the day-ahead
market, a median 5.7 h after the 08:40 UTC issue time, so it has fresher weather and the market results and is shown
as a reference, not as a competitor that respects the issue time. The plan is a level above the measured generation
(+344 MW solar, +229 MW wind on average, much of it curtailment, see
[pl-forecast-bench](https://github.com/kwwaleszczynski-del/pl-forecast-bench)); the rescaled plan is multiplied per
technology by actual / plan over the 14 days that end two days before the target day. For a point forecast the CRPS
equals the MAE.

| Day-ahead (D+1) | Solar MAE, MW | of capacity | Solar CRPS, MW | Solar in 80 % range | Wind MAE, MW | of capacity | Wind CRPS, MW | Wind in 80 % range |
|---|---|---|---|---|---|---|---|---|
| **Three-model ensemble** | 561 | 2.1 % | 403 | 84 % | 478 | 4.2 % | 344 | 82 % |
| ECMWF IFS only | 617 | 2.3 % | 441 | 77 % | 483 | 4.2 % | 347 | 77 % |
| DWD ICON only | 609 | 2.3 % | 436 | 76 % | 586 | 5.1 % | 417 | 77 % |
| NOAA GFS only | 726 | 2.7 % | 521 | 76 % | n/a | | n/a | n/a |
| PSE plan (PKD), published later | 649 | 2.4 % | 649 | - | 400 | 3.5 % | 400 | - |
| PSE plan, rescaled | 558 | 2.1 % | 558 | - | 370 | 3.3 % | 370 | - |
| Persistence (last observed day) | 1 393 | 5.2 % | 1 393 | - | 1 651 | 14.5 % | 1 651 | - |

The multi-model combination beats every single model for solar and matches the best single model (ECMWF) for wind
while widening its too-narrow range. ICON's 80 m wind is the weakest wind input (CRPS 417 against 347 MW for
ECMWF), which is why the models are weighted by their recent error rather than equally. PSE's plan, made later in
the day, is clearly better for wind (16 % lower MAE as published, 22 % rescaled); for solar the hindcast's median is
14 % better than the plan as published and level with the rescaled plan.

![hindcast example](docs/img/hindcast_example.png)

*Ten days around New Year 2026, the stretch of the test period with the largest swings in wind output: day-ahead
median and 80 % range against PSE generation.*

**Live verification.** The hindcast cannot use the live ensembles (Open-Meteo keeps individual ensemble members for
only a few days), so every published forecast is archived on the `forecast-archive` branch and the website scores the
archived day-ahead forecasts against PSE. `python -m res_forecast verify-live --archive-dir <archive checkout>` also
runs the three-model hindcast for the same issue days and scores both on the same hours
(`results/live_verification.csv`). The first 36 issue days (26 Oct - 2 Dec 2026; no forecast was archived on 15 November
and 1 December):

| Day-ahead, 27 Oct - 3 Dec 2026 | Solar nMAE | of capacity | Solar in 80 % range | Wind nMAE | of capacity | Wind in 80 % range |
|---|---|---|---|---|---|---|
| Live 122-member ensemble (published) | 17.0 % | 1.9 % | 84 % | 11.6 % | 3.3 % | 94 % |
| Three-model hindcast, same hours | 18.1 % | 2.0 % | 78 % | 13.4 % | 3.7 % | 90 % |

On these five weeks the live forecast was a little more accurate than the hindcast's product on the same hours, and
its ranges were wider: about right for solar, too wide for wind (94 % instead of 80 %). Five late-autumn weeks
(316 solar and 850 wind hours) are far too few to change the year-long picture above; the comparison is rerun as the
archive grows.

## Resource climate

Daily ERA5 irradiance and 100 m wind on the same 48 points, 1 January 1991 to 27 November 2026. Monthly anomalies
are relative to the 1991-2020 normal of each calendar month; national values weight the points by installed capacity
(PV capacity for irradiance, wind capacity for wind), so they describe the resource where the fleet actually is.

![anomaly maps](docs/img/climate_maps.png)

**How has 2026 been for renewables?** From 1 January to 27 November the solar yield of today's fleet layout was
**6.3 % above** the 1991-2020 mean of the same period, the **2nd best** of 36 years; the wind yield was **8.0 % below**,
29th of 36. March 2026 shows the two extremes in one month: irradiance +17 % and wind speed -19 %. A windy July
(+20 %) and September (+6 %) only partly made up for a calm spring, and October (-5 %) and November (-10 %) were calm
again.

![monthly anomalies](docs/img/climate_monthly.png)

**P50 / P90 of annual yield.** Daily ERA5 values are converted to energy with transfer functions derived from one
year of hourly ERA5 run through the same power models (see `climate.py`), for today's fleet layout and generic
equipment, 1991-2025:

| | Mean | Year-to-year variability | P50 | P90 (exceeded in 9 of 10 years) | P90 / P50 |
|---|---|---|---|---|---|
| Solar, kWh/kWp | 987 | 3.4 % | 982 | 948 | 96.5 % |
| Wind, full-load hours | 1 950 | 7.3 % | 1 952 | 1 763 | 90.3 % |
| Solar, detrended to 2025 | 1 016 | 2.8 % | 1 017 | 987 | 97.0 % |
| Wind, detrended to 2025 | 1 879 | 7.3 % | 1 866 | 1 723 | 92.3 % |

These quantiles treat 1991-2025 as one stationary climate, but the series have trends: solar yield
+1.7 ± 0.5 % per decade (least squares, t = 3.5) and wind -2.2 ± 1.2 % per decade (t = -1.8, not significant at the
5 % level). The detrended rows remove the linear trend and shift every year to the 2025 trend level
(`results/climate_summary.json`, `trend` and `exceedance_detrended`); for solar they are the better guide to the
present climate, for wind the trend is too uncertain to choose between the two rows.

Wind is about twice as variable from year to year as solar, which is why a one-year P90 haircut matters far more
for wind project finance. The best and worst years span 1 699-2 233 full-load hours for wind (1996 vs 1998) and
912-1 059 kWh/kWp for solar (2001 vs 2018). The solar resource has brightened (2011-2025 is 3.4 % above 1991-2005)
while the wind resource has weakened by 3.6 % over the same comparison. The absolute levels are generic; the
variability is the robust part.

![annual yield](docs/img/climate_annual.png)

## Running it

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"    # Linux/macOS: .venv/bin/python
python -m res_forecast backfill        # one-off history download; resumable, paced to Open-Meteo's free limits
python -m res_forecast hindcast --tune # tune on the first year of the hindcast, verify on the rest
python -m res_forecast climate         # ERA5 climatology, writes the base tables to results/climate
python -m res_forecast update          # daily run: live forecast, archive, site/index.html
python -m res_forecast update --offline   # re-render from cached data only, no API requests
python -m res_forecast verify-live --archive-dir <checkout of the forecast-archive branch>
pytest -q                              # offline tests
```

The backfill needs about two days of the free Open-Meteo budget (roughly 20 000 weighted calls, mostly 35 years of
daily ERA5 on 48 points); a daily update costs about 1 100 calls. Downloads are cached as Parquet in `data/`
(git-ignored). `results/` holds the small committed outputs: hindcast scores and parameters, and the ERA5 base
tables that let the daily run fetch only the current year.

**Automation.** `.github/workflows/daily.yml` runs `update` and deploys `site/` to GitHub Pages. Issued forecasts
are appended to a separate `forecast-archive` branch, so the main branch does not grow; the archive feeds the live
verification on the page. It runs every day at 08:40 UTC, after the 00 UTC ensemble runs are available.

## Data and licences

| Data | Source | Licence / terms |
|---|---|---|
| Ensemble forecasts, archived runs, ERA5 | [Open-Meteo](https://open-meteo.com/) APIs (free, non-commercial tier) | CC BY 4.0 |
| ECMWF IFS / IFS ENS | European Centre for Medium-Range Weather Forecasts, via Open-Meteo | CC BY 4.0 |
| ICON / ICON-EPS | Deutscher Wetterdienst, via Open-Meteo | DWD open data, attribution |
| GFS / GEFS | NOAA NCEP, via Open-Meteo | US government public domain |
| ERA5 reanalysis | Copernicus Climate Change Service (C3S), via Open-Meteo | Contains modified Copernicus Climate Change Service information; neither the European Commission nor ECMWF is responsible for any use |
| Wind and solar generation | [PSE S.A.](https://raporty.pse.pl/) reports API (`his-wlk-cal`), read with [pse-opendata](https://pypi.org/project/pse-opendata/) | public reports, attribution |
| Installed capacity | [URE](https://www.ure.gov.pl/) "Mapa OZE", 30 Jun 2026 (voivodeship sums only) | public information |
| Population | GUS, 31 Dec 2025 | public statistics |
| Voivodeship borders | [Natural Earth](https://www.naturalearthdata.com/) 1:10m admin-1 | public domain |

This project is independent and not affiliated with or endorsed by any of these organisations.

## Limitations

- National totals only. The 1° grid and voivodeship-level capacity are too coarse for regional or plant-level use.
- The spatial capacity weights are the June 2026 snapshot for the whole hindcast and climatology. The fleet grew
  during the test year (solar by several GW), mostly in the same regions; the rolling calibration absorbs the
  national level, not shifts in where the new capacity is. MAE "of capacity" uses the same June 2026 totals, which
  slightly understates it for the earlier months.
- Curtailment, negative-price shutdowns and grid constraints are only captured statistically by the rolling
  calibration; days with unusual curtailment are under-predicted by the error model.
- PSE's solar figure includes an estimate of rooftop generation and is revised; it is treated as the truth here.
- Archived ensemble members are not available, so the hindcast verifies a three-member multi-model ensemble of the
  deterministic runs, not the live 122-member ensemble. The live forecast is verified separately; five weeks of it
  are not yet enough to say whether the hindcast's scores carry over.
- The Previous Runs archive does not keep whole runs, so the as-of hindcast takes most hours from a run of the day
  before the issue day, older than the 00 UTC run the live forecast uses; D+7 is not scored. The Open-Meteo
  Single Runs API keeps whole runs, but rebuilding the hindcast on it would need about 100 000 weighted calls (ten
  days of the free tier).
- The hindcast starts in mid-2024 (PSE data), ICON and GFS runs from March 2025, so rare extremes are
  under-sampled.
- The annual yields use generic equipment and today's fleet layout; they describe the resource, not the output of a
  particular plant.

## Project layout

```
src/res_forecast/
  openmeteo.py    API client with weighted rate limiting      pse.py         PSE generation
  geo.py          grid, voivodeships, capacity weights        history.py     cached archived runs and ERA5
  power.py        pvlib PV fleet, multi-turbine wind curve    physical.py    national physical output
  calibration.py  MOS, error model, dressing, CRPS            hindcast.py    rolling-origin hindcast
  forecast.py     live ensemble forecast and KPIs             verify.py      scores
  climate.py      ERA5 anomalies and annual yields            archive.py     archive and live verification
  site.py         static website (templates/index.html)       plots.py       README charts
tools/build_static_data.py   builds the capacity table and borders from URE and Natural Earth
```

## Changes

- 2026-12-03: after a review the README names the scored product (a three-model hindcast, not the published
  ensemble) and no longer claims that the hindcast understates the live skill; added the first live verification,
  PSE's day-ahead plan as a reference, MAE relative to installed capacity, the measured publication times of the PSE
  feed with a one-day-later sensitivity run, detrended P50/P90 and the monthly spread of the interval coverage. The
  live verification now scores solar on the same daylight hours as the hindcast (before: hours with a forecast or an
  observation above zero). Hindcast scores are unchanged.
- 2026-10-31: the hindcast used the archived `previous_dayN` values as they are, which for most hours come from
  runs started after the 08:40 UTC issue time; that inflated the day-ahead CRPS skill (solar 60 % instead of 57 %,
  wind 68 % instead of 65 %) and the reported skill at every lead. It now applies the as-of rule above, scores
  D+1 to D+6, uses climatological temperature for PV and was re-tuned (wind window 90 instead of 120 days).

## License

MIT, see [LICENSE](LICENSE). Data remain under the licences of their providers listed above.
