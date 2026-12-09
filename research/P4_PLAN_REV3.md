# Revision 3 analyses, fixed before running (2026-12-09 11:00 IST, controller; D0038)

Post-freeze, exploratory unless stated. PREREG.md and every earlier plan stay byte-identical. Each item writes its own
ledger `tables/ledger_TEST_sens_<id>.csv` (columns key,value,source; keys prefixed `sens.<id>.`), a log in `logs/`, a JSON
in `results/`, and one row in `research/PREREG_DEVIATIONS.md`. Every script imports the frozen machinery
(`src/sens_xcommon.py`, `src/simcore.py`, `src/analyze.py`) and changes none of it; its docstring cites this plan and the md5
in `research/P4_PLAN_REV3.md5`. Sample, seeds, slacks, arms, weights, the TEST period and the frozen calendar
(synchronised-week) bootstrap are those of the item the new run extends, unless stated. Intervals: 95 % percentile.
Any item that cannot be completed is reported as not done, with the reason, never replaced by a different analysis.

## T1 Threshold rule under data latency (concern 2)
T1a State the information lag of each rule from the code: the threshold rule reads ci[floor(t) - 1] (the last completed
hour) and the trailing 168-h 25th percentile ending at floor(t) - 1; arm D (lgbm|req) plans at arrival a with the forecast
issued from data up to the hour stated in the code. Write both lags (hours between the newest intensity value used and the
decision time) into the ledger; no run.
T1b Re-run the threshold arm with latency L in {1, 3, 6, 24, 48} h: at decision time t it reads ci[floor(t) - L] and the
trailing 168-h 25th percentile ending at floor(t) - L (causality test as in `threshold_causality_test`, adapted). Arms per L:
runnow, thresh_L, and D under the same latency L (L = 1 is the primary D; L = 3, 6 as in S2, L = 24, 48 as in S2b, same
forecast-lag machinery). All three traces, S = 12 h primary, also 6 and 24 h; job sample, seed and replicates of S2b.
Report the saving of thresh_L and D_L and the paired difference thresh_L - D_L (pp, frozen calendar bootstrap) per trace.

## P1 Placement (concern 4)
P1a Extend the shift check of `src/sens_arms.py --item shift` (PM100, arrivals shifted by whole hours of clock, z0 = frozen
placement) to shifts of -12, -6, +6, +12 h, same arms, contrasts (H2, H3, D saving, oracle|act saving) and slacks.
P1b Local-time placement with daylight saving: place each job so that its local wall-clock submit time at the trace site
(PM100 Europe/Rome, KIT FH2 Europe/Berlin, F-DATA Asia/Tokyo) equals the same local wall-clock time in the BA's own IANA
zone with US daylight saving (zone per BA from `tables/ba_utc_offset.csv` and the EIA BA list), on the same TEST weeks.
State in the docstring exactly how the frozen placement differs. Same arms and contrasts as P1a, all three traces, S = 12 h,
and the difference from the frozen placement.

## I1 Workload-sample inference with more outer draws (concern 5)
Re-run `src/sens_s1.py` (user-cluster outer bootstrap crossed with the frozen calendar bootstrap) with n_outer = 200 (or
the largest number that finishes within 6 h at the measured per-draw time, at least 200 if feasible; the number used is
written to the ledger), new ledger prefix `sens.i1.`; the 30-draw ledger stays. Same statistics as S1.

## F1 Decision-focused forecast quality (concern 6)
For every forecaster with saved TEST forecasts (lgbm and the rivals in `tables/forecast_skill.csv`) and for the oracle,
over the primary TEST job sample at S = 12 h (also 6 and 24 h) with actual runtimes: for each job, rank all feasible
candidate starts (0.25 h grid in [a, a + S]) by the forecaster's window cost and by the realised window cost.
Metrics, energy-weighted over jobs and pooled per trace: (i) normalised regret = (realised cost of the forecast-chosen
start - realised cost of the best start) / (realised cost of run-now - realised cost of the best start), jobs with zero
denominator dropped and counted; (ii) mean Spearman correlation between forecast and realised window costs within the
candidate set; (iii) top-1 hit rate (chosen start within 1 % of the best realised cost). Report beside TEST MAE and test
whether the MAE ordering equals the regret ordering. Also the same metrics per forecast lead bucket (0-24, 24-48, 48-96 h of
window start after issue) to show where skill is lost.

## E1 Signal validation against EIA published intensity (concern m3)
Extend `src/validate_eia_ci.py` from ERCO to at least eight BAs chosen before looking at results: the eight eligible BAs
with the largest TRAIN mean generation (written to the ledger). Source: EIA's published hourly CO2 emissions intensity
for generated electricity per BA (same files as ERCO). Per BA and period (TRAIN, DEV, TEST): hourly Pearson r, bias, MAE,
daily-mean r, and the mean within-day Spearman rank correlation of hourly values (the quantity a delay planner uses), for
our lifecycle signal and the two direct-combustion variants. If the files cannot be obtained, user step, item not done.

## M1 Regression-based marginal emission signal (concern 1)
Per eligible BA (SPA excluded as in X7), Siler-Evans style on TRAIN only: regress hourly change in CO2 mass (direct
combustion factors, the `ci_direct` variant of `validate_eia_ci.py`, times generation) on hourly change in total fossil
generation, OLS with intercept, separately for 4 seasons x 24 hours of day (96 bins); MEF signal m_t = slope of t's bin
(g/kWh). Bins with fewer than 200 TRAIN hours or negative slope fall back to the BA's all-hours slope; counts reported.
Because m_t depends only on calendar bin, it is known in advance (no forecast). On the primary TEST sample and calendar
bootstrap, all three traces, S = 6, 12, 24 h: score the existing plans of runnow, D (lgbm|req), lgbm|pred and oracle|act
(planned on average intensity) under m_t, and add arms mef|act and mef|req (planned on m_t with actual or requested
runtime). Report savings vs runnow under m_t with intervals, the share of the mef|act saving that D attains, per-BA fit R2
(median, IQR), and the BAs with fallback bins.

## Not run
ENTSO-E own-grid replay for PM100 (IT) and KIT FH2 (DE) needs a Transparency Platform API token: user step only.
