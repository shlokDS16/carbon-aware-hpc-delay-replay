"""P1 placement (research/P4_PLAN_REV3.md item P1, binding; md5 7dad2130dd211de0008e89b946d67ad3), post-freeze, exploratory.
Imports the frozen machinery (simcore, simulate, analyze, sens_xcommon) and changes none of it.

P1a  Extends the shift check of src/sens_arms.py --item shift (PM100, arrivals shifted by whole hours of clock, z0 = frozen
     placement) to shifts of -12, -6, +6, +12 h (labels m12, m6, p6, p12; z0 and the existing +-3 h are in sens_arms), same arms
     (runnow, oracle|act, lgbm|act, lgbm|req, lgbm|pred), contrasts (H2 = lgbm|act - lgbm|req, H3 = lgbm|pred - lgbm|req, D saving =
     lgbm|req, oracle|act saving) and all four slacks (2, 6, 12, 24 h), energy-weighted and unweighted.  Shift rule as in
     sens_xcommon.run_ba_x: a = a + shift, jobs whose 98 h window leaves the usable span are dropped (weekday rolls with the clock).

P1b  Local-time placement with daylight saving.
     FROZEN placement (simulate.place_jobs): each job keeps its submit_local_dow and submit_local_hour (the wall clock at the trace
     site, taken in the site's own zone with the site's DST by prep_jobs.py: Europe/Rome, Asia/Tokyo, Europe/Berlin) and gets a random
     week w of the TEST period.  That wall-clock time is read as a time in the BA's FIXED STANDARD offset (tables/ba_utc_offset.csv:
     January mode of EIA's local-minus-UTC), a = (Monday-of-week-w-00:00 + dow + hour - standard_offset) - origin.  The BA's clock
     therefore never changes with daylight saving: in the US DST months (about 8 March to 1 November) the job lands one hour later
     on the BA's real wall clock than the site wall-clock hour says.
     P1b placement ('loc'): same week draw w (same RNG consumption, same job sample), same naive local timestamp (same weeks,
     weekday and wall-clock hour), but the timestamp is interpreted in the BA's own IANA zone with US daylight saving
     (zoneinfo; zone per BA from tables/ba_iana_zone.csv, built here from the EIA-930 'Local Time at End of Hour' column, the
     standard offset of tables/ba_utc_offset.csv and a fixed rule for the BAs whose EIA column carries no DST), so in DST months the
     job starts one hour EARLIER in UTC than in the frozen placement (a_loc - a_frozen is 0 or -1 h).  Wall-clock times that do not
     exist (spring forward) are read on the standard clock (same instant as the frozen placement, minutes kept), repeated ones (fall back) are taken as the first (DST) occurrence;
     their counts are written to the ledger.  Arms, contrasts, weights and sample as P1a; all three traces, S = 12 h, and the
     difference from the frozen placement (paired on the same resampled weeks: the two placements are stacked on one common day axis).

Intervals: 95 % percentile; primary = synchronised-week calendar bootstrap (posthoc_inference.sync_boot, seed 7 + S, B = 2000),
secondary = frozen per-BA independent week bootstrap (same seed).  Because variants are stacked on a common day axis, the 'fixed'
intervals of z0 can differ marginally from the standalone intervals in ledger_TEST_sens_shift.csv; the point estimates are exact.
Usage: py src/sens_p1.py [--smoke --bas CISO,ERCO --n-jobs 2000 --reps 1 --B 50] [--workers 2] [--skip-sim]
Outputs: results/sim_TEST_sens_p1/<variant>/<trace>/<BA>.npz, results/analysis_TEST_sens_p1_<trace>_<w>.json, tables/ba_iana_zone.csv,
         tables/ledger_TEST_sens_p1.csv (keys sens.p1.a.* and sens.p1.b.*), logs/sens_p1.log
"""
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

ARMS = ["runnow", "oracle|act", "lgbm|act", "lgbm|req", "lgbm|pred"]
SLACKS_ALL = (2.0, 6.0, 12.0, 24.0)
VAR_A = {"m12": -12.0, "m6": -6.0, "z0": 0.0, "p6": 6.0, "p12": 12.0}
ARIZONA = {"AZPS", "DEAA", "SRP", "TEPC", "WALC"}              # Arizona: no daylight saving (EIA local column agrees: fixed -7)
STD_ZONE = {-5.0: "America/New_York", -6.0: "America/Chicago", -7.0: "America/Denver", -8.0: "America/Los_Angeles"}
DST_ZONES = ["America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles"]


# ------------------------------------------------------------------------------------------ zones
def build_zone_table(bas, log=print):
    """Per BA: IANA zone with US DST.  Basis 1 'eia_local_dst': the EIA-930 local-time column (2025-07 to 2026-06) equals
    UTC converted to one of the four US DST zones in every hour (verified).  Basis 2 'arizona_no_dst' (fixed list).  Basis 3
    'judgement_std_offset': the EIA column has no DST although the BA's territory observes it (fixed offset all year); the zone is
    the DST zone with the BA's standard offset from tables/ba_utc_offset.csv.  Writes tables/ba_iana_zone.csv."""
    from zoneinfo import ZoneInfo
    R_ = os.path.join(C.ROOT, "data", "raw", "eia930")
    cols = ["Balancing Authority", "Local Time at End of Hour", "UTC Time at End of Hour"]
    d = pd.concat([pd.read_csv(os.path.join(R_, f), usecols=cols) for f in
                   ("EIA930_BALANCE_2025_Jul_Dec.csv", "EIA930_BALANCE_2026_Jan_Jun.csv")], ignore_index=True)
    d = d[d["Balancing Authority"].isin(bas)]
    loc = pd.to_datetime(d["Local Time at End of Hour"], format="%m/%d/%Y %I:%M:%S %p")
    utc = pd.to_datetime(d["UTC Time at End of Hour"], format="%m/%d/%Y %I:%M:%S %p")
    off = sim.ba_offsets()
    rows, undetermined = [], []
    for ba in bas:
        m = (d["Balancing Authority"] == ba).to_numpy()
        if not m.any():
            undetermined.append((ba, "no rows in the EIA-930 files for 2025-07..2026-06"))
            continue
        u, l = utc[m], loc[m]
        match = [z for z in DST_ZONES if (u.dt.tz_localize("UTC").dt.tz_convert(ZoneInfo(z)).dt.tz_localize(None) == l).all()]
        n_off = int(((l - u).dt.total_seconds() / 3600).round().nunique())
        if match and n_off == 2:
            zone, basis = match[0], "eia_local_dst"
        elif ba in ARIZONA:
            zone, basis = "America/Phoenix", "arizona_no_dst"
        elif off[ba] in STD_ZONE:
            zone, basis = STD_ZONE[off[ba]], "judgement_std_offset"
        else:
            undetermined.append((ba, f"offset {off[ba]}"))
            continue
        jan = ZoneInfo(zone).utcoffset(pd.Timestamp("2026-01-15 12:00").to_pydatetime()).total_seconds() / 3600
        assert jan == off[ba], (ba, zone, jan, off[ba])             # standard offset of the zone equals ba_utc_offset.csv
        rows.append((ba, off[ba], zone, basis, n_off))
    tab = pd.DataFrame(rows, columns=["ba", "offset_h_std", "iana_zone", "basis", "n_distinct_offsets_eia_column"])
    tab.to_csv(os.path.join(C.ROOT, "tables", "ba_iana_zone.csv"), index=False)
    log("BA zones: " + json.dumps(tab["basis"].value_counts().to_dict()) + "; judgement BAs: " +
        ",".join(tab[tab["basis"] == "judgement_std_offset"]["ba"]) + "; arizona: " + ",".join(tab[tab["basis"] == "arizona_no_dst"]["ba"]) +
        "; undetermined: " + json.dumps(undetermined))
    return tab, undetermined


# ------------------------------------------------------------------------------------------ placement
def place_jobs_local(jobs, origin, offset, rng, usable, zone):
    """Copy of simulate.place_jobs (same RNG draw, same weeks) with the naive local wall-clock timestamp interpreted in `zone`
    (US DST) instead of the fixed standard offset.  Returns a, ok, n_ambiguous, n_nonexistent."""
    p0 = pd.Timestamp(sim.PERIODS["TEST"][0], tz="UTC")
    p1 = pd.Timestamp(sim.PERIODS["TEST"][1], tz="UTC") - pd.Timedelta(hours=sim.MARGIN_H)
    first_local = (p0 + pd.Timedelta(hours=offset)).normalize()
    first_monday = first_local + pd.Timedelta(days=(7 - first_local.weekday()) % 7)
    n_weeks = int(((p1 + pd.Timedelta(hours=offset)) - first_monday) / pd.Timedelta(days=7)) - 1
    w = rng.integers(0, n_weeks, len(jobs["r_act_h"]))
    local = first_monday + pd.to_timedelta(w * 7 + jobs["submit_local_dow"], unit="D") \
        + pd.to_timedelta(jobs["submit_local_hour"], unit="h")
    naive = pd.DatetimeIndex(local).tz_localize(None)
    n = len(naive)
    dst = naive.tz_localize(zone, ambiguous=np.ones(n, bool), nonexistent="shift_forward")
    std = naive.tz_localize(zone, ambiguous=np.zeros(n, bool), nonexistent="shift_forward")
    n_amb = int((dst != std).sum())
    n_non = int(naive.tz_localize(zone, ambiguous=np.ones(n, bool), nonexistent="NaT").isna().sum())
    utc = dst.tz_convert("UTC")
    miss = naive.tz_localize(zone, ambiguous=np.ones(n, bool), nonexistent="NaT").isna()
    if miss.any():                                     # spring-forward gap: read the wall time on the standard clock (keeps the minutes)
        utc = utc.where(~miss, naive.tz_localize("UTC") - pd.Timedelta(hours=offset))
    a = np.asarray((utc - origin) / pd.Timedelta(hours=1), dtype="float64")
    hour_idx = np.floor(a).astype(np.int64)
    bad = np.concatenate([[0], np.cumsum(~usable)])
    lo = np.clip(hour_idx, 0, len(usable))
    hi = np.clip(hour_idx + sc.HP, 0, len(usable))
    ok = (hour_idx >= 0) & (hour_idx + sc.HP <= len(usable)) & (bad[hi] - bad[lo] == 0)
    return a, ok, n_amb, n_non


def run_ba_p1(ba, cfg, jobs_by_trace, offsets, zone):
    """RNG use identical to sens_xcommon.run_ba_x (choice, then the placement draw) for every variant."""
    origin, ci, usable, _ = sim.load_ba(ba, "")
    cum_ci = sc.cum_hours(ci)
    off = offsets[ba]
    first_k, fc = sim.load_fc("data/derived/forecasts", "lgbm", ba, origin)
    stats = {}
    for trace, jobs in jobs_by_trace.items():
        for label, spec in cfg["variants"].items():
            res = {}
            for rep in range(cfg["reps"]):
                rng = np.random.default_rng([cfg["seed"], rep, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
                nj = len(jobs["r_act_h"])
                idx = np.sort(rng.choice(nj, size=min(cfg["n_jobs"], nj), replace=False))
                J = {k: np.asarray(v[idx]) for k, v in jobs.items()}
                if spec.get("local"):
                    a, ok, n_amb, n_non = place_jobs_local(J, origin, off, rng, usable, zone)
                    rng0 = np.random.default_rng([cfg["seed"], rep, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
                    rng0.choice(nj, size=min(cfg["n_jobs"], nj), replace=False)
                    a0, ok0 = sim.place_jobs(J, C.PERIOD, origin, off, rng0, usable)
                    d = a - a0
                    assert set(np.unique(np.round(d[ok & ok0], 6))) <= {0.0, -1.0}, "local placement differs from frozen by more than DST"
                    st = stats.setdefault(trace, {"n": 0, "n_dst": 0, "n_amb": 0, "n_non": 0, "n_ok_diff": 0})
                    st["n"] += int((ok & ok0).sum())
                    st["n_dst"] += int(((np.round(d, 6) == -1.0) & ok & ok0).sum())
                    st["n_amb"] += n_amb
                    st["n_non"] += n_non
                    st["n_ok_diff"] += int((ok != ok0).sum())
                else:
                    a, ok = sim.place_jobs(J, C.PERIOD, origin, off, rng, usable)
                J, a = {k: v[ok] for k, v in J.items()}, a[ok]
                if spec.get("shift"):
                    a = a + spec["shift"]
                    ok2 = X.window_ok(a, usable)
                    J, a = {k: v[ok2] for k, v in J.items()}, a[ok2]
                r_act, p_kw = J["r_act_h"], J["power_kw"]
                day = np.floor(a / 24.0).astype(np.int64)
                lcls = np.searchsorted(sim.LEN_EDGES, r_act, side="right") - 1
                sig_or = sc.window_signal_actual(ci, a)
                sg = C.fc_window_lat(first_k, fc, a, 0)
                for S in cfg["slacks"]:
                    slack = np.full(len(a), S)
                    st_ = {"runnow": a,
                           "oracle|act": sc.plan_start(sig_or, a, r_act, slack),
                           "lgbm|act": sc.plan_start(sg, a, r_act, slack),
                           "lgbm|req": sc.plan_start(sg, a, J["r_req_h"], slack),
                           "lgbm|pred": sc.plan_start(sg, a, J["r_pred_h"], slack)}
                    e_w = np.stack([p_kw * sc.realised(cum_ci, ci, st_[x], r_act) for x in ARMS])
                    e_u = np.stack([sc.realised(cum_ci, ci, st_[x], r_act) / r_act for x in ARMS])
                    delay = np.stack([st_[x] - a for x in ARMS])
                    res[(rep, S)] = {"day": day, "lcls": lcls, "e_w": e_w.astype("float32"), "e_u": e_u.astype("float32"),
                                     "delay": delay.astype("float32"), "energy_kwh": (p_kw * r_act).astype("float32")}
            dd = os.path.join(cfg["outdir"], label, trace)
            os.makedirs(dd, exist_ok=True)
            flat = {}
            for kk, v in C.aggregate_arms(res, len(ARMS)).items():
                for k2, vv in v.items():
                    flat[f"{kk}__{k2}"] = vv
            np.savez_compressed(os.path.join(dd, f"{ba}.npz"), arms=np.array(ARMS), **flat)
            del res
    return ba, C.peak_rss_mb(), stats


def simulate(ctx, args, jobs, bas, zones, variants, slacks, tag):
    from joblib import Parallel, delayed
    cfg = dict(reps=args.reps, seed=args.seed, n_jobs=args.n_jobs, slacks=tuple(slacks), variants=variants, outdir=ctx.simdir())
    offsets = sim.ba_offsets()
    t0 = time.time()
    out = Parallel(n_jobs=min(args.workers, 2), verbose=0)(delayed(run_ba_p1)(ba, cfg, jobs, offsets, zones.get(ba)) for ba in bas)
    ctx.peak_workers_mb = max(ctx.peak_workers_mb, max(p for _, p, _ in out))
    agg = {}
    for _, _, st in out:
        for t, s in st.items():
            a = agg.setdefault(t, dict.fromkeys(s, 0))
            for k, v in s.items():
                a[k] += v
    ctx.log(f"{tag}: simulated {len(bas)} BAs x {list(jobs)} x variants {list(variants)} x {args.reps} reps, slacks {slacks}, in "
            f"{time.time() - t0:.0f} s; worker peak RSS {ctx.peak_workers_mb:.0f} MB")
    return agg


def shift_contrasts(labels, ref="z0"):
    c = {}
    for lab in labels:
        c[f"{lab}.H2_penalty"] = ([f"{lab}/lgbm|act"], [f"{lab}/lgbm|req"])
        c[f"{lab}.H3_recovery"] = ([f"{lab}/lgbm|pred"], [f"{lab}/lgbm|req"])
        if lab != ref:
            for arm in ARMS[1:]:
                c[f"diff_{lab}_minus_{ref}.{arm}"] = ([f"{lab}/{arm}"], [f"{ref}/{arm}"])
            c[f"diff_{lab}_minus_{ref}.H2_penalty"] = ([f"{lab}/lgbm|act", f"{ref}/lgbm|req"], [f"{lab}/lgbm|req", f"{ref}/lgbm|act"])
            c[f"diff_{lab}_minus_{ref}.H3_recovery"] = ([f"{lab}/lgbm|pred", f"{ref}/lgbm|req"], [f"{lab}/lgbm|req", f"{ref}/lgbm|pred"])
    return c


def analyse_parts(ctx, simdir, trace, w, S, labels, B, ref="z0"):
    parts = []
    for lab in labels:
        arms, data = R.load_acc(os.path.join(simdir, lab), trace, w)
        assert arms == ARMS
        parts.append((lab, arms, data))
    return R.analyse_stack(parts, int(S), shift_contrasts(labels, ref), B=B, seed=7)


def main():
    ap = X.std_parser(__doc__)
    ap.add_argument("--skip-sim", action="store_true", help="re-analyse existing simulation results")
    args = ap.parse_args()
    ctx = C.Ctx("p1", args.smoke)
    ctx.sid_script = "sens_p1.py"
    plan_md5 = R.verify_all()
    C.sim.check_prereg()
    X.dump_item_header(ctx, {"sim_seed": args.seed, "analysis_seed": 7, "B": args.B, "reps": args.reps, "n_jobs": args.n_jobs})
    ctx.log("P4_PLAN_REV3.md md5: " + plan_md5)
    bas = C.eligible_bas(args.bas.split(",") if args.bas else None)
    traces = args.traces.split(",")
    rows = []
    # zones (full eligible list, also in smoke: cheap)
    tab, undet = build_zone_table(C.eligible_bas(None), ctx.log)
    zones = dict(zip(tab["ba"], tab["iana_zone"]))
    rows += [(f"sens.p1.b.zone.n_bas_{b}", int((tab["basis"] == b).sum())) for b in ("eia_local_dst", "arizona_no_dst", "judgement_std_offset")]
    rows += [("sens.p1.b.zone.n_bas_undetermined", len(undet)), ("sens.p1.b.zone.n_bas_total", len(C.eligible_bas(None)))]
    miss = [b for b in bas if b not in zones]
    if miss:
        ctx.log(f"BAs without a determinable zone, excluded from the 'loc' placement (and from P1b): {miss}")
        sys.exit("zone undetermined for " + str(miss))
    jobs = C.load_jobs("COMPLETED", traces)
    labelsA = list(VAR_A) + ["loc"]
    stats = {}
    if not args.skip_sim:
        varA = {k: {"shift": v} for k, v in VAR_A.items()}
        varA["loc"] = {"local": True}
        if "PM100" in jobs:
            stats.update(simulate(ctx, args, {"PM100": jobs["PM100"]}, bas, zones, varA, SLACKS_ALL, "P1a+P1b PM100"))
        others = {t: j for t, j in jobs.items() if t != "PM100"}
        if others:
            stats.update(simulate(ctx, args, others, bas, zones, {"z0": {"shift": 0.0}, "loc": {"local": True}}, (12.0,), "P1b FDATA, KIT_FH2"))
    for t, s in stats.items():
        ctx.log(f"P1b placement {t}: {s['n']} job-replicates, {s['n_dst']} placed 1 h earlier than frozen "
                f"({s['n_dst'] / max(s['n'], 1):.3f}); ambiguous {s['n_amb']}; nonexistent {s['n_non']}; usable-window disagreements {s['n_ok_diff']}")
        rows += [(f"sens.p1.b.{t}.n_jobs_compared", s["n"]), (f"sens.p1.b.{t}.share_placed_1h_earlier_dst", s["n_dst"] / max(s["n"], 1)),
                 (f"sens.p1.b.{t}.n_ambiguous_wallclock", s["n_amb"]), (f"sens.p1.b.{t}.n_nonexistent_wallclock", s["n_non"]),
                 (f"sens.p1.b.{t}.n_window_usability_disagreements", s["n_ok_diff"])]
    sd = ctx.simdir()
    res_all = {}
    outj = {}
    for trace in traces:
        for w in ("w", "u"):
            if trace == "PM100":                                                    # P1a: shifts, all slacks
                for S in SLACKS_ALL:
                    o = analyse_parts(ctx, sd, trace, w, S, list(VAR_A), args.B)
                    rows += R.ledger_from(o, f"sens.p1.a.{trace}.{w}.S{int(S)}.")
                    outj[f"a.{trace}.{w}.S{int(S)}"] = o
                    if w == "w":
                        ctx.log(f"P1a PM100 w S{int(S)} D(lgbm|req) by shift: " + ", ".join(
                            f"{l} {100 * o['savings'][l + '/lgbm|req']['est']:.2f}" for l in VAR_A) + "; oracle|act: " + ", ".join(
                            f"{l} {100 * o['savings'][l + '/oracle|act']['est']:.2f}" for l in VAR_A))
            o = analyse_parts(ctx, sd, trace, w, 12, ["z0", "loc"], args.B)           # P1b: local placement, S = 12
            rows += R.ledger_from(o, f"sens.p1.b.{trace}.{w}.S12.")
            outj[f"b.{trace}.{w}.S12"] = o
            if w == "w":
                ctx.log(f"P1b {trace} w S12: D z0 {100 * o['savings']['z0/lgbm|req']['est']:.2f} loc {100 * o['savings']['loc/lgbm|req']['est']:.2f} "
                        f"diff {100 * o['contrasts']['diff_loc_minus_z0.lgbm|req']['est']:+.3f}; oracle|act z0 "
                        f"{100 * o['savings']['z0/oracle|act']['est']:.2f} loc {100 * o['savings']['loc/oracle|act']['est']:.2f}")
            with open(ctx.analysis_path(trace, w), "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in outj.items() if f".{trace}.{w}." in k}, f, indent=1)
        for lab in (labelsA if trace == "PM100" else ["z0", "loc"]):
            md = X.mean_delay(os.path.join(sd, lab), trace, 12)
            rows += [(f"sens.p1.{'a' if lab in VAR_A else 'b'}.{trace}.w.S12.{lab}.meandelay_h.{a}", v) for a, v in md.items()]
    # reproduction of the frozen shift item (z0, PM100, same sample): point estimates must be identical
    rd = dict(rows)
    if not args.smoke and not args.bas and "PM100" in traces:
        mp = {}
        for w in ("w", "u"):
            for S in (2, 6, 12, 24):
                for arm in ARMS[1:]:
                    mp[f"sens.p1.a.PM100.{w}.S{S}.saving.z0.{arm}.est"] = f"sens.shift.PM100.{w}.S{S}.z0.saving.{arm}"
                for n in ("H2_penalty", "H3_recovery"):
                    mp[f"sens.p1.a.PM100.{w}.S{S}.contrast.z0.{n}.est"] = f"sens.shift.PM100.{w}.S{S}.z0.contrast.{n}.est"
        n, mx, bad = R.compare_ledger(rd, "ledger_TEST_sens_shift.csv", mp)
        ctx.log(f"reproduction check z0 vs ledger_TEST_sens_shift.csv: {n} values, max abs diff {mx:.2e}, failures {bad}")
        mp2 = {f"sens.p1.a.PM100.{w}.S{S}.saving.z0.{a}.est": f"TEST.PM100.{w}.S{S}.saving.{a}" for w in ("w", "u") for S in (2, 6, 12, 24)
               for a in ("oracle|act", "lgbm|act", "lgbm|req", "lgbm|pred")}
        n2, mx2, bad2 = R.compare_ledger(rd, "ledger_TEST.csv", mp2)
        ctx.log(f"reproduction check z0 vs ledger_TEST.csv: {n2} values, max abs diff {mx2:.2e}, failures {bad2}")
        rows += [("sens.p1.check.z0_vs_shift_ledger_n", n), ("sens.p1.check.z0_vs_shift_ledger_max_abs_diff", mx),
                 ("sens.p1.check.z0_vs_shift_ledger_n_failures", len(bad)), ("sens.p1.check.z0_vs_frozen_ledger_n", n2),
                 ("sens.p1.check.z0_vs_frozen_ledger_max_abs_diff", mx2), ("sens.p1.check.z0_vs_frozen_ledger_n_failures", len(bad2))]
    R.write_ledger_new(ctx, rows, "sens.p1.")
    ctx.log("ledger " + ctx.ledger_path())
    ctx.footer()
    if not args.smoke:
        open(ctx.done_path(), "w").write("done\n")


if __name__ == "__main__":
    main()
