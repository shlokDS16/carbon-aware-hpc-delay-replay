"""M1 (research/P4_PLAN_REV3.md, binding, md5 in research/P4_PLAN_REV3.md5): regression-based marginal emission signal.
Post-freeze, exploratory; labelled "regression marginal signal (Siler-Evans style), not a causal marginal estimate".

Fit (TRAIN only, per eligible BA, SPA and any BA with no fossil generation excluded as in X7): hourly change in direct-combustion
CO2 mass (ci_direct x gen_total_mw, kg/h; ci_direct = IPCC AR5 direct medians as in validate_eia_ci.py, from the FINAL
ci_hourly.parquet) regressed by OLS with intercept on the hourly change in total fossil generation (coal + gas + oil MW =
gen_total_mw x (share_coal + share_natural_gas + share_oil)), separately for 4 seasons x 24 local hours of day (96 bins; season from
the local month of the interval start: DJF, MAM, JJA, SON; hour = local hour of the interval start, BA standard-time offset of
simulate.ba_offsets()).  Differences use consecutive hourly stamps that both carry a flag-0 (valid, unrepaired) value in
ci_clean.parquet; only stamps up to the TRAIN end (2024-07-01 00:00 UTC) enter (asserted; no DEV or TEST hour is read by the fit).
m_t = slope of the bin of interval t (g/kWh).  A bin with fewer than 200 TRAIN pairs or a negative slope falls back to the BA's
all-hours TRAIN slope; if that is not positive and finite the BA falls back to its TRAIN mean direct intensity of fossil generation
(counted and reported).  m_t depends only on the calendar bin, so it is known in advance (no forecast).

Simulation (same machinery as sens_xcommon.run_ba_x: same RNG streams, jobs, placement, seed 20261111, 20,000 jobs, 3 replicates,
TEST period, 42 eligible BAs minus excluded, all three traces, S = 6, 12, 24 h, planner width HP = 98, 0.25 h grid): the existing
plans of runnow, oracle|act, lgbm|req (D), lgbm|pred, planned on the average (lifecycle) intensity and the frozen LightGBM forecasts,
and two new arms mef|act and mef|req planned on m_t (window of m_t, actual or requested runtime), are all SCORED under m_t
(ledger prefix 'under_m').  The same plans scored under the average intensity are written as 'under_ci' (check against
tables/ledger_TEST.csv).  Savings are vs runnow under the same scoring; intervals: calendar interval (frozen block bootstrap,
analyze.bootstrap 'fixed', B = 2000, seed 7 + S) and the synchronised-week interval (posthoc_inference.sync_boot, same seeds).
Usage: py -3.14 src/sens_m1.py [--smoke --bas CISO,ERCO --n-jobs 2000 --reps 1 --B 50] [--workers 2]
Outputs: tables/m1_mef_fit.csv, tables/ledger_TEST_sens_m1.csv (keys sens.m1.*), results/sens_m1.json, logs/sens_m1.log
"""
import argparse
import json
import os
import sys
import time
import zlib

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sens_xcommon as X  # noqa: E402
import posthoc_inference as P  # noqa: E402
C = X.C
sc, sim, an = C.sc, C.sim, C.an

DIRF = {"coal": 760, "natural_gas": 370, "nuclear": 0, "oil": 1116, "hydro": 0, "solar": 0, "wind": 0, "other": 0, "unknown": 575}
FOSSIL = ["coal", "natural_gas", "oil"]
TRAIN_END = pd.Timestamp("2024-07-01 00:00", tz="UTC")
MIN_BIN_N = 200
ARMS = ["runnow", "oracle|act", "lgbm|req", "lgbm|pred", "mef|act", "mef|req"]
DAY_OF_SEASON = {12: 0, 1: 0, 2: 0, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 2, 9: 3, 10: 3, 11: 3}


def ols(x, y):
    """slope, intercept, R2 of y on x with intercept."""
    n = len(x)
    if n < 3:
        return np.nan, np.nan, np.nan, n
    xm, ym = x.mean(), y.mean()
    sxx = ((x - xm) ** 2).sum()
    if sxx <= 0:
        return np.nan, np.nan, np.nan, n
    sxy = ((x - xm) * (y - ym)).sum()
    b = sxy / sxx
    syy = ((y - ym) ** 2).sum()
    r2 = (sxy * sxy) / (sxx * syy) if syy > 0 else np.nan
    return float(b), float(ym - b * xm), float(r2), n


def bin_index(utc, off):
    """96-bin index of each interval (stamp = end of hour): local start of the interval."""
    loc = utc + pd.Timedelta(hours=off) - pd.Timedelta(hours=1)
    season = loc.dt.month.map(DAY_OF_SEASON).to_numpy()
    return season * 24 + loc.dt.hour.to_numpy()


def fit_ba(ba, h, clean, off):
    """h: ci_hourly rows of the BA; clean: ci_clean rows (utc, flag).  Returns (m series on the ci_clean grid, fit dict)."""
    h = h.sort_values("utc").reset_index(drop=True)
    cl = clean.sort_values("utc").reset_index(drop=True)
    h = h.merge(cl[["utc", "flag"]], on="utc", how="inner")
    cl_utc = cl["utc"]
    ci_direct = sum(h["share_" + k].fillna(0) * v for k, v in DIRF.items())
    mass = (ci_direct * h["gen_total_mw"]).to_numpy("float64")                     # kg/h (g/kWh x MW)
    fos = (h["gen_total_mw"] * h[["share_" + f for f in FOSSIL]].fillna(0).sum(axis=1)).to_numpy("float64")   # MW
    ok = (h["flag"].to_numpy() == 0) & (h["gen_total_mw"].to_numpy() > 0)
    utc = h["utc"]
    consec = np.zeros(len(h), bool)
    consec[1:] = ((utc.iloc[1:].to_numpy() - utc.iloc[:-1].to_numpy()) == np.timedelta64(1, "h")) & ok[1:] & ok[:-1]
    train = (utc >= pd.Timestamp(sim.TRAIN[0], tz="UTC")).to_numpy() & (utc <= TRAIN_END).to_numpy()
    use = consec & train
    # leakage assertion: every stamp used (and its predecessor) lies inside TRAIN
    iu = np.where(use)[0]
    assert utc.iloc[iu].max() <= TRAIN_END and utc.iloc[iu - 1].min() >= pd.Timestamp(sim.TRAIN[0], tz="UTC"), "non-TRAIN hour in the fit"
    assert not use[(utc > TRAIN_END).to_numpy()].any(), "DEV/TEST hour selected"
    dm = np.zeros(len(h))
    df_ = np.zeros(len(h))
    dm[1:] = mass[1:] - mass[:-1]
    df_[1:] = fos[1:] - fos[:-1]
    b_all, a_all, r2_all, n_all = ols(df_[use], dm[use])
    mean_fos_int = float(mass[use & ok].sum() / fos[use & ok].sum()) if fos[use & ok].sum() > 0 else np.nan
    bins = bin_index(utc, off)
    slopes = np.full(96, np.nan)
    r2s = np.full(96, np.nan)
    ns = np.zeros(96, int)
    for b in range(96):
        sel = use & (bins == b)
        s, _, r2, n = ols(df_[sel], dm[sel])
        slopes[b], r2s[b], ns[b] = s, r2, n
    all_ok = np.isfinite(b_all) and b_all > 0
    fb_all = b_all if all_ok else mean_fos_int
    small = ns < MIN_BIN_N
    neg = (~small) & ~(slopes >= 0)          # negative (or non-finite) slope
    final = np.where(small | neg, fb_all, slopes)
    # bin-pooled R2: share of the variance of dm explained by the bin-wise lines
    sse, sst = 0.0, 0.0
    ym = dm[use].mean() if use.any() else 0.0
    for b in range(96):
        sel = use & (bins == b)
        if ns[b] >= 3 and np.isfinite(slopes[b]):
            s, a0, _, _ = ols(df_[sel], dm[sel])
            sse += ((dm[sel] - (a0 + s * df_[sel])) ** 2).sum()
            sst += ((dm[sel] - ym) ** 2).sum()
    r2_bins = 1 - sse / sst if sst > 0 else np.nan
    # m series on the ci_clean grid (all hours, calendar bin only)
    m = final[bin_index(cl_utc, off)].astype("float64")
    fit = {"ba": ba, "n_pairs_train": int(use.sum()), "slope_all": b_all, "intercept_all": a_all, "r2_all": r2_all,
           "r2_binned_pooled": float(r2_bins), "mean_fossil_intensity_train": mean_fos_int, "all_hours_fallback_failed": int(not all_ok),
           "n_bins_small": int(small.sum()), "n_bins_negative": int(neg.sum()), "n_bins_fallback": int((small | neg).sum()),
           "bin_r2_median": float(np.nanmedian(r2s)), "slope_bin_min": float(np.nanmin(final)), "slope_bin_median": float(np.median(final)),
           "slope_bin_max": float(np.nanmax(final)), "m_mean_test": float(m[(cl_utc >= "2025-07-01").to_numpy()].mean()),
           "m_mean_all": float(m.mean())}
    return m, fit, final


def run_ba_m1(ba, cfg, jobs_by_trace, offsets, m_sig):
    """Same placement and RNG as sens_xcommon.run_ba_x; plans on the average signal, mef plans on m, scored under m and ci."""
    origin, ci, usable, utc = sim.load_ba(ba, "")
    assert len(m_sig) == len(ci)
    cum_ci, cum_m = sc.cum_hours(ci), sc.cum_hours(m_sig)
    off = offsets[ba]
    first_k, fc = sim.load_fc(cfg["fc_dir"], "lgbm", ba, origin)
    for trace, jobs in jobs_by_trace.items():
        res = {"m": {}, "ci": {}}
        for rep in range(cfg["reps"]):
            rng = np.random.default_rng([cfg["seed"], rep, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
            nj = len(jobs["r_act_h"])
            idx = np.sort(rng.choice(nj, size=min(cfg["n_jobs"], nj), replace=False))
            J = {k: np.asarray(v[idx]) for k, v in jobs.items()}
            a, ok = sim.place_jobs(J, C.PERIOD, origin, off, rng, usable)
            J, a = {k: v[ok] for k, v in J.items()}, a[ok]
            r_act, r_req, r_pred, p_kw = J["r_act_h"], J["r_req_h"], J["r_pred_h"], J["power_kw"]
            day = np.floor(a / 24.0).astype(np.int64)
            lcls = np.searchsorted(sim.LEN_EDGES, r_act, side="right") - 1
            w_or = sc.window_signal_actual(ci, a)
            w_fc = C.fc_window_lat(first_k, fc, a, 0)
            w_m = sc.window_signal_actual(m_sig, a)
            for S in cfg["slacks"]:
                slack = np.full(len(a), S)
                st = {"runnow": a, "oracle|act": sc.plan_start(w_or, a, r_act, slack), "lgbm|req": sc.plan_start(w_fc, a, r_req, slack),
                      "lgbm|pred": sc.plan_start(w_fc, a, r_pred, slack), "mef|act": sc.plan_start(w_m, a, r_act, slack),
                      "mef|req": sc.plan_start(w_m, a, r_req, slack)}
                delay = np.stack([st[x] - a for x in ARMS])
                for lab, cm, sg in (("m", cum_m, m_sig), ("ci", cum_ci, ci)):
                    e_w = np.stack([p_kw * sc.realised(cm, sg, st[x], r_act) for x in ARMS])
                    e_u = np.stack([sc.realised(cm, sg, st[x], r_act) / r_act for x in ARMS])
                    res[lab][(rep, S)] = {"day": day, "lcls": lcls, "e_w": e_w.astype("float32"), "e_u": e_u.astype("float32"),
                                          "delay": delay.astype("float32"), "energy_kwh": (p_kw * r_act).astype("float32")}
        for lab in ("m", "ci"):
            d = os.path.join(cfg["outdir"], lab, trace)
            os.makedirs(d, exist_ok=True)
            flat = {}
            for kk, v in C.aggregate_arms(res[lab], len(ARMS)).items():
                for k2, vv in v.items():
                    flat[f"{kk}__{k2}"] = vv
            np.savez_compressed(os.path.join(d, f"{ba}.npz"), arms=np.array(ARMS), **flat)
        del res
    return ba, C.peak_rss_mb()


def load_accs(simdir, trace, weight, S):
    """[(d_min, acc[arms, days])] per BA (copy of the loader of sens_common.load_sim keeping the first day)."""
    import glob
    out, arms = {}, None
    for f in sorted(glob.glob(os.path.join(simdir, trace, "*.npz"))):
        z = np.load(f)
        arms = list(z["arms"])
        mats = [(int(z[k[:-len(f"__e_{weight}")] + "__day0"]), z[k].sum(axis=2)) for k in z.files if k.endswith(f"_S{S}__e_{weight}")]
        d_min = min(d0 for d0, _ in mats)
        d_max = max(d0 + m.shape[1] for d0, m in mats)
        acc = np.zeros((mats[0][1].shape[0], d_max - d_min))
        for d0, m in mats:
            acc[:, d0 - d_min: d0 - d_min + m.shape[1]] += m
        out[os.path.basename(f)[:-4]] = (d_min, acc)
    return arms, out


def analyse(simdir, trace, weight, S, B, ctxkey):
    arms, accs = load_accs(simdir, trace, weight, S)
    bas = sorted(accs)
    idx = {a: i for i, a in enumerate(arms)}
    data = {b: {S: accs[b][1]} for b in bas}
    _, point, boot, _, _ = an.bootstrap(arms, data, S, B, 7 + S, "fixed")
    tot_pt, tot_b, nf, Dg = P.sync_boot([accs[b] for b in bas], B, 7 + S)
    sv_s = np.stack([an.savings_from(tot_b[i], idx) for i in range(B)])
    sv_pt_s = an.savings_from(tot_pt, idx)
    assert np.allclose(sv_pt_s, point, atol=1e-9), "sync point != calendar point"
    q = lambda v: [float(np.quantile(v, 0.025)), float(np.quantile(v, 0.975))]  # noqa: E731
    rows = [(f"{ctxkey}.n_ba", len(bas))]
    for kind, bt in (("cal", boot), ("sync", sv_s)):
        for a in arms:
            if a == "runnow":
                continue
            lo, hi = q(bt[:, idx[a]])
            if kind == "cal":
                rows += [(f"{ctxkey}.saving.{a}", float(point[idx[a]]))]
            rows += [(f"{ctxkey}.saving_{kind}_lo.{a}", lo), (f"{ctxkey}.saving_{kind}_hi.{a}", hi)]
        # contrasts and shares
        def cst(name, pl, mi, bt=bt, kind=kind):
            est = sum(point[idx[x]] for x in pl) - sum(point[idx[x]] for x in mi)
            d = sum(bt[:, idx[x]] for x in pl) - sum(bt[:, idx[x]] for x in mi)
            lo, hi = q(d)
            return [(f"{ctxkey}.contrast.{name}.est", float(est)), (f"{ctxkey}.contrast_{kind}_lo.{name}", lo), (f"{ctxkey}.contrast_{kind}_hi.{name}", hi)]
        rows += cst("mef_act_minus_D", ["mef|act"], ["lgbm|req"])
        rows += cst("mef_req_minus_D", ["mef|req"], ["lgbm|req"])
        rows += cst("mef_act_minus_mef_req", ["mef|act"], ["mef|req"])
        rows += cst("oracle_act_minus_mef_act", ["oracle|act"], ["mef|act"])
        rows += cst("mef_act_minus_oracle_act", ["mef|act"], ["oracle|act"])
        rows += cst("pred_minus_D", ["lgbm|pred"], ["lgbm|req"])
        with np.errstate(divide="ignore", invalid="ignore"):
            share = point[idx["lgbm|req"]] / point[idx["mef|act"]]
            sh_b = bt[:, idx["lgbm|req"]] / bt[:, idx["mef|act"]]
        lo, hi = q(sh_b[np.isfinite(sh_b)]) if np.isfinite(sh_b).any() else (np.nan, np.nan)
        rows += [(f"{ctxkey}.share_D_of_mef_act.est", float(share)), (f"{ctxkey}.share_D_of_mef_act_{kind}_lo", lo),
                 (f"{ctxkey}.share_D_of_mef_act_{kind}_hi", hi)]
    # mean start delay (hours, job-weighted) per arm
    return rows, {a: float(point[idx[a]]) for a in arms}


def mean_delay_rows(simdir, trace, S, ctxkey):
    md = X.mean_delay(simdir, trace, S)
    return [(f"{ctxkey}.meandelay_h.{a}", v) for a, v in md.items()]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--bas", default="")
    ap.add_argument("--n-jobs", type=int, default=20000)
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--seed", type=int, default=20261111)
    ap.add_argument("--traces", default="PM100,FDATA,KIT_FH2")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--B", type=int, default=2000)
    ap.add_argument("--fit-only", action="store_true")
    ap.add_argument("--analyse-only", action="store_true", help="reuse the saved simulation arrays (no re-simulation)")
    args = ap.parse_args()
    ctx = C.Ctx("m1", args.smoke)
    log = ctx.log
    want = open(os.path.join(C.ROOT, "research", "P4_PLAN_REV3.md5")).read().split()[0]
    got = C.md5_file(os.path.join(C.ROOT, "research", "P4_PLAN_REV3.md"))
    if want != got:
        sys.exit("research/P4_PLAN_REV3.md changed after its md5 was written")
    C.verify_frozen()
    C.sim.check_prereg()
    ctx.header({"sim_seed": args.seed, "analysis_seed": "7 + S", "B": args.B, "reps": args.reps, "n_jobs": args.n_jobs},
               ["data/derived/jobs.parquet", "data/derived/ci_clean.parquet", "data/derived/ci_hourly.parquet"])
    log("P4_PLAN_REV3.md md5 " + got)
    bas = C.eligible_bas(args.bas.split(",") if args.bas else None)
    offsets = sim.ba_offsets()
    cl = pd.read_parquet(os.path.join(C.ROOT, "data", "derived", "ci_clean.parquet"), columns=["ba", "utc", "flag"], filters=[("ba", "in", bas)])
    cl["utc"] = pd.to_datetime(cl["utc"], utc=True)
    hcols = ["ba", "utc", "gen_total_mw"] + ["share_" + k for k in DIRF]
    h = pd.read_parquet(os.path.join(C.ROOT, "data", "derived", "ci_hourly.parquet"), columns=hcols, filters=[("ba", "in", bas)])
    h["utc"] = pd.to_datetime(h["utc"], utc=True)
    msig, fits, excl = {}, [], []
    for ba in bas:
        hb = h[h["ba"] == ba]
        fos = (hb["gen_total_mw"] * hb[["share_" + f for f in FOSSIL]].fillna(0).sum(axis=1))
        if not (fos > 0).any():
            excl.append(ba)
            log(f"M1 excluded {ba}: no fossil generation")
            continue
        m, fit, _ = fit_ba(ba, hb, cl[cl["ba"] == ba], offsets[ba])
        msig[ba] = m
        fits.append(fit)
    del h, cl
    fit_df = pd.DataFrame(fits)
    fit_df.to_csv(os.path.join(ctx.tab, "m1_mef_fit.csv"), index=False)
    log(f"fit done for {len(fit_df)} BAs; excluded {excl}; median R2(all hours) {fit_df['r2_all'].median():.3f}; "
        f"BAs with fallback bins {int((fit_df['n_bins_fallback'] > 0).sum())}; all-hours fallback failed {int(fit_df['all_hours_fallback_failed'].sum())}")
    log("fit table:\n" + fit_df[["ba", "n_pairs_train", "slope_all", "r2_all", "r2_binned_pooled", "n_bins_small", "n_bins_negative",
                                "slope_bin_min", "slope_bin_median", "slope_bin_max", "m_mean_test"]].round(3).to_string())
    rows = [("sens.m1.meta.n_bas", len(fit_df)), ("sens.m1.meta.excluded_bas", ",".join(excl) if excl else "none"),
            ("sens.m1.meta.label", "regression marginal signal (Siler-Evans style), not a causal marginal estimate"),
            ("sens.m1.meta.min_bin_n", MIN_BIN_N), ("sens.m1.meta.train_end", str(TRAIN_END)),
            ("sens.m1.fit.r2_all.median", float(fit_df["r2_all"].median())),
            ("sens.m1.fit.r2_all.q25", float(fit_df["r2_all"].quantile(0.25))), ("sens.m1.fit.r2_all.q75", float(fit_df["r2_all"].quantile(0.75))),
            ("sens.m1.fit.r2_all.min", float(fit_df["r2_all"].min())), ("sens.m1.fit.r2_all.max", float(fit_df["r2_all"].max())),
            ("sens.m1.fit.r2_binned_pooled.median", float(fit_df["r2_binned_pooled"].median())),
            ("sens.m1.fit.r2_binned_pooled.q25", float(fit_df["r2_binned_pooled"].quantile(0.25))),
            ("sens.m1.fit.r2_binned_pooled.q75", float(fit_df["r2_binned_pooled"].quantile(0.75))),
            ("sens.m1.fit.slope_all.median", float(fit_df["slope_all"].median())),
            ("sens.m1.fit.n_bins_fallback.total", int(fit_df["n_bins_fallback"].sum())),
            ("sens.m1.fit.n_bins_small.total", int(fit_df["n_bins_small"].sum())),
            ("sens.m1.fit.n_bins_negative.total", int(fit_df["n_bins_negative"].sum())),
            ("sens.m1.fit.n_bas_with_fallback", int((fit_df["n_bins_fallback"] > 0).sum())),
            ("sens.m1.fit.bas_with_fallback", ",".join(fit_df.loc[fit_df["n_bins_fallback"] > 0, "ba"])),
            ("sens.m1.fit.n_bas_all_hours_fallback_failed", int(fit_df["all_hours_fallback_failed"].sum()))]
    for _, r in fit_df.iterrows():
        rows += [(f"sens.m1.fit.{r['ba']}.r2_all", r["r2_all"]), (f"sens.m1.fit.{r['ba']}.slope_all", r["slope_all"]),
                 (f"sens.m1.fit.{r['ba']}.n_bins_fallback", int(r["n_bins_fallback"]))]
    if args.fit_only:
        C.write_ledger(ctx, rows, "sens.m1.")
        return
    # --- simulation
    free_gb = __import__("psutil").virtual_memory().available / 1e9
    log(f"free RAM {free_gb:.2f} GB; workers {args.workers}")
    traces = args.traces.split(",")
    jobs = None if args.analyse_only else X.load_jobs_x(traces=traces, log=log)
    cfg = dict(seed=args.seed, reps=args.reps, n_jobs=args.n_jobs, slacks=(6.0, 12.0, 24.0), fc_dir="data/derived/forecasts",
               outdir=ctx.simdir())
    if not args.analyse_only:
        from joblib import Parallel, delayed
        t0 = time.time()
        out = Parallel(n_jobs=min(args.workers, 2), verbose=0)(delayed(run_ba_m1)(ba, cfg, jobs, offsets, msig[ba]) for ba in fit_df["ba"])
        ctx.peak_workers_mb = max(p for _, p in out)
        log(f"simulated {len(out)} BAs x {len(traces)} traces x {args.reps} reps in {time.time() - t0:.0f} s; worker peak RSS {ctx.peak_workers_mb:.0f} MB")
    else:
        log("analyse-only: reusing saved simulation arrays in " + cfg["outdir"])
    res, maxdev = {}, [0.0]
    led = pd.read_csv(os.path.join(C.ROOT, "tables", "ledger_TEST.csv")).set_index("key")["value"]
    for trace in traces:
        for S in (6, 12, 24):
            for w in ("w", "u"):
                for lab, name in (("m", "under_m"), ("ci", "under_ci")):
                    key = f"sens.m1.{trace}.{w}.S{S}.{name}"
                    r_, sv = analyse(os.path.join(cfg["outdir"], lab), trace, w, S, args.B, key)
                    rows += r_
                    res[f"{trace}.{w}.S{S}.{name}"] = sv
                    if w == "w":
                        rows += mean_delay_rows(os.path.join(cfg["outdir"], lab), trace, S, key)
                    if lab == "ci" and not args.smoke and args.n_jobs == 20000 and args.reps == 3 and not args.bas:
                        for a in ("oracle|act", "lgbm|req", "lgbm|pred"):
                            k = f"TEST.{trace}.{w}.S{S}.saving.{a}"
                            if k in led.index:
                                dev = abs(led[k] - sv[a])
                                maxdev[0] = max(maxdev[0], dev)
                                assert dev < 5e-4, (k, led[k], sv[a])   # 41 BAs here (SPA excluded) vs 42 in the primary run
                log(f"m1 {trace} {w} S{S} under m: " + "; ".join(f"{a} {100 * v:.2f} %" for a, v in res[f'{trace}.{w}.S{S}.under_m'].items() if a != "runnow")
                    + " | under ci: " + "; ".join(f"{a} {100 * v:.2f} %" for a, v in res[f'{trace}.{w}.S{S}.under_ci'].items() if a != "runnow"))
    log(f"check: under-ci savings of oracle|act, lgbm|req, lgbm|pred vs tables/ledger_TEST.csv (42 BAs; M1 has 41, SPA excluded): max abs deviation {maxdev[0]:.2e} (asserted < 5e-4)")
    rows.append(("sens.m1.meta.check_underci_vs_primary_maxabsdev", float(maxdev[0])))
    seen, uniq = set(), []
    for k, v in rows:                                    # point estimates are emitted once per interval type: keep one row per key
        if k not in seen:
            seen.add(k)
            uniq.append((k, v))
    rows = uniq
    C.write_ledger(ctx, rows, "sens.m1.")
    json.dump({"savings": res, "fit_median_r2": float(fit_df["r2_all"].median())}, open(os.path.join(ctx.res, "sens_m1.json"), "w"), indent=1)
    log("ledger " + ctx.ledger_path())
    ctx.footer()
    if not args.smoke:
        open(ctx.done_path(), "w").write("done\n")


if __name__ == "__main__":
    main()
