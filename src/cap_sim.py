"""Capacity-aware replay of carbon-aware delay scheduling (research/P5_PLAN_REV4.md, md5 in PLAN_MD5).

Post-freeze, exploratory. Frozen files (PREREG, simulate.py, simcore.py, analyze.py) are imported, never edited.
Usage (PYTHONIOENCODING=utf-8, from the paper_A folder):
  python src/cap_sim.py --selftest
  python src/cap_sim.py --repro                    # check 3: frozen reproduction at C = inf (2 BAs per trace)
  python src/cap_sim.py --run [--smoke] [--traces PM100,KIT_FH2,FDATA] [--workers 2]
  python src/cap_sim.py --analyze [--smoke]        # bootstrap, tables/ledger_TEST_cap.csv, results/cap_TEST/summary.json
  python src/cap_sim.py --figure                   # figures/fig_cap_headroom.(pdf|png)
"""
import argparse
import glob
import hashlib
import json
import os
import sys
import time
import zlib

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import simcore as sc          # noqa: E402  (frozen)
import simulate as sim        # noqa: E402  (frozen)
import cap_core as cc         # noqa: E402

ROOT = sim.ROOT
PLAN = os.path.join(ROOT, "research", "P5_PLAN_REV4.md")
PLAN_MD5 = "504c99773932430335db30525414eb00"
FC_DIR = "data/derived/forecasts"
TZ = {"PM100": "Europe/Rome", "FDATA": "Asia/Tokyo", "KIT_FH2": "Europe/Berlin"}
REAL_C = {"PM100": 980, "KIT_FH2": 1173, "FDATA": 158976}
FDATA_MONTHS = ("2021-04", "2023-01", "2023-04", "2023-07", "2023-10")
TRACES = ("PM100", "KIT_FH2", "FDATA")
RHOS = (0.50, 0.70, 0.80, 0.90)
CAPS = ["inf", "real"] + [f"r{r:.2f}" for r in RHOS]
CA_ARMS = ("lgbm|req", "lgbm|pred", "oracle|act")
SLACKS = (6, 12, 24)
N_EP = 10
BURN_D, WEEK_D, COOL_D = 3, 7, 3
ANCHOR0 = pd.Timestamp("2025-07-08")
ANCHOR_STEP_D = 35
SEED_BOOT = 20261209
B_BOOT = 2000
TAU_H = 10.0 / 3600.0
HIST_EDGES = np.concatenate([[0.0], np.logspace(-4, np.log10(5000.0), 600)])   # hours
CHUNK = 50000


def slack_caps(S):
    return CAPS if S == 12 else ["inf", "real", "r0.80"]


COMBOS = [("runnow", 0, c) for c in CAPS] + [(a, S, c) for a in CA_ARMS for S in SLACKS for c in slack_caps(S)]
CIDX = {k: i for i, k in enumerate(COMBOS)}


def md5(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def check_plan():
    sim.check_prereg()
    if md5(PLAN) != PLAN_MD5:
        sys.exit("research/P5_PLAN_REV4.md changed after its md5 was written")


def free_ram_gb():
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 30
    except Exception:
        return float("nan")


# ------------------------------------------------------------------------------------------------ workload
def load_trace(trace):
    cols = ["state", "submit_utc", "r_req_h", "r_act_h", "nodes", "power_w", "r_pred_h"]
    d = pd.read_parquet(os.path.join(ROOT, "data", "derived", "jobs.parquet"), columns=["trace"] + cols,
                        filters=[("trace", "==", trace)])
    n_in = len(d)
    d = d[(d["r_act_h"] > 0) & (d["r_req_h"] > 0) & (d["nodes"] >= 1)].copy()
    d["local"] = d["submit_utc"].dt.tz_convert(TZ[trace]).dt.tz_localize(None)
    d = d.sort_values("submit_utc", kind="mergesort").reset_index(drop=True)       # priority = submission order
    d["power_kw"] = (d["power_w"] / 1000.0).fillna(1.0)
    return d, n_in - len(d)


def coverage_blocks(trace, d):
    if trace == "FDATA":
        m = d["local"].dt.strftime("%Y-%m")
        return [(d.loc[m == k, "local"].min(), d.loc[m == k, "local"].max()) for k in FDATA_MONTHS]
    return [(d["local"].min(), d["local"].max())]


def episodes(trace, d):
    cands = []
    for b0, b1 in coverage_blocks(trace, d):
        D = (b0 + pd.Timedelta(days=BURN_D)).ceil("D")
        while D + pd.Timedelta(days=WEEK_D + COOL_D) <= b1:
            cands.append(D)
            D = D + pd.Timedelta(days=14)
    cands = sorted(cands)
    n_ep = min(N_EP, len(cands))          # deviation row 16: F-DATA has 9 candidates (April 2023 starts on the 3rd)
    pick = np.round(np.linspace(0, len(cands) - 1, n_ep)).astype(int)
    assert n_ep >= 9 and len(set(pick)) == n_ep, (trace, len(cands))
    out = []
    for e, i in enumerate(pick):
        D = cands[i]
        m = (d["local"] >= D - pd.Timedelta(days=BURN_D)) & (d["local"] < D + pd.Timedelta(days=WEEK_D + COOL_D))
        g = d[m]
        rel = ((g["local"] - D) / pd.Timedelta(hours=1)).to_numpy("float64")
        scored = ((g["state"] == "COMPLETED") & (g["r_act_h"] >= 1 / 60) & (g["r_act_h"] <= sim.MAX_REQ_H)
                  & (g["r_req_h"] <= sim.MAX_REQ_H)).to_numpy() & (rel >= 0) & (rel < 24 * WEEK_D)
        out.append(dict(e=e, D=D, rel=rel, scored=scored, nodes=g["nodes"].to_numpy("int64"),
                        r_act=g["r_act_h"].to_numpy("float64"), r_req=g["r_req_h"].to_numpy("float64"),
                        r_pred=g["r_pred_h"].to_numpy("float64"), p_kw=g["power_kw"].to_numpy("float64")))
    return out, len(cands)


def capacities(trace, eps):
    nh = sum(float(np.sum(ep["nodes"] * ep["r_act"])) for ep in eps)
    L = nh / (len(eps) * (BURN_D + WEEK_D + COOL_D) * 24.0)
    cap = {"inf": None, "real": REAL_C[trace]}
    for r in RHOS:
        cap[f"r{r:.2f}"] = int(np.ceil(L / r))
    clip = {}
    for k, C in cap.items():
        if C is None:
            continue
        clip[k] = sum(float(np.sum((ep["nodes"] - np.minimum(ep["nodes"], C)) * ep["r_act"])) for ep in eps) / nh
    return L, cap, clip


def ba_start_hours(e, D, off, origin):
    T = ANCHOR0 + pd.Timedelta(days=ANCHOR_STEP_D * e)
    loc = T + pd.Timedelta(days=(D.weekday() - T.weekday()) % 7)        # BA-local midnight, same weekday as D
    return ((loc.tz_localize("UTC") - pd.Timedelta(hours=off)) - origin) / pd.Timedelta(hours=1)


def runnow_rel_starts(eps, cap):
    """Run-now queue per episode and finite capacity, on relative arrival times (BA-independent)."""
    out = []
    for ep in eps:
        r = {}
        for k, C in cap.items():
            if C is None:
                continue
            w = np.minimum(ep["nodes"], C)
            s = cc.simulate(ep["rel"], w, ep["r_act"], ep["r_req"], int(C), 0)
            assert np.all(np.isfinite(s)) and np.all(s >= ep["rel"]), "run-now causality"
            assert cc.max_concurrent_nodes(s, ep["r_act"], w) <= C, "run-now capacity"
            r[k] = s
        out.append(r)
    return out


# ------------------------------------------------------------------------------------------------ planning
def plan(arm, S, a, ep, ci, fk, fc):
    sig_name, rt = arm.split("|")
    rh = {"req": ep["r_req"], "pred": ep["r_pred"], "act": ep["r_act"]}[rt]
    out = np.empty(len(a))
    for i in range(0, len(a), CHUNK):
        sl = slice(i, i + CHUNK)
        aa = a[sl]
        sig = sim.fc_window(fk, fc, aa) if sig_name == "lgbm" else sc.window_signal_actual(ci, aa)
        out[sl] = sc.plan_start(sig, aa, rh[sl], np.full(len(aa), float(S)))
    return out


def usable_ok(a, usable, bad):
    hour_idx = np.floor(a).astype(np.int64)
    lo = np.clip(hour_idx, 0, len(usable))
    hi = np.clip(hour_idx + sc.HP, 0, len(usable))
    return (hour_idx >= 0) & (hour_idx + sc.HP <= len(usable)) & (bad[hi] - bad[lo] == 0)


# ------------------------------------------------------------------------------------------------ one (trace, BA)
FIELDS = ("E", "n", "delay", "qwait", "bsld", "busy", "touch")


def run_task(trace, ba, eps, cap, rn_rel, offsets, check_inf=True):
    t0 = time.time()
    origin, ci, usable, _ = sim.load_ba(ba, "")
    cum = sc.cum_hours(ci)
    bad = np.concatenate([[0], np.cumsum(~usable)])
    off = offsets[ba]
    fk, fc = sim.load_fc(FC_DIR, "lgbm", ba, origin)
    nE, nC = len(eps), len(COMBOS)
    R = {f: np.zeros((nE, nC)) for f in FIELDS}
    R["hist"] = np.zeros((nE, nC, len(HIST_EDGES) - 1))
    nchk = 0
    for e, ep in enumerate(eps):
        a0 = ba_start_hours(ep["e"], ep["D"], off, origin)
        a = a0 + ep["rel"]
        m = ep["scored"] & usable_ok(a, usable, bad)
        el = {}
        for arm in CA_ARMS:
            for S in SLACKS:
                el[(arm, S)] = plan(arm, S, a, ep, ci, fk, fc)
                assert np.all(el[(arm, S)] >= a) and np.all(el[(arm, S)] <= a + S + 1e-9)
        for ic, (arm, S, ck) in enumerate(COMBOS):
            eg = a if arm == "runnow" else el[(arm, S)]
            if ck == "inf":
                w = ep["nodes"]
                if arm == "runnow":
                    start = a
                else:
                    start = eg
                    if check_inf:
                        s_chk = cc.simulate(eg, w, ep["r_act"], ep["r_req"], int(w.sum()) + 1, 0)
                        assert np.array_equal(s_chk, eg), "C = inf must start every job at its eligible time"
                        nchk += 1
            else:
                C = cap[ck]
                w = np.minimum(ep["nodes"], C)
                if arm == "runnow":
                    start = a0 + rn_rel[e][ck]
                else:
                    start = cc.simulate(eg, w, ep["r_act"], ep["r_req"], int(C), 0)
                    assert np.all(np.isfinite(start)) and np.all(start >= eg), "causality"
                    assert cc.max_concurrent_nodes(start, ep["r_act"], w) <= C, "capacity exceeded"
                tot = cc.busy_node_hours(start, ep["r_act"], w, -np.inf, np.inf)
                assert abs(tot - float(np.sum(w * ep["r_act"]))) <= 1e-9 * max(tot, 1.0), "node-hour conservation"
                R["busy"][e, ic] = cc.busy_node_hours(start, ep["r_act"], w, a0, a0 + 24.0 * WEEK_D)
            sm, ra = start[m], ep["r_act"][m]
            assert np.max(sm + ra) < len(ci) - 1, "run beyond the signal"
            R["E"][e, ic] = float(np.sum(ep["p_kw"][m] * sc.realised(cum, ci, sm, ra)))
            R["n"][e, ic] = m.sum()
            dl = sm - a[m]
            R["delay"][e, ic] = dl.sum()
            R["qwait"][e, ic] = float(np.sum(sm - eg[m]))
            R["bsld"][e, ic] = float(np.sum(np.maximum(1.0, (dl + ra) / np.maximum(ra, TAU_H))))
            R["hist"][e, ic] = np.histogram(np.clip(dl, 0, HIST_EDGES[-1] * 0.999999), HIST_EDGES)[0]
            k0 = np.floor(sm).astype(np.int64)
            k1 = np.floor(sm + ra).astype(np.int64) + 1
            R["touch"][e, ic] = float(np.sum(bad[np.clip(k1, 0, len(usable))] - bad[np.clip(k0, 0, len(usable))] > 0))
    return dict(trace=trace, ba=ba, R=R, n_inf_checks=nchk, secs=time.time() - t0)


# ------------------------------------------------------------------------------------------------ frozen reproduction
def frozen_jobs(trace):
    j = pd.read_parquet(os.path.join(ROOT, "data", "derived", "jobs.parquet"), filters=[("trace", "==", trace)])
    j = j[j["state"].isin(["COMPLETED"])]
    j = j[(j["r_act_h"] >= 1 / 60) & (j["r_req_h"] <= sim.MAX_REQ_H) & (j["r_req_h"] > 0)]
    j = j.assign(power_kw=(j["power_w"] / 1000.0).fillna(1.0))
    cols = ["r_act_h", "r_req_h", "r_pred_h", "power_kw", "submit_local_dow", "submit_local_hour", "nodes"]
    return {c: j[c].to_numpy() for c in cols}


def repro(bas_per_trace=2, seed=20261111, n_jobs=20000):
    offsets = sim.ba_offsets()
    el = pd.read_csv(os.path.join(ROOT, "tables", "ba_eligibility.csv"))
    bas = sorted(el[el["eligible"]]["ba"])[:bas_per_trace]
    rows = []
    for trace in TRACES:
        jobs = frozen_jobs(trace)
        for ba in bas:
            origin, ci, usable, _ = sim.load_ba(ba, "")
            cum = sc.cum_hours(ci)
            fk, fc = sim.load_fc(FC_DIR, "lgbm", ba, origin)
            fz = np.load(os.path.join(ROOT, "results", "sim_TEST", trace, f"{ba}.npz"))
            farms = list(fz["arms"])
            rng = np.random.default_rng([seed, 0, zlib.crc32(ba.encode()), zlib.crc32(trace.encode())])
            nj = len(jobs["r_act_h"])
            idx = np.sort(rng.choice(nj, size=min(n_jobs, nj), replace=False))
            J = {k: np.asarray(v[idx]) for k, v in jobs.items()}
            a, ok = sim.place_jobs(J, "TEST", origin, offsets[ba], rng, usable)
            J, a = {k: v[ok] for k, v in J.items()}, a[ok]
            ep = dict(r_act=J["r_act_h"], r_req=J["r_req_h"], r_pred=J["r_pred_h"], nodes=J["nodes"].astype(np.int64))
            day = np.floor(a / 24.0).astype(np.int64)
            for S in SLACKS:
                d0 = int(fz[f"r0_S{S}__day0"])
                fe = fz[f"r0_S{S}__e_w"].sum(axis=2)
                for arm in ("runnow",) + CA_ARMS:
                    eg = a if arm == "runnow" else plan(arm, S, a, ep, ci, fk, fc)
                    s = cc.simulate(eg, ep["nodes"], ep["r_act"], ep["r_req"], int(ep["nodes"].sum()) + 1, 0)
                    assert np.array_equal(s, eg)
                    ew = (J["power_kw"] * sc.realised(cum, ci, s, ep["r_act"])).astype("float32")
                    ours = np.bincount(day - d0, weights=ew, minlength=fe.shape[1])
                    ref = fe[farms.index(arm)]
                    nz = ref != 0
                    rel_day = float(np.max(np.abs(ours[nz] - ref[nz]) / np.abs(ref[nz])))
                    rel_tot = abs(ours.sum() - ref.sum()) / abs(ref.sum())
                    rows.append((trace, ba, S, arm, rel_day, rel_tot))
    df = pd.DataFrame(rows, columns=["trace", "ba", "S", "arm", "max_rel_day", "rel_total"])
    os.makedirs(os.path.join(ROOT, "results", "cap_TEST"), exist_ok=True)
    df.to_csv(os.path.join(ROOT, "results", "cap_TEST", "check_repro.csv"), index=False)
    print(df.groupby("trace")[["max_rel_day", "rel_total"]].max())
    assert df["max_rel_day"].max() < 1e-6, "frozen reproduction failed"
    print("frozen reproduction passed:", len(df), "comparisons, max rel per-day diff %.2e" % df["max_rel_day"].max())
    return df


# ------------------------------------------------------------------------------------------------ driver
def eligible_bas():
    el = pd.read_csv(os.path.join(ROOT, "tables", "ba_eligibility.csv"))
    return sorted(el[el["eligible"]]["ba"])


def bas_for(trace):
    b = eligible_bas()
    return b[0::3] if trace == "FDATA" else b


def outdir(smoke):
    return os.path.join(ROOT, "results", "_smoke_cap" if smoke else "cap_TEST")


def run(args):
    check_plan()
    od = outdir(args.smoke)
    os.makedirs(od, exist_ok=True)
    log = open(os.path.join(od, "run_log.txt"), "a", encoding="utf-8")

    def say(s):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + s
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()
    say(f"plan md5 {PLAN_MD5}; free RAM {free_ram_gb():.2f} GB; workers {args.workers}")
    offsets = sim.ba_offsets()
    from joblib import Parallel, delayed
    for trace in args.traces.split(","):
        t0 = time.time()
        d, n_drop = load_trace(trace)
        eps, n_cand = episodes(trace, d)
        del d
        if args.smoke:
            eps = eps[:2]
        L, cap, clip = capacities(trace, eps)
        meta = dict(trace=trace, n_dropped_invalid=int(n_drop), n_candidates=int(n_cand), load_nodes=L,
                    cap={k: v for k, v in cap.items()}, clip_share=clip,
                    episodes=[dict(e=ep["e"], D=str(ep["D"]), n_sim=int(len(ep["rel"])), n_scored=int(ep["scored"].sum()))
                              for ep in eps])
        say(f"{trace}: {len(eps)} episodes of {n_cand} candidates; load {L:.1f} nodes; caps {cap}; "
            f"jobs per episode {[m_['n_sim'] for m_ in meta['episodes']]}")
        rn = runnow_rel_starts(eps, cap)
        say(f"{trace}: run-now queues done ({time.time() - t0:.0f} s)")
        bas = bas_for(trace)[:1] if args.smoke else bas_for(trace)
        if args.bas:
            bas = [b for b in bas if b in args.bas.split(",")]
        tdir = os.path.join(od, trace)
        os.makedirs(tdir, exist_ok=True)
        with open(os.path.join(tdir, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=1)
        todo = [b for b in bas if not os.path.exists(os.path.join(tdir, f"{b}.npz"))]
        say(f"{trace}: {len(todo)} of {len(bas)} BAs to run; free RAM {free_ram_gb():.2f} GB")
        res = Parallel(n_jobs=args.workers, verbose=0, return_as="generator_unordered")(
            delayed(run_task)(trace, b, eps, cap, rn, offsets) for b in todo)
        for r in res:
            np.savez_compressed(os.path.join(tdir, f"{r['ba']}.npz"), **r["R"])
            say(f"{trace} {r['ba']}: {r['secs']:.0f} s, {r['n_inf_checks']} C=inf checks; free RAM {free_ram_gb():.2f} GB")
        say(f"{trace}: done in {(time.time() - t0) / 60:.1f} min")
    log.close()


# ------------------------------------------------------------------------------------------------ analysis
def p95_from_hist(h):
    c = np.cumsum(h)
    if c[-1] == 0:
        return float("nan")
    k = int(np.searchsorted(c, 0.95 * c[-1]))
    prev = c[k - 1] if k > 0 else 0.0
    f = (0.95 * c[-1] - prev) / max(h[k], 1e-12)
    return float(HIST_EDGES[k] + f * (HIST_EDGES[k + 1] - HIST_EDGES[k]))


def stats_from(T, cap):
    """T: dict of summed arrays over episodes -> per-combo statistics."""
    out = {}
    for (arm, S, ck), i in CIDX.items():
        rn = CIDX[("runnow", 0, ck)]
        sav = 1.0 - T["E"][..., i] / T["E"][..., rn]
        out[(arm, S, ck)] = dict(
            saving=sav,
            delay=T["delay"][..., i] / T["n"][..., i],
            qwait=T["qwait"][..., i] / T["n"][..., i],
            bsld=T["bsld"][..., i] / T["n"][..., i],
            util=(T["busy"][..., i] / (cap[ck] * 24.0 * WEEK_D * T["neps"] * T["nba"])) if cap.get(ck) else np.nan * sav,
            delay_extra=T["delay"][..., i] / T["n"][..., i] - T["delay"][..., rn] / T["n"][..., rn],
            e_rel_inf=T["E"][..., i] / T["E"][..., CIDX[("runnow", 0, "inf")]] - 1.0,
            touch=T["touch"][..., i] / T["n"][..., i])
    return out


def analyze(args):
    check_plan()
    od = outdir(args.smoke)
    rows, summ = [], {}
    rng = np.random.default_rng(SEED_BOOT)
    for trace in TRACES:
        tdir = os.path.join(od, trace)
        files = sorted(glob.glob(os.path.join(tdir, "*.npz")))
        if not files:
            continue
        meta = json.load(open(os.path.join(tdir, "meta.json"), encoding="utf-8"))
        cap = meta["cap"]
        Z = {os.path.basename(f)[:-4]: dict(np.load(f)) for f in files}
        bas = sorted(Z)
        nE = Z[bas[0]]["E"].shape[0]
        ep = {f: sum(Z[b][f] for b in bas) for f in FIELDS}             # [nE, nC]
        hist = sum(Z[b]["hist"] for b in bas)                           # [nE, nC, bins]
        point = stats_from(dict(ep_sum(ep), neps=nE, nba=len(bas)), cap)
        draws = rng.integers(0, nE, size=(B_BOOT, nE))
        bt = {f: ep[f][draws].sum(axis=1) for f in FIELDS}             # [B, nC]
        boot = stats_from(dict(bt, neps=nE, nba=len(bas)), cap)
        tag = f"cap.{trace}"
        rows += [(f"{tag}.n_ba", len(bas)), (f"{tag}.n_ep", nE), (f"{tag}.load_nodes", meta["load_nodes"]),
                 (f"{tag}.n_scored", float(ep["n"][:, CIDX[('runnow', 0, 'inf')]].sum())),
                 (f"{tag}.n_sim_jobs", float(sum(e_["n_sim"] for e_ in meta["episodes"])))]
        for ck, C in cap.items():
            if C is None:
                continue
            rows += [(f"{tag}.C.{ck}", C), (f"{tag}.rho.{ck}", meta["load_nodes"] / C),
                     (f"{tag}.headroom.{ck}", 1.0 - meta["load_nodes"] / C), (f"{tag}.clip_share.{ck}", meta["clip_share"][ck])]
        perba = {b: stats_from(dict(ep_sum({f: Z[b][f] for f in FIELDS}), neps=nE, nba=1), cap) for b in bas}
        tsum = {}
        for (arm, S, ck), st in point.items():
            k0 = f"{tag}.S{S}.{ck}.{arm}" if arm != "runnow" else f"{tag}.{ck}.runnow"
            bs = boot[(arm, S, ck)]
            d = {}
            for name in ("saving", "delay", "delay_extra", "qwait", "bsld", "util", "e_rel_inf", "touch"):
                v = float(st[name])
                if arm == "runnow" and name in ("saving", "delay_extra"):
                    continue
                d[name] = v
                rows.append((f"{k0}.{name}", v))
                if name in ("saving", "delay", "delay_extra", "util", "e_rel_inf") and np.isfinite(v):
                    lo, hi = np.nanpercentile(bs[name], [2.5, 97.5])
                    rows += [(f"{k0}.{name}_lo", float(lo)), (f"{k0}.{name}_hi", float(hi))]
                    d[name + "_ci"] = [float(lo), float(hi)]
            p95 = p95_from_hist(hist[:, CIDX[(arm, S, ck)]].sum(axis=0))
            rows.append((f"{k0}.delay_p95", p95))
            d["delay_p95"] = p95
            if arm != "runnow" and ck != "inf":
                inf_pt = point[(arm, S, "inf")]["saving"]
                inf_bs = boot[(arm, S, "inf")]["saving"]
                loss = inf_pt - st["saving"]
                loss_bs = inf_bs - bs["saving"]
                lo, hi = np.percentile(loss_bs, [2.5, 97.5])
                rows += [(f"{k0}.loss", float(loss)), (f"{k0}.loss_lo", float(lo)), (f"{k0}.loss_hi", float(hi))]
                d["loss"] = float(loss)
                d["loss_ci"] = [float(lo), float(hi)]
                ilo, ihi = np.percentile(inf_bs, [2.5, 97.5])
                if ilo > 0 or ihi < 0:
                    ret = st["saving"] / inf_pt
                    rlo, rhi = np.percentile(bs["saving"] / inf_bs, [2.5, 97.5])
                    rows += [(f"{k0}.retained", float(ret)), (f"{k0}.retained_lo", float(rlo)),
                             (f"{k0}.retained_hi", float(rhi))]
                    d["retained"] = float(ret)
                    d["retained_ci"] = [float(rlo), float(rhi)]
            if arm != "runnow":
                npos = sum(1 for b in bas if perba[b][(arm, S, ck)]["saving"] > 0)
                rows.append((f"{k0}.n_ba_pos", npos))
                d["n_ba_pos"] = npos
            tsum[f"{arm}|S{S}|{ck}"] = d
        rw = recorded_waits(trace, meta) if not args.smoke else []
        rows += rw
        summ[trace] = dict(meta=meta, n_ba=len(bas), stats=tsum, recorded={k: v for k, v in rw})
    if os.path.exists(os.path.join(outdir(False), "check_repro.csv")):
        rp = pd.read_csv(os.path.join(outdir(False), "check_repro.csv"))
        rows += [("cap.check.repro_max_rel_day", float(rp["max_rel_day"].max())), ("cap.check.repro_n", len(rp))]
    led = pd.DataFrame(rows, columns=["key", "value"])
    led["source"] = os.path.relpath(os.path.join(od, "summary.json"), ROOT).replace("\\", "/")
    assert not led["key"].duplicated().any()
    with open(os.path.join(od, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(dict(plan_md5=PLAN_MD5, B=B_BOOT, seed=SEED_BOOT, traces=summ), fh, indent=1, default=float)
    if args.smoke:
        led.to_csv(os.path.join(od, "ledger_smoke.csv"), index=False)
    else:
        for f in os.listdir(os.path.join(ROOT, "tables")):
            if f.startswith("ledger_") and f.endswith(".csv") and f != "ledger_TEST_cap.csv":
                other = pd.read_csv(os.path.join(ROOT, "tables", f), usecols=["key"])
                assert not set(other["key"]) & set(led["key"]), ("key collision with", f)
        led.to_csv(os.path.join(ROOT, "tables", "ledger_TEST_cap.csv"), index=False)
    print(f"ledger rows {len(led)}; summary {os.path.join(od, 'summary.json')}")
    return summ


def recorded_waits(trace, meta):
    """Post-hoc descriptive (deviation row 19): waits recorded by the real system for the scored filter and the scored weeks.
    PM100: start_time - submit_time from the raw job table; KIT FH2: the SWF wait field (end - submit - run). F-DATA not read."""
    if trace == "PM100":
        import pyarrow.parquet as pq
        t = pq.read_table(os.path.join(ROOT, "data", "raw", "pm100", "job_table.parquet"),
                          columns=["job_state", "submit_time", "start_time", "run_time", "time_limit"]).to_pandas()
        sub = pd.to_datetime(t["submit_time"], utc=True)
        wait = (pd.to_datetime(t["start_time"], utc=True) - sub).dt.total_seconds() / 3600
        ok = (t["job_state"] == "COMPLETED") & (t["run_time"] / 3600 >= 1 / 60) & (t["time_limit"] / 60 <= sim.MAX_REQ_H)
    elif trace == "KIT_FH2":
        import prep_jobs
        k = prep_jobs.load_kit_fh2()
        sub = k["submit_utc"]
        wait = (k["end_utc"] - sub).dt.total_seconds() / 3600 - k["r_act_h"]
        ok = (k["state_raw"] == "COMPLETED") & (k["r_act_h"] >= 1 / 60) & (k["r_req_h"] <= sim.MAX_REQ_H)
    else:
        return []
    loc = sub.dt.tz_convert(TZ[trace]).dt.tz_localize(None)
    inw = np.zeros(len(loc), bool)
    for e_ in meta["episodes"]:
        D = pd.Timestamp(e_["D"])
        inw |= ((loc >= D) & (loc < D + pd.Timedelta(days=WEEK_D))).to_numpy()
    w = wait[ok.to_numpy() & inw & wait.notna().to_numpy()].clip(lower=0)
    tag = f"cap.{trace}.recorded"
    return [(f"{tag}.wait_mean", float(w.mean())), (f"{tag}.wait_p95", float(w.quantile(0.95))), (f"{tag}.n", len(w))]


def ep_sum(ep):
    return {f: v.sum(axis=0) for f, v in ep.items()}


# ------------------------------------------------------------------------------------------------ figure
def figure(args):
    """Figure 14: saving (top) and mean delay (bottom) against capacity headroom, 12 h slack. Style as src/figures.py."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.family": "sans-serif", "font.sans-serif": ["Arial", "Liberation Sans", "DejaVu Sans"],
        "font.size": 7.5, "axes.labelsize": 7.5, "axes.titlesize": 8, "xtick.labelsize": 7, "ytick.labelsize": 7,
        "legend.fontsize": 6.5, "axes.linewidth": 0.6, "xtick.major.width": 0.6, "ytick.major.width": 0.6,
        "xtick.major.size": 2.5, "ytick.major.size": 2.5, "axes.spines.top": False, "axes.spines.right": False,
        "pdf.fonttype": 42, "ps.fonttype": 42, "savefig.dpi": 300, "axes.unicode_minus": True})
    od = outdir(args.smoke)
    S_ = json.load(open(os.path.join(od, "summary.json"), encoding="utf-8"))["traces"]
    style = {"oracle|act": ("oracle signal + actual runtime", "#0072B2", "o"),
             "lgbm|req": ("forecast + requested walltime (D)", "#D55E00", "D"),
             "lgbm|pred": ("forecast + history-predicted runtime", "#009E73", "v"),
             "runnow": ("run-now", "#555555", "s")}
    names = {"PM100": "PM100 (Marconi100)", "FDATA": "F-DATA (Fugaku)", "KIT_FH2": "KIT FH2 (ForHLR II)"}
    trs = [t for t in ("PM100", "FDATA", "KIT_FH2") if t in S_]
    mm = 1 / 25.4
    fig, ax = plt.subplots(2, len(trs), figsize=(190 * mm, 115 * mm), squeeze=False)
    for j, t in enumerate(trs):
        st, meta = S_[t]["stats"], S_[t]["meta"]
        fin = [k for k in CAPS if k != "inf"]
        hr = {k: 1.0 - meta["load_nodes"] / meta["cap"][k] for k in fin}
        order = sorted(fin, key=lambda k: hr[k])
        x = np.array([hr[k] for k in order]) * 100
        for arm in ("oracle|act", "lgbm|pred", "lgbm|req"):
            lab, col, mk = style[arm]
            y = np.array([st[f"{arm}|S12|{k}"]["saving"] for k in order]) * 100
            ci = np.array([st[f"{arm}|S12|{k}"]["saving_ci"] for k in order]) * 100
            ax[0, j].errorbar(x, y, yerr=[y - ci[:, 0], ci[:, 1] - y], color=col, marker=mk, ms=3, lw=0.9,
                              elinewidth=0.6, capsize=1.5, label=lab)
            ax[0, j].axhline(st[f"{arm}|S12|inf"]["saving"] * 100, color=col, ls=":", lw=0.8)
        for arm in ("runnow", "lgbm|req", "oracle|act"):
            lab, col, mk = style[arm]
            key = "runnow|S0|{}" if arm == "runnow" else arm + "|S12|{}"
            y = np.array([st[key.format(k)]["delay"] for k in order])
            ci = np.array([st[key.format(k)]["delay_ci"] for k in order])
            ax[1, j].errorbar(x, y, yerr=[y - ci[:, 0], ci[:, 1] - y], color=col, marker=mk, ms=3, lw=0.9,
                              elinewidth=0.6, capsize=1.5, label=lab)
        for r in (0, 1):
            ax[r, j].axvline(hr["real"] * 100, color="#999999", lw=0.6, ls="--")
        ax[0, j].text(hr["real"] * 100, 1.0, " real node count", transform=ax[0, j].get_xaxis_transform(),
                      fontsize=6, color="#555555", va="top", ha="left")
        ax[0, j].axhline(0, color="#999999", lw=0.5)
        ax[1, j].set_yscale("log")
        ax[0, j].set_title(names[t])
        ax[1, j].set_xlabel("capacity headroom (%)")
        for r in (0, 1):
            ax[r, j].set_xticks([10, 20, 30, 40, 50, 60] if x.max() > 55 else [10, 20, 30, 40, 50])
    ax[0, 0].set_ylabel("saving vs run-now, same capacity (%)")
    ax[1, 0].set_ylabel("mean delay from submission (h)")
    h0, l0 = ax[0, 0].get_legend_handles_labels()
    h1, l1 = ax[1, 0].get_legend_handles_labels()
    hs, ls = h0 + h1[:1], l0 + l1[:1]
    fig.legend(hs, ls, loc="lower center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 0.0))
    for j, lab in enumerate("abc"[:len(trs)]):
        ax[0, j].text(-0.02, 1.08, f"({lab})", transform=ax[0, j].transAxes, fontsize=8, fontweight="bold", ha="right")
        ax[1, j].text(-0.02, 1.08, f"({'def'[j]})", transform=ax[1, j].transAxes, fontsize=8, fontweight="bold",
                      ha="right")
    fig.tight_layout(rect=(0, 0.06, 1, 1))
    fd = os.path.join(ROOT, "figures") if not args.smoke else od
    for ext in ("pdf", "png"):
        fig.savefig(os.path.join(fd, f"Figure_14.{ext}"), dpi=300)
    print("figure written to", fd)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--repro", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--figure", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--traces", default=",".join(TRACES))
    ap.add_argument("--bas", default="")
    ap.add_argument("--workers", type=int, default=2)
    args = ap.parse_args()
    if args.selftest:
        cc._selftest()
    if args.repro:
        check_plan()
        repro()
    if args.run:
        run(args)
    if args.analyze:
        analyze(args)
    if args.figure:
        figure(args)


if __name__ == "__main__":
    main()
