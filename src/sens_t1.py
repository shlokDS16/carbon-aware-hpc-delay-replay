"""T1 threshold rule under data latency (research/P4_PLAN_REV3.md item T1, binding; md5 7dad2130dd211de0008e89b946d67ad3), post-freeze,
exploratory.  Imports the frozen machinery and changes none of it.

T1a  information lag of each rule, written to the ledger from the code (no run):
     threshold rule (sens_xcommon.threshold_starts): at decision time t it reads ci[floor(t) - 1] (the interval [floor(t)-1, floor(t))
     is the last COMPLETED hour) and q25b[floor(t)] = 25th percentile of ci[floor(t)-168 .. floor(t)-1].  Newest value index offset
     L = 1; its interval ended at floor(t), so the lag from the end of the newest hour to the decision is t - floor(t) in [0, 1) h.
     Arm D (lgbm|req) plans at arrival a with row floor(a) of the saved forecasts (sens_common.fc_window_lat, k = 0): the forecast
     issued at grid hour floor(a) uses C[<= issue index] (forecast.py: 'every feature for issue hour t uses C[<= t] only'), i.e. the
     interval ending at the issue time = interval floor(a) - 1.  Newest value index offset L = 1, lag a - floor(a) in [0, 1) h.
     With data latency k (fc_window_lat) the forecast row is floor(a) - k, so the newest value is ci[floor(a) - k - 1] (L = k + 1).
T1b  threshold arm at latency L in {1, 3, 6, 24, 48}: reads ci[floor(t) - L] and q25b built from ci[floor(t)-L-167 .. floor(t)-L]
     (the 168 values ending at the newest value, as at L = 1: q25b_L[h] = q25b[h - L + 1]); causality test as in
     sens_xcommon.threshold_causality_test, adapted to L.  Arms: runnow, thresh_L{L}, and D under the same latency.
     Plan wording 'L = 1 is the primary D; L = 3, 6 as in S2, L = 24, 48 as in S2b': D_L uses forecast-lag k = 0 for L = 1 and k = L
     for L in {3, 6, 24, 48} (arms D_k0, D_k3, D_k6, D_k24, D_k48; primary pairing, reproduces S2 / S2b).  Because the threshold at L
     reads one hour fresher data than the forecast at k = L (newest index floor - L versus floor - L - 1), the information-matched
     pairing k = L - 1 (D_k2, D_k5, D_k23, D_k47) is also run and reported as 'matched'.
     S = 12 h primary, also 6 and 24 h; all three traces; job sample, seed (20261111) and replicates (3 x 20000) of S2b; both
     weights.  Saving of thresh_L and D, and the paired difference thresh_L - D (calendar bootstraps: synchronised-week = primary,
     frozen per-BA independent weeks = secondary; seed 7 + S, B = 2000, 95 % percentile).
Usage: py src/sens_t1.py [--smoke --bas CISO,ERCO --n-jobs 2000 --reps 1 --B 50] [--traces PM100,FDATA,KIT_FH2] [--workers 2]
Outputs: results/sim_TEST_sens_t1/<trace>/<BA>.npz, results/analysis_TEST_sens_t1_<trace>_<w>.json, tables/ledger_TEST_sens_t1.csv
         (keys sens.t1.*), logs/sens_t1.log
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
import sens_rev3_common as R  # noqa: E402
X, C = R.X, R.C
sc, sim = C.sc, C.sim

LS = (1, 3, 6, 24, 48)
K_PRIMARY = {1: 0, 3: 3, 6: 6, 24: 24, 48: 48}      # plan wording: L = 1 primary D (k = 0); S2 k = 3, 6; S2b k = 24, 48
K_MATCHED = {1: 0, 3: 2, 6: 5, 24: 23, 48: 47}      # information-matched: newest forecast datum ci[floor(a) - k - 1] = ci[floor(a) - L]
KS = sorted(set(K_PRIMARY.values()) | set(K_MATCHED.values()))
ARMS = ["runnow"] + [f"thresh_L{L}" for L in LS] + [f"D_k{k}" for k in KS]
SLACKS = (6.0, 12.0, 24.0)
THRESH_WIN_H, THRESH_PCT, STEP = X.THRESH_WIN_H, X.THRESH_PCT, sc.STEP


def threshold_starts_L(ci, q25b, a, S, L):
    """threshold_starts with latency L: reads ci[floor(t) - L] and the 168-value 25th percentile ending at floor(t) - L
    (= q25b[floor(t) - L + 1], q25b[x] being the percentile of ci[x-168 .. x-1]).  L = 1 is identical to X.threshold_starts."""
    K = int(round(S / STEP))
    t = a[:, None] + STEP * np.arange(K + 1)[None, :]
    h = np.floor(t).astype(np.int64)
    assert h.min() >= THRESH_WIN_H + L + 1 and h.max() <= len(ci) - 1
    idx_obs = h - L
    q_idx = h - L + 1
    assert (idx_obs <= h - L).all() and (q_idx - 1 <= h - L).all(), "threshold rule read a value newer than the latency allows"
    cond = ci[idx_obs] < q25b[q_idx]
    first = np.where(cond.any(axis=1), cond.argmax(axis=1), K)
    return a + STEP * first


def causality_test_L(ci, a, S, L, n=40, seed=3):
    """Overwrite every ci value newer than the latency allows for the chosen start (index >= floor(s) - L + 1) with garbage and
    recompute that job's decision from the corrupted series; it must not change."""
    rng = np.random.default_rng(seed)
    s_all = threshold_starts_L(ci, X.trailing_q25(ci), a, S, L)
    for j in rng.choice(len(a), size=min(n, len(a)), replace=False):
        bad = ci.copy()
        k0 = int(np.floor(s_all[j])) - L + 1
        bad[k0:] = rng.uniform(0, 1500, len(bad) - k0)
        s_j = threshold_starts_L(bad, X.trailing_q25(bad), a[j:j + 1], S, L)[0]
        assert s_j == s_all[j], ("threshold decision depends on data newer than L", L, j, s_j, s_all[j])
    return True


def run_ba_t1(ba, cfg, jobs_by_trace, offsets):
    """Same RNG use and alignment as sens_xcommon.run_ba_x / sens_common.run_ba_generic (choice, then place_jobs)."""
    origin, ci, usable, _ = sim.load_ba(ba, "")
    cum_ci = sc.cum_hours(ci)
    off = offsets[ba]
    first_k, fc = sim.load_fc("data/derived/forecasts", "lgbm", ba, origin)
    q25b = X.trailing_q25(ci)
    for trace, jobs in jobs_by_trace.items():
        res = {}
        for rep in range(cfg["reps"]):
            rng = np.random.default_rng([cfg["seed"], rep, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
            nj = len(jobs["r_act_h"])
            idx = np.sort(rng.choice(nj, size=min(cfg["n_jobs"], nj), replace=False))
            J = {k: np.asarray(v[idx]) for k, v in jobs.items()}
            a, ok = sim.place_jobs(J, C.PERIOD, origin, off, rng, usable)
            J, a = {k: v[ok] for k, v in J.items()}, a[ok]
            r_act, p_kw = J["r_act_h"], J["power_kw"]
            day = np.floor(a / 24.0).astype(np.int64)
            lcls = np.searchsorted(sim.LEN_EDGES, r_act, side="right") - 1
            for S in cfg["slacks"]:
                slack = np.full(len(a), S)
                st = {"runnow": a}
                for L in LS:
                    st[f"thresh_L{L}"] = threshold_starts_L(ci, q25b, a, S, L)
                for k in KS:
                    sg = C.fc_window_lat(first_k, fc, a, k)
                    st[f"D_k{k}"] = sc.plan_start(sg, a, J["r_req_h"], slack)
                    del sg
                e_w = np.stack([p_kw * sc.realised(cum_ci, ci, st[x], r_act) for x in ARMS])
                e_u = np.stack([sc.realised(cum_ci, ci, st[x], r_act) / r_act for x in ARMS])
                delay = np.stack([st[x] - a for x in ARMS])
                res[(rep, S)] = {"day": day, "lcls": lcls, "e_w": e_w.astype("float32"), "e_u": e_u.astype("float32"),
                                 "delay": delay.astype("float32"), "energy_kwh": (p_kw * r_act).astype("float32")}
        d = os.path.join(cfg["outdir"], trace)
        os.makedirs(d, exist_ok=True)
        flat = {}
        for kk, v in C.aggregate_arms(res, len(ARMS)).items():
            for k2, vv in v.items():
                flat[f"{kk}__{k2}"] = vv
        np.savez_compressed(os.path.join(d, f"{ba}.npz"), arms=np.array(ARMS), **flat)
        del res
    return ba, C.peak_rss_mb()


def contrasts_for():
    c = {}
    for L in LS:
        c[f"thresh_L{L}_minus_D_primary"] = ([f"thresh_L{L}"], [f"D_k{K_PRIMARY[L]}"])
        c[f"thresh_L{L}_minus_D_matched"] = ([f"thresh_L{L}"], [f"D_k{K_MATCHED[L]}"])
    return c


def t1a_rows(ctx, jobs):
    """T1a: information lags from the code (constants) plus the mean arrival fraction a - floor(a) per trace (= mean lag from the
    end of the newest completed hour to the planning decision at arrival, for both rules; the whole-hour BA offsets leave the
    fractional part of the local submit hour unchanged)."""
    rows = [("sens.t1.a.thresh.newest_index_offset_L", 1), ("sens.t1.a.D.newest_index_offset_L", 1),
            ("sens.t1.a.thresh.lag_end_of_newest_hour_min_h", 0.0), ("sens.t1.a.D.lag_end_of_newest_hour_min_h", 0.0),
            ("sens.t1.a.thresh.lag_end_of_newest_hour_max_h_exclusive", 1.0), ("sens.t1.a.D.lag_end_of_newest_hour_max_h_exclusive", 1.0),
            ("sens.t1.a.thresh.lag_mid_of_newest_hour_min_h", 0.5), ("sens.t1.a.D.lag_mid_of_newest_hour_min_h", 0.5),
            ("sens.t1.a.D_with_k.newest_index_offset_L_equals_k_plus", 1),
            ("sens.t1.a.thresh.window_h", THRESH_WIN_H), ("sens.t1.a.thresh.percentile", THRESH_PCT)]
    for t, j in jobs.items():
        fr = j["submit_local_hour"] - np.floor(j["submit_local_hour"])
        m = float(np.mean(fr))
        rows += [(f"sens.t1.a.{t}.mean_arrival_fraction_h", m), (f"sens.t1.a.{t}.thresh.mean_lag_at_arrival_h", m),
                 (f"sens.t1.a.{t}.D.mean_lag_at_arrival_h", m),
                 (f"sens.t1.a.{t}.thresh.mean_lag_over_decision_grid_h", float(np.mean(np.mod(
                     fr[:, None] + STEP * np.arange(0, 49)[None, :], 1.0))))]
    ctx.log("T1a lags: threshold reads ci[floor(t)-1] (L=1); D reads the forecast issued at floor(a) from data through interval floor(a)-1 (L=1); "
            "lag from the end of the newest hour to the decision = t - floor(t) in [0,1) h; mean at arrival " +
            ", ".join(f"{t} {np.mean(j['submit_local_hour'] - np.floor(j['submit_local_hour'])):.3f} h" for t, j in jobs.items()))
    return rows


def concern3_rows(ctx):
    """Concern 3 check (no run of the simulator): why no filtered PM100 COMPLETED job runs longer than 24 h, and that F-DATA has no
    TIMEOUT state and KIT FH2 cannot identify timeouts.  Reads data/derived/jobs_<trace>.parquet and the raw PM100 job table,
    the raw F-DATA exit-state column and the raw KIT SWF status field; prep_jobs.py applies no runtime filter and sim.MAX_REQ_H = 72 h
    (r_req filter) does not bind for PM100 because every PM100 time_limit is at most 1440 min."""
    import glob
    import gzip
    import pyarrow.parquet as pq
    rows = []
    pm = pd.read_parquet(os.path.join(C.ROOT, "data", "derived", "jobs_PM100.parquet"), columns=["state", "r_act_h", "r_req_h"])
    c = pm[pm["state"] == "COMPLETED"]
    f = c[(c["r_act_h"] >= 1 / 60) & (c["r_req_h"] <= sim.MAX_REQ_H) & (c["r_req_h"] > 0)]
    t = pm[pm["state"] == "TIMEOUT"]
    raw = pq.read_table(os.path.join(C.ROOT, "data", "raw", "pm100", "job_table.parquet"), columns=["time_limit", "partition", "qos"]).to_pandas()
    rows += [("sens.t1.check.pm100_raw_rows", len(raw)), ("sens.t1.check.pm100_raw_max_time_limit_h", float(raw["time_limit"].max() / 60.0)),
             ("sens.t1.check.pm100_raw_n_time_limit_gt_24h", int((raw["time_limit"] > 1440).sum())),
             ("sens.t1.check.pm100_n_partition_codes", int(raw["partition"].nunique())), ("sens.t1.check.pm100_n_qos_codes", int(raw["qos"].nunique())),
             ("sens.t1.check.pm100_completed_n", len(c)), ("sens.t1.check.pm100_completed_n_after_sim_filter", len(f)),
             ("sens.t1.check.pm100_completed_share_time_limit_24h", float(np.isclose(c["r_req_h"], 24.0).mean())),
             ("sens.t1.check.pm100_completed_max_runtime_h", float(c["r_act_h"].max())),
             ("sens.t1.check.pm100_completed_n_runtime_gt_24h", int((c["r_act_h"] > 24).sum())),
             ("sens.t1.check.pm100_filtered_completed_max_runtime_h", float(f["r_act_h"].max())),
             ("sens.t1.check.pm100_filtered_completed_n_runtime_gt_24h", int((f["r_act_h"] > 24).sum())),
             ("sens.t1.check.pm100_sim_filter_max_req_h", sim.MAX_REQ_H),
             ("sens.t1.check.pm100_timeout_n", len(t)), ("sens.t1.check.pm100_timeout_n_runtime_gt_24h", int((t["r_act_h"] > 24).sum())),
             ("sens.t1.check.pm100_timeout_max_runtime_h", float(t["r_act_h"].max()))]
    fs = sorted(glob.glob(os.path.join(C.ROOT, "data", "raw", "fdata", "2?_??.parquet")))
    cnt = {}
    for fn in fs:
        s = pq.read_table(fn, columns=["exit state"]).to_pandas()["exit state"].astype(str).str.upper()
        for k, v in s.value_counts().items():
            cnt[k] = cnt.get(k, 0) + int(v)
    rows += [("sens.t1.check.fdata_raw_n_distinct_exit_states", len(cnt)), ("sens.t1.check.fdata_raw_n_timeout", cnt.get("TIMEOUT", 0)),
             ("sens.t1.check.fdata_raw_n_completed", cnt.get("COMPLETED", 0)), ("sens.t1.check.fdata_raw_n_failed", cnt.get("FAILED", 0))]
    st = []
    with gzip.open(os.path.join(C.ROOT, "data", "raw", "kit_fh2", "KIT-FH2-2016-1.swf.gz"), "rt", encoding="latin-1") as fh:
        for line in fh:
            if not line.startswith(";"):
                q = line.split()
                if len(q) >= 15:
                    st.append(int(float(q[10])))
    sv = pd.Series(st).value_counts()
    rows += [("sens.t1.check.kit_raw_rows", len(st)), ("sens.t1.check.kit_raw_n_distinct_status_codes", len(sv)),
             ("sens.t1.check.kit_raw_n_status_1_completed", int(sv.get(1, 0)))]
    ctx.log("concern 3 check: " + "; ".join(f"{k.split('check.')[1]}={v:.4g}" if isinstance(v, float) else f"{k.split('check.')[1]}={v}" for k, v in rows))
    return rows


def main():
    ap = X.std_parser(__doc__)
    ap.add_argument("--skip-sim", action="store_true", help="re-analyse existing simulation results")
    args = ap.parse_args()
    ctx = C.Ctx("t1", args.smoke)
    ctx.sid_script = "sens_t1.py"
    plan_md5 = R.verify_all()
    C.sim.check_prereg()
    X.dump_item_header(ctx, {"sim_seed": args.seed, "analysis_seed": 7, "B": args.B, "reps": args.reps, "n_jobs": args.n_jobs,
                             "slacks": list(SLACKS), "LS": list(LS), "KS": KS})
    ctx.log("P4_PLAN_REV3.md md5: " + plan_md5)
    traces = args.traces.split(",")
    bas = C.eligible_bas(args.bas.split(",") if args.bas else None)
    jobs = C.load_jobs("COMPLETED", traces)
    rows = t1a_rows(ctx, jobs) + concern3_rows(ctx)
    # causality test of the latency-L threshold rule on a sample of one BA (same pattern as sens_arms.causality_check)
    offsets = sim.ba_offsets()
    origin, ci, usable, _ = sim.load_ba(bas[0], "")
    t0_ = traces[0]
    rng = np.random.default_rng(5)
    nj = len(jobs[t0_]["r_act_h"])
    idx = np.sort(rng.choice(nj, size=min(3000, nj), replace=False))
    Jc = {k: np.asarray(v[idx]) for k, v in jobs[t0_].items()}
    a_c, ok_c = sim.place_jobs(Jc, C.PERIOD, origin, offsets[bas[0]], rng, usable)
    a_c = a_c[ok_c]
    for L in LS:
        causality_test_L(ci, a_c, 12.0, L)
    s1 = threshold_starts_L(ci, X.trailing_q25(ci), a_c, 12.0, 1)
    s1x = X.threshold_starts(ci, X.trailing_q25(ci), a_c, 12.0)
    assert np.array_equal(s1, s1x), "L = 1 differs from the frozen threshold rule"
    ctx.log(f"threshold causality tests passed for L in {LS} ({bas[0]}, {t0_}, {len(a_c)} jobs); L = 1 identical to xcommon.threshold_starts")
    rows.append(("sens.t1.causality_test_passed_all_L", 1))
    outdir = ctx.simdir()
    if not args.skip_sim:
        cfg = dict(reps=args.reps, seed=args.seed, n_jobs=args.n_jobs, slacks=SLACKS, outdir=outdir)
        from joblib import Parallel, delayed
        t0 = time.time()
        out = Parallel(n_jobs=min(args.workers, 2), verbose=0)(delayed(run_ba_t1)(ba, cfg, jobs, offsets) for ba in bas)
        ctx.peak_workers_mb = max(p for _, p in out)
        ctx.log(f"simulated {len(bas)} BAs x {len(traces)} traces x {args.reps} reps, arms {len(ARMS)}, slacks {SLACKS}, in "
                f"{time.time() - t0:.0f} s; worker peak RSS {ctx.peak_workers_mb:.0f} MB")
    del jobs
    con = contrasts_for()
    res_all = {}
    for trace in traces:
        for w in ("w", "u"):
            arms, data = R.load_acc(outdir, trace, w)
            assert arms == ARMS
            for S in SLACKS:
                o = R.analyse_stack([("", arms, data)], int(S), con, B=args.B, seed=7)
                res_all[(trace, w, int(S))] = o
                rows += [(f"sens.t1.{trace}.{w}.n_ba", o["n_ba"])] if S == SLACKS[0] else []
                rows += R.ledger_from(o, f"sens.t1.{trace}.{w}.S{int(S)}.")
                if w == "w":
                    sv = o["savings"]
                    ctx.log(f"T1 {trace} w S{int(S)}: " + "; ".join(
                        f"L{L}: thresh {100 * sv[f'thresh_L{L}']['est']:.2f} D(k{K_PRIMARY[L]}) {100 * sv[f'D_k{K_PRIMARY[L]}']['est']:.2f} "
                        f"diff {100 * o['contrasts'][f'thresh_L{L}_minus_D_primary']['est']:+.2f}" for L in LS))
            with open(ctx.analysis_path(trace, w), "w", encoding="utf-8") as f:
                json.dump({str(k[2]): v for k, v in res_all.items() if k[0] == trace and k[1] == w}, f, indent=1)
        md = {S: X.mean_delay(outdir, trace, int(S)) for S in SLACKS}
        for S in SLACKS:
            rows += [(f"sens.t1.{trace}.w.S{int(S)}.meandelay_h.{a}", v) for a, v in md[S].items()]
    # reproduction checks against the earlier ledgers (full run only: same sample, seed, replicates)
    rd = dict(rows)
    if not args.smoke and not args.bas:
        chk = []
        for t in traces:
            for w in ("w", "u"):
                m1 = {f"sens.t1.{t}.{w}.S12.saving.thresh_L1.est": f"sens.arms.{t}.{w}.S12.saving.thresh",
                      f"sens.t1.{t}.{w}.S12.saving.D_k0.est": f"sens.arms.{t}.{w}.S12.saving.lgbm|req"}
                m2 = {f"sens.t1.{t}.{w}.S12.saving.D_k0.est": f"TEST.{t}.{w}.S12.saving.lgbm|req"}
                m3 = {f"sens.t1.{t}.{w}.S12.saving.D_k{k}.est": f"sens.s2.{t}.{w}.S12.k{k}.saving.lgbm|req" for k in (3, 6)}
                m4 = {f"sens.t1.{t}.{w}.S12.saving.D_k{k}.est": f"sens.s2b.{t}.{w}.S12.k{k}.saving.lgbm|req" for k in (24, 48)}
                for ref, m in (("ledger_TEST_sens_arms.csv", m1), ("ledger_TEST.csv", m2), ("ledger_TEST_sens_s2.csv", m3),
                               ("ledger_TEST_sens_s2b.csv", m4)):
                    n, mx, bad = R.compare_ledger(rd, ref, m)
                    chk.append((ref, t, w, n, mx, bad))
                    ctx.log(f"reproduction check {ref} {t} {w}: {n} values, max abs diff {mx:.2e}, failures {bad}")
        tot_n = sum(c[3] for c in chk)
        tot_mx = max(c[4] for c in chk)
        nbad = sum(len(c[5]) for c in chk)
        rows += [("sens.t1.check.reproduction_n_values", tot_n), ("sens.t1.check.reproduction_max_abs_diff", tot_mx),
                 ("sens.t1.check.reproduction_n_failures", nbad)]
    R.write_ledger_new(ctx, rows, "sens.t1.")
    ctx.log("ledger " + ctx.ledger_path())
    ctx.footer()
    if not args.smoke:
        open(ctx.done_path(), "w").write("done\n")


if __name__ == "__main__":
    main()
