"""Exploratory item F1: decision-focused forecast quality (research/P4_PLAN_REV3.md item F1, binding; md5
7dad2130dd211de0008e89b946d67ad3 in research/P4_PLAN_REV3.md5), post-freeze.  Imports the frozen machinery and changes none of it.

Design (details fixed here where the plan leaves them open):
  * Sample: the primary TEST sample of simulate.py / sens_x9.py (seed 20261111, 3 replicates, 20 000 jobs per trace and BA, 42 eligible
    BAs, same RNG use, same place_jobs), actual runtimes, candidate starts on the 0.25 h grid in [a, a + S], S = 12 h primary, also 6, 24.
  * Forecasters: the five saved TEST forecasters in data/derived/forecasts (lgbm, persistence, snaive_day, snaive_week, profile7)
    and the oracle (window_signal_actual).  For each job the forecast window cost of every candidate is the plan_start cost (planner
    signal x actual runtime, same width HP = 98), the realised window cost is the integral of the actual ci over [s, s + R_act].
    The chosen start is the first minimum of the forecast cost, asserted equal to simcore.plan_start (all jobs of the first 3000 of
    every set).
  * Regret: (real[chosen] - real[best]) / (real[run-now] - real[best]) per job; jobs with a zero denominator (run-now is within 1e-9
    of the best candidate) are dropped from the regret and counted.  Reported: energy-weighted mean of the per-job ratio (primary;
    weight = job energy p_kW x R_act), unweighted mean, and the ratio of sums in g CO2e (energy weighted denominator and numerator).
  * Spearman: within-job rank correlation between the forecast and realised window costs over the candidate set (costs rounded to
    1e-10 of the row maximum so that float noise does not create ranks); an undefined correlation (constant costs) is counted as NaN
    and enters the primary mean as 0 (no information), the mean over defined jobs is reported beside it.
  * Hit rate: real[chosen] <= 1.01 x real[best].  Spearman and hit rate are reported on the kept (non-zero-denominator) jobs
    (primary) and on all scored jobs.
  * Lead buckets: with arrivals at the issue hour every window start lies 0-25 h after issue, so the 24-48 and 48-96 h buckets cannot
    be reached by the frozen set-up.  They are evaluated with the existing data-latency machinery (sens_common.fc_window_lat): the
    forecast used is the one issued k hours before floor(a), k = 0, 24, 48, 72, so window starts lie k .. k + S + 1 h after issue
    (bucket 0-24 for k = 0, 24-48 for k = 24, 48-96 for k = 48 and 72).  The oracle is lag-free and is evaluated at k = 0 only.
    k > 0 is run at S = 12 only.  Beyond the last real lead (96 - k intervals) the planner holds the lead-96 value (frozen rule).
  * MAE: (a) TEST MAE of the saved forecasts per BA and lead bucket (tables/secondary_forecast_mae.csv), weighted by the BA's scored
    jobs of the trace (bucket 1-24 for k = 0, 25-48 for k = 24, 49-96 for k = 48 and 72; also the 1-96 mean); (b) MAE over the scored
    jobs' own windows (real forecast leads of the window, job weighted).  Kendall tau-b between the MAE ordering and the regret
    ordering of the five forecasters per trace, S and k (also with the oracle as a sixth item).
  * Checks: oracle regret 0 and hit rate 1 (assert); lgbm chosen starts equal sim.fc_window plan_start of the frozen lgbm|act arm
    (assert, first 3000 jobs of every set) and the lgbm arm's realised grams equal the frozen results/sim_TEST lgbm|act e_w sums
    (per BA, trace, replicate, S; relative difference asserted below 1e-4).
Outputs: tables/ledger_TEST_sens_f1.csv (key,value,source; prefix sens.f1.), tables/f1_regret.csv, results/sens_f1_results.json,
logs/sens_f1.log.
Usage: py -3.14 src/sens_f1.py [--smoke --bas CISO,ERCO --n-jobs 2000 --reps 1 --traces PM100] [--workers 2]
"""
import json
import os
import sys
import time
import zlib

import numpy as np
import pandas as pd
from scipy.stats import kendalltau, rankdata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sens_xcommon as X  # noqa: E402
from sens_x9 import plan_cost  # noqa: E402  (copy of simcore.plan_start up to the cost matrix; equality with plan_start asserted here)
C = X.C
sc, sim = C.sc, C.sim

PLAN_MD5 = "7dad2130dd211de0008e89b946d67ad3"
MODELS = ["lgbm", "persistence", "snaive_day", "snaive_week", "profile7"]
SLACKS = (6, 12, 24)
PRIMARY_S = 12
LAGS = (0, 24, 48, 72)
BUCKET_OF_LAG = {0: "0-24", 24: "24-48", 48: "48-96", 72: "48-96"}
MAE_BUCKET_OF_LAG = {0: "1-24", 24: "25-48", 48: "49-96", 72: "49-96"}
HIT_TOL = 0.01
ZERO_DEN = 1e-9
KEEP_REL = 1e-6   # deviation 15: a job is kept when run-now exceeds the best start by more than 1e-6 of run-now (1e-9 let float noise set the regret)
ASSERT_N = 3000
FIELDS = ["n_all", "n_kept", "w_all", "w_kept", "reg_w", "reg_u", "g_num", "g_den",
          "sp_w_all", "sp_u_all", "sp_w_kept", "sp_u_kept", "spv_w_kept", "spv_wsum_kept", "spv_u_kept", "spv_n_kept",
          "spnan_all", "spnan_kept", "hit_w_all", "hit_u_all", "hit_w_kept", "hit_u_kept", "mae_sum", "now_n", "now_n_kept",
          "reg2_w", "reg2_u", "hit2_w_kept", "now2_n_kept"]
FI = {f: i for i, f in enumerate(FIELDS)}


def row_spearman(rx, ry):
    """Spearman correlation per row of two cost matrices (ties averaged); NaN when a row is constant."""
    ax = rankdata(rx, axis=1)
    ay = rankdata(ry, axis=1)
    ax -= ax.mean(axis=1, keepdims=True)
    ay -= ay.mean(axis=1, keepdims=True)
    num = (ax * ay).sum(axis=1)
    den = np.sqrt((ax * ax).sum(axis=1) * (ay * ay).sum(axis=1))
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(den > 1e-9, num / den, np.nan)
    return out


def rel_round(m):
    """Round to 1e-10 of the row maximum so that float noise in cumulative sums creates no spurious ranks."""
    sc_ = np.maximum(np.abs(m).max(axis=1, keepdims=True), 1e-300)
    return np.round(m / sc_, 10)


def selftest():
    rng = np.random.default_rng(5)
    x = rng.normal(size=(50, 17))
    assert np.allclose(row_spearman(x, x), 1.0)
    assert np.allclose(row_spearman(x, -x), -1.0)
    flat = np.ones((3, 9))
    assert np.isnan(row_spearman(flat, x[:3, :9])).all()
    y = rng.normal(size=(50, 17))
    from scipy.stats import spearmanr
    assert abs(row_spearman(x, y)[7] - spearmanr(x[7], y[7])[0]) < 1e-12
    # float noise in a constant-signal cost must tie after rounding
    sig = np.full((4, sc.HP), 401.123456)
    cost, _ = plan_cost(sig, np.array([10.3, 11.7, 20.0, 5.5]), np.array([2.0, 3.3, 1.0, 7.1]), np.full(4, 12.0))
    r = rel_round(cost)
    assert (r.max(axis=1) - r.min(axis=1) < 1e-9).all(), "constant-signal costs must tie after rounding"
    return True


def add_metrics(acc, cost_f, real, rank_real_ok, real_r, e_kwh, p_kw, now_idx_cost, mae_job):
    """Update the accumulator vector of one (trace, S, k, model) with one replicate of jobs.  cost_f/real [n, K]."""
    n, K = real.shape
    ch = np.argmin(cost_f, axis=1)
    rows = np.arange(n)
    rc = real[rows, ch]
    best = real.min(axis=1)
    now = real[:, 0]
    den = now - best
    kept = den > max(ZERO_DEN, KEEP_REL) * np.maximum(now, 1e-300)
    reg = np.zeros(n)
    reg[kept] = (rc[kept] - best[kept]) / den[kept]
    cr = rel_round(cost_f)
    sp = row_spearman(cr, real_r)
    # tie-robust choice (secondary): earliest candidate whose cost ties the minimum after the 1e-10 rounding; a forecast that is flat
    # over the window (persistence) then runs now instead of choosing by floating-point noise as the frozen argmin does
    ch2 = np.argmax(cr <= cr.min(axis=1, keepdims=True) + 1e-10, axis=1)
    rc2 = real[rows, ch2]
    reg2 = np.zeros(n)
    reg2[kept] = (rc2[kept] - best[kept]) / den[kept]
    nan = np.isnan(sp)
    sp0 = np.where(nan, 0.0, sp)
    hit = (rc <= (1.0 + HIT_TOL) * best).astype(float)
    kw = kept.astype(float)
    a = acc
    a[FI["n_all"]] += n
    a[FI["n_kept"]] += kept.sum()
    a[FI["w_all"]] += e_kwh.sum()
    a[FI["w_kept"]] += e_kwh[kept].sum()
    a[FI["reg_w"]] += (e_kwh * reg)[kept].sum()
    a[FI["reg_u"]] += reg[kept].sum()
    a[FI["g_num"]] += (p_kw * (rc - best))[kept].sum()
    a[FI["g_den"]] += (p_kw * den)[kept].sum()
    a[FI["sp_w_all"]] += (e_kwh * sp0).sum()
    a[FI["sp_u_all"]] += sp0.sum()
    a[FI["sp_w_kept"]] += (e_kwh * sp0 * kw).sum()
    a[FI["sp_u_kept"]] += (sp0 * kw).sum()
    ok = kept & ~nan
    a[FI["spv_w_kept"]] += (e_kwh * sp0)[ok].sum()
    a[FI["spv_wsum_kept"]] += e_kwh[ok].sum()
    a[FI["spv_u_kept"]] += sp0[ok].sum()
    a[FI["spv_n_kept"]] += ok.sum()
    a[FI["spnan_all"]] += nan.sum()
    a[FI["spnan_kept"]] += (nan & kept).sum()
    a[FI["hit_w_all"]] += (e_kwh * hit).sum()
    a[FI["hit_u_all"]] += hit.sum()
    a[FI["hit_w_kept"]] += (e_kwh * hit * kw).sum()
    a[FI["hit_u_kept"]] += (hit * kw).sum()
    a[FI["mae_sum"]] += mae_job.sum()
    a[FI["now_n"]] += (ch == 0).sum()
    a[FI["now_n_kept"]] += ((ch == 0) & kept).sum()
    a[FI["reg2_w"]] += (e_kwh * reg2)[kept].sum()
    a[FI["reg2_u"]] += reg2[kept].sum()
    a[FI["hit2_w_kept"]] += (e_kwh * (rc2 <= (1.0 + HIT_TOL) * best) * kw).sum()
    a[FI["now2_n_kept"]] += ((ch2 == 0) & kept).sum()
    return ch, rc, kept, reg, hit


def run_ba_f1(ba, cfg, jobs_by_trace, offsets):
    origin, ci, usable, _ = sim.load_ba(ba, "")
    cum_ci = sc.cum_hours(ci)
    off = offsets[ba]
    fcs = {m: sim.load_fc("data/derived/forecasts", m, ba, origin) for m in MODELS}
    acc = {}
    chk = []
    for trace, jobs in jobs_by_trace.items():
        frozen = np.load(os.path.join(C.ROOT, "results", "sim_TEST", trace, f"{ba}.npz"))
        farms = list(frozen["arms"])
        for rep in range(cfg["reps"]):
            rng = np.random.default_rng([cfg["seed"], rep, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
            nj = len(jobs["r_act_h"])
            idx = np.sort(rng.choice(nj, size=min(cfg["n_jobs"], nj), replace=False))
            J = {k: np.asarray(v[idx]) for k, v in jobs.items()}
            a, ok = sim.place_jobs(J, C.PERIOD, origin, off, rng, usable)
            J, a = {k: v[ok] for k, v in J.items()}, a[ok]
            r_act = J["r_act_h"]
            p_kw = J["power_kw"].astype("float64")
            e_kwh = p_kw * r_act
            n = len(a)
            sig_or = sc.window_signal_actual(ci, a)
            for S in cfg["slacks"]:
                K = int(round(S / sc.STEP)) + 1
                offs = np.arange(K) * sc.STEP
                cand = a[:, None] + offs[None, :]
                real = sc.realised(cum_ci, ci, cand.ravel(), np.repeat(r_act, K)).reshape(n, K)
                real_r = rel_round(real)
                real_rank = None
                slack = np.full(n, float(S))
                for model in ["oracle"] + MODELS:
                    for k in (LAGS if (S == PRIMARY_S and model != "oracle") else (0,)):
                        if model == "oracle":
                            sig = sig_or
                        else:
                            sig = C.fc_window_lat(*fcs[model], a, k)
                        cost, offs2 = plan_cost(sig, a, r_act, slack)
                        assert cost.shape == real.shape and np.array_equal(offs2, offs)
                        # window MAE over the real forecast leads of each window (leads k+1..96)
                        if model == "oracle":
                            mae_job = np.zeros(n)
                        else:
                            mae_job = np.abs(sig[:, :96 - k] - sig_or[:, :96 - k]).mean(axis=1)
                        key = (trace, S, k, model)
                        vec = acc.setdefault(key, np.zeros(len(FIELDS)))
                        ch, rc, kept, reg, hit = add_metrics(vec, cost, real, None, real_r, e_kwh, p_kw, None, mae_job)
                        # chosen start equals simcore.plan_start (frozen planner) on the first jobs of the set
                        m_ = min(ASSERT_N, n)
                        s_ref = sc.plan_start(sig[:m_], a[:m_], r_act[:m_], slack[:m_])
                        assert np.array_equal(a[:m_] + offs[ch[:m_]], s_ref), ("chosen start differs from plan_start", ba, trace, S, k, model)
                        if model == "oracle":
                            # the oracle plans on the actual signal, so its chosen start must be a best realised start
                            best = real.min(axis=1)
                            assert np.all(rc - best <= 1e-5 + 1e-9 * best), ("oracle chosen start is not best", ba, trace, S)
                            assert hit.min() == 1.0
                            # kept is empty when every window of every job has the same realised cost (flat signal, e.g. a
                            # hydro-only BA): normalised regret is then undefined for all jobs, so there is nothing to check
                            if kept.any():
                                assert np.all((rc - best)[kept] <= 1e-5 * best[kept] + 1e-9), ("oracle regret not 0", ba, trace, S, float(np.abs(reg[kept]).max()))
                        if model == "lgbm" and k == 0:
                            # (i) the same starts as the frozen lgbm|act arm: plan_start on sim.fc_window
                            s_fr = sc.plan_start(sim.fc_window(*fcs["lgbm"], a[:m_]), a[:m_], r_act[:m_], slack[:m_])
                            assert np.array_equal(a[:m_] + offs[ch[:m_]], s_fr), "lgbm chosen start differs from frozen lgbm|act"
                            # (ii) realised grams equal the frozen results (all jobs)
                            ew = float((p_kw * rc).sum())
                            ew_now = float((p_kw * real[:, 0]).sum())
                            if cfg["n_jobs"] != 20000 or cfg["seed"] != 20261111:
                                continue                     # smoke samples differ from the frozen run: no comparison
                            fz = frozen[f"r{rep}_S{S}__e_w"]
                            f_l = float(fz[farms.index("lgbm|act")].sum())
                            f_n = float(fz[farms.index("runnow")].sum())
                            chk.append((trace, ba, rep, S, ew, f_l, ew_now, f_n))
                            assert abs(ew - f_l) <= 1e-4 * abs(f_l) + 1e-6, ("lgbm grams differ from frozen", ba, trace, rep, S, ew, f_l)
                            assert abs(ew_now - f_n) <= 1e-4 * abs(f_n) + 1e-6, ("run-now grams differ from frozen", ba, trace, rep, S)
                        del cost
                del real, real_r, cand
    return ba, acc, chk, C.peak_rss_mb()


def free_ram_gb():
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 30
    except Exception:
        return float("nan")


def tab_mae(path):
    d = pd.read_csv(path)
    return {(r.ba, r.model, r.bucket): r.mae for r in d.itertuples()}, {(r.ba, r.model, r.bucket): r.n for r in d.itertuples()}


def finalize(accs, bas, mae_v, mae_n, ctx):
    """Pool over BAs and build the full table and the Kendall tau table."""
    rows = []
    keys = sorted({k for ba in bas for k in accs[ba]})
    for key in keys:
        trace, S, k, model = key
        v = sum(accs[ba][key] for ba in bas)
        g = lambda f: v[FI[f]]   # noqa: E731
        nk, na = g("n_kept"), g("n_all")
        r = dict(trace=trace, S=S, lag_h=k, lead_bucket=BUCKET_OF_LAG[k], model=model, n_scored=int(na), n_dropped_zero_den=int(na - nk),
                 dropped_share=float((na - nk) / na),
                 regret_ew=g("reg_w") / g("w_kept"), regret_unw=g("reg_u") / nk, regret_ew_tiefix=g("reg2_w") / g("w_kept"), hit_ew_tiefix=g("hit2_w_kept") / g("w_kept"),
                 share_chose_run_now_tiefix=float(g("now2_n_kept") / nk), regret_ratio_of_sums=g("g_num") / g("g_den"),
                 spearman_ew=g("sp_w_kept") / g("w_kept"), spearman_unw=g("sp_u_kept") / nk,
                 spearman_defined_ew=(g("spv_w_kept") / g("spv_wsum_kept")) if g("spv_n_kept") > 0 else np.nan,
                 spearman_undefined_share=float(g("spnan_kept") / nk),
                 spearman_ew_all_jobs=g("sp_w_all") / g("w_all"),
                 hit_ew=g("hit_w_kept") / g("w_kept"), hit_unw=g("hit_u_kept") / nk, hit_ew_all_jobs=g("hit_w_all") / g("w_all"),
                 share_chose_run_now=float(g("now_n_kept") / nk), mae_window=g("mae_sum") / na)
        if model != "oracle":
            for lab, bk in (("mae_test_bucket", MAE_BUCKET_OF_LAG[k]), ("mae_test_1_96", None)):
                num = den = 0.0
                for ba in bas:
                    w = accs[ba][key][FI["n_all"]]
                    if bk:
                        m = mae_v[(ba, model, bk)]
                    else:
                        bs = ("1-6", "7-24", "25-48", "49-96")
                        tw = sum(mae_n[(ba, model, b)] for b in bs)
                        m = sum(mae_v[(ba, model, b)] * mae_n[(ba, model, b)] for b in bs) / tw
                    num += w * m
                    den += w
                r[lab] = num / den
        else:
            r["mae_test_bucket"] = r["mae_test_1_96"] = 0.0
        rows.append(r)
    tab = pd.DataFrame(rows)
    # Kendall tau between the MAE ordering and the regret ordering of the forecasters
    kt = []
    for (trace, S, k), g_ in tab.groupby(["trace", "S", "lag_h"]):
        f = g_[g_["model"] != "oracle"].set_index("model")
        for mname, mcol in (("mae_test_bucket", "mae_test_bucket"), ("mae_test_1_96", "mae_test_1_96"), ("mae_window", "mae_window")):
            for rname, rcol, sign in (("regret_ew", "regret_ew", 1), ("regret_ew_tiefix", "regret_ew_tiefix", 1), ("regret_ratio_of_sums", "regret_ratio_of_sums", 1), ("spearman_ew", "spearman_ew", -1),
                                      ("hit_ew", "hit_ew", -1)):
                x = f[mcol].to_numpy()
                y = sign * f[rcol].to_numpy()           # lower is better for both after the sign
                tau, p = kendalltau(x, y)
                eq = bool(np.array_equal(rankdata(x), rankdata(y)))
                ord_m = " < ".join(f.index[np.argsort(x, kind="stable")])
                ord_r = " < ".join(f.index[np.argsort(y, kind="stable")])
                rec = dict(trace=trace, S=S, lag_h=k, mae_measure=mname, decision_metric=rname, n_forecasters=len(f), tau=float(tau),
                           p_exact=float(p), same_ordering=eq, order_by_mae=ord_m, order_by_decision=ord_r)
                if mcol == "mae_test_bucket" and rname == "regret_ew":
                    a6 = g_.copy()
                    t6, _ = kendalltau(a6[mcol].to_numpy(), a6[rcol].to_numpy())
                    rec["tau_with_oracle"] = float(t6)
                kt.append(rec)
    return tab, pd.DataFrame(kt)


def ledger_rows(tab, kt, checks):
    rows = []
    for r in tab.itertuples(index=False):
        base = f"sens.f1.{r.trace}.S{r.S}.k{r.lag_h}.{r.model}"
        for f in ("n_scored", "n_dropped_zero_den", "dropped_share", "regret_ew", "regret_unw", "regret_ratio_of_sums", "spearman_ew",
                  "spearman_unw", "spearman_defined_ew", "regret_ew_tiefix", "hit_ew_tiefix", "share_chose_run_now_tiefix", "spearman_undefined_share", "hit_ew", "hit_unw", "hit_ew_all_jobs",
                  "share_chose_run_now", "mae_window", "mae_test_bucket", "mae_test_1_96"):
            rows.append((f"{base}.{f}", float(getattr(r, f))))
    for r in kt.itertuples(index=False):
        base = f"sens.f1.{r.trace}.S{r.S}.k{r.lag_h}.kendall.{r.mae_measure}.{r.decision_metric}"
        rows += [(base + ".tau", r.tau), (base + ".p_exact", r.p_exact), (base + ".same_ordering", float(r.same_ordering))]
        if hasattr(r, "tau_with_oracle") and not pd.isna(r.tau_with_oracle):
            rows.append((base + ".tau_with_oracle", r.tau_with_oracle))
    for k_, v_ in checks.items():
        rows.append((f"sens.f1.check.{k_}", float(v_)))
    return rows


def main():
    ap = X.std_parser(__doc__)
    args = ap.parse_args()
    ctx = C.Ctx("f1", args.smoke)
    X.verify_plans()
    C.sim.check_prereg()
    if C.md5_file(os.path.join(C.ROOT, "research", "P4_PLAN_REV3.md")) != PLAN_MD5:
        sys.exit("research/P4_PLAN_REV3.md changed after its md5 was written")
    X.dump_item_header(ctx, {"sim_seed": args.seed, "reps": args.reps, "n_jobs": args.n_jobs, "slacks": SLACKS, "lags": LAGS})
    ctx.log("P4_PLAN_REV3.md md5: " + PLAN_MD5)
    ctx.log(f"free RAM at start: {free_ram_gb():.2f} GB; workers {min(args.workers, 2)}")
    selftest()
    ctx.log("selftest passed")
    bas = C.eligible_bas(args.bas.split(",") if args.bas else None)
    traces = args.traces.split(",")
    mae_v, mae_n = tab_mae(os.path.join(C.ROOT, "tables", "secondary_forecast_mae.csv"))
    cfg = dict(seed=args.seed, reps=args.reps, n_jobs=args.n_jobs, slacks=SLACKS)
    offsets = sim.ba_offsets()
    accs = {ba: {} for ba in bas}
    checks_all = []
    from joblib import Parallel, delayed
    workers = min(args.workers, 2)
    t0 = time.time()
    for trace in traces:
        t1 = time.time()
        jobs = X.load_jobs_x(traces=[trace], log=ctx.log)
        out = Parallel(n_jobs=workers, verbose=0)(delayed(run_ba_f1)(ba, cfg, jobs, offsets) for ba in bas)
        for ba, acc, chk, rss in out:
            accs[ba].update(acc)
            checks_all += chk
            ctx.peak_workers_mb = max(ctx.peak_workers_mb, rss)
        ctx.log(f"{trace}: {len(bas)} BAs done in {(time.time() - t1) / 60:.1f} min; worker peak RSS {ctx.peak_workers_mb:.0f} MB; "
                f"free RAM {free_ram_gb():.2f} GB")
        del jobs
    ctx.log(f"simulation part finished in {(time.time() - t0) / 60:.1f} min")
    tab, kt = finalize(accs, bas, mae_v, mae_n, ctx)
    ck = pd.DataFrame(checks_all, columns=["trace", "ba", "rep", "S", "g_lgbm", "g_lgbm_frozen", "g_runnow", "g_runnow_frozen"])
    rel_l = (ck["g_lgbm"] - ck["g_lgbm_frozen"]).abs() / ck["g_lgbm_frozen"].abs()
    rel_n = (ck["g_runnow"] - ck["g_runnow_frozen"]).abs() / ck["g_runnow_frozen"].abs()
    orc = tab[tab["model"] == "oracle"]
    checks = {"oracle_max_abs_regret_ew": orc["regret_ew"].abs().max(), "oracle_min_hit_ew": orc["hit_ew"].min(),
              "oracle_min_hit_unw": orc["hit_unw"].min(), "lgbm_vs_frozen_max_rel_diff": rel_l.max(),
              "runnow_vs_frozen_max_rel_diff": rel_n.max(), "n_frozen_comparisons": len(ck),
              "plan_start_assert_jobs_per_set": ASSERT_N, "n_bas": len(bas)}
    assert checks["oracle_max_abs_regret_ew"] < 1e-3 and checks["oracle_min_hit_ew"] > 1 - 1e-9 and checks["oracle_min_hit_unw"] > 1 - 1e-12
    if len(ck) == 0:
        rel_l = rel_n = pd.Series([np.nan])
        checks["lgbm_vs_frozen_max_rel_diff"] = checks["runnow_vs_frozen_max_rel_diff"] = float("nan")
    ctx.log("checks: " + json.dumps({k: float(v) for k, v in checks.items()}))
    tab_path = os.path.join(ctx.tab, "f1_regret.csv")
    tab.to_csv(tab_path, index=False)
    kt.to_csv(os.path.join(ctx.tab, "f1_kendall.csv"), index=False)
    rows = ledger_rows(tab, kt, checks)
    led = pd.DataFrame(rows, columns=["key", "value"])
    led["source"] = led["key"].map(lambda k: "tables/f1_kendall.csv" if ".kendall." in k else
                                   ("results/sens_f1_results.json" if ".check." in k else "tables/f1_regret.csv"))
    if not args.smoke:
        for f in os.listdir(os.path.join(C.ROOT, "tables")):
            if f.startswith("ledger_") and f != "ledger_TEST_sens_f1.csv":
                other = pd.read_csv(os.path.join(C.ROOT, "tables", f), usecols=["key"])
                assert not set(other["key"]) & set(led["key"]), ("key collision with", f)
    led.to_csv(ctx.ledger_path(), index=False)
    with open(os.path.join(ctx.res, "sens_f1_results.json"), "w", encoding="utf-8") as fh:
        json.dump({"plan_md5": PLAN_MD5, "checks": {k: float(v) for k, v in checks.items()},
                   "regret": json.loads(tab.to_json(orient="records")), "kendall": json.loads(kt.to_json(orient="records"))}, fh, indent=1)
    # concise log of the primary results
    pr = tab[(tab["S"] == PRIMARY_S) & (tab["lag_h"] == 0)]
    for tr, g_ in pr.groupby("trace"):
        ctx.log(f"{tr} S12 k0 (n scored {int(g_['n_scored'].iloc[0])}, dropped {int(g_['n_dropped_zero_den'].iloc[0])}):\n" +
                g_[["model", "regret_ew", "spearman_ew", "hit_ew", "mae_test_bucket", "mae_window"]].round(4).to_string(index=False))
    kk = kt[(kt["S"] == PRIMARY_S) & (kt["lag_h"] == 0) & (kt["mae_measure"] == "mae_test_bucket") & (kt["decision_metric"] == "regret_ew")]
    ctx.log("Kendall tau (MAE 1-24 vs regret, S12, k0):\n" + kk[["trace", "tau", "p_exact", "same_ordering", "order_by_mae", "order_by_decision"]].to_string(index=False))
    ctx.log(f"ledger {ctx.ledger_path()} ({len(led)} rows); table {tab_path}")
    ctx.footer()
    if not args.smoke:
        open(ctx.done_path(), "w").write("done\n")


if __name__ == "__main__":
    main()
