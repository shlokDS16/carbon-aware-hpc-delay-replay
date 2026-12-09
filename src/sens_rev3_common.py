"""Shared helpers for the revision-3 items T1 and P1 (research/P4_PLAN_REV3.md, md5 7dad2130dd211de0008e89b946d67ad3).

Post-freeze, exploratory.  Imports the frozen machinery (simcore, simulate, analyze via sens_xcommon / posthoc_inference) and
changes none of it.  Provides: plan md5 check, loading of the saved daily arrays with their calendar day index, stacking of
several variants on one common day axis (so that paired differences use the same resampled weeks), and the two calendar
bootstraps of the project:
  sync  = synchronised-week bootstrap (posthoc_inference.sync_boot: same 7-day block indices for all BAs, seed 7 + S, B = 2000),
  fixed = frozen per-BA independent week bootstrap (analyze.bootstrap mode 'fixed', same seed; posthoc_inference.boot_raw).
"""
import glob
import hashlib
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sens_xcommon as X  # noqa: E402
import posthoc_inference as P  # noqa: E402

C = X.C
A = P.A
ROOT = C.ROOT
PLAN_MD5 = "7dad2130dd211de0008e89b946d67ad3"


def verify_rev3_plan():
    p = os.path.join(ROOT, "research", "P4_PLAN_REV3.md")
    got = hashlib.md5(open(p, "rb").read()).hexdigest()
    want = open(os.path.join(ROOT, "research", "P4_PLAN_REV3.md5")).read().split()[0]
    if not (got == want == PLAN_MD5):
        sys.exit(f"research/P4_PLAN_REV3.md md5 {got} differs from the recorded {want} / {PLAN_MD5}")
    return got


def verify_all():
    """Frozen code md5 (PREREG line 4), earlier plans, and the revision-3 plan."""
    X.verify_plans()
    return verify_rev3_plan()


def load_acc(simdir, trace, weight):
    """Replicates summed on the calendar day index.  Returns arms, {ba: {S: (d_min, acc[arms, days])}} (S as int)."""
    files = sorted(glob.glob(os.path.join(simdir, trace, "*.npz")))
    assert files, f"no npz in {simdir}/{trace}"
    data, arms = {}, None
    for f in files:
        z = np.load(f)
        arms = [str(a) for a in z["arms"]]
        per_s = {}
        for S in A.SLACKS:
            mats = []
            for k in z.files:
                if k.endswith(f"_S{S}__e_{weight}"):
                    pre = k[: -len(f"__e_{weight}")]
                    mats.append((int(z[pre + "__day0"]), z[k].sum(axis=2)))
            if not mats:
                continue
            d_min = min(d0 for d0, _ in mats)
            d_max = max(d0 + m.shape[1] for d0, m in mats)
            acc = np.zeros((mats[0][1].shape[0], d_max - d_min))
            for d0, m in mats:
                acc[:, d0 - d_min: d0 - d_min + m.shape[1]] += m
            per_s[S] = (d_min, acc)
        data[os.path.basename(f)[:-4]] = per_s
    return arms, data


def stack(parts, S):
    """parts: list of (label, arms, data).  Returns row names ('label/arm' or 'arm' for one unlabeled part), the index of each
    row's own run-now row, and per-BA (d_min, acc) on the union day range of the parts."""
    bas = sorted(parts[0][2])
    rows, runnow = [], []
    for label, arms, _ in parts:
        base = len(rows)
        rows += [f"{label}/{a}" if label else a for a in arms]
        runnow += [base + arms.index("runnow")] * len(arms)
    accs = []
    for b in bas:
        d0 = min(d[b][S][0] for _, _, d in parts)
        d1 = max(d[b][S][0] + d[b][S][1].shape[1] for _, _, d in parts)
        acc = np.zeros((len(rows), d1 - d0))
        r = 0
        for _, arms, d in parts:
            dm, m = d[b][S]
            acc[r:r + len(arms), dm - d0: dm - d0 + m.shape[1]] = m
            r += len(arms)
        accs.append((d0, acc))
    return rows, np.array(runnow), accs


def boots(accs, B, seed):
    """{'sync': (point_totals, draws), 'fixed': (point_totals, draws)}; totals are [rows] and [B, rows]."""
    pt, draws, _, _ = P.sync_boot(accs, B, seed)
    W = [A.weekly(acc) for _, acc in accs]
    pt_f = sum(w.sum(axis=1) + r for w, r in W)
    assert np.allclose(pt_f, pt, rtol=1e-9), "synchronised and fixed point totals differ"
    return {"sync": (pt, draws), "fixed": (pt_f, P.boot_raw(W, B, seed))}


def analyse_stack(parts, S, contrasts, B=2000, seed=7):
    """parts as in stack().  contrasts {name: (plus rows, minus rows)} in row names.  Seed = seed + S (frozen convention).
    Returns {'savings': {row: {'est', 'sync': [lo, hi], 'fixed': [lo, hi]}}, 'contrasts': {name: same}, 'n_ba', 'B', 'S'}."""
    rows, run, accs = stack(parts, S)
    bt = boots(accs, B, seed + S)
    ix = {r: i for i, r in enumerate(rows)}

    def sav(tot):
        return 1.0 - tot / tot[..., run]

    out = {"n_ba": len(accs), "B": B, "S": S, "savings": {}, "contrasts": {}}
    sv = {m: (sav(bt[m][0]), sav(bt[m][1])) for m in bt}
    for r in rows:
        if r.split("/")[-1] == "runnow":
            continue
        d = {"est": float(sv["sync"][0][ix[r]])}
        for m in bt:
            d[m] = [float(np.quantile(sv[m][1][:, ix[r]], q)) for q in (0.025, 0.975)]
        out["savings"][r] = d
    for n, (pl, mi) in contrasts.items():
        f = lambda v: sum(v[..., ix[a]] for a in pl) - sum(v[..., ix[a]] for a in mi)  # noqa: E731
        d = {"est": float(f(sv["sync"][0]))}
        for m in bt:
            d[m] = [float(np.quantile(f(sv[m][1]), q)) for q in (0.025, 0.975)]
        out["contrasts"][n] = d
    return out


def ledger_from(out, key0):
    """key0 = 'sens.<id>.<...>.S<S>.' prefix; keys <key0>saving.<row>.{est,sync_lo,sync_hi,fixed_lo,fixed_hi} and contrast.<n>.*"""
    rows = []
    for kind, dd in (("saving", out["savings"]), ("contrast", out["contrasts"])):
        for n, v in dd.items():
            k = f"{key0}{kind}.{n}".replace("/", ".")
            rows += [(k + ".est", v["est"]), (k + ".sync_lo", v["sync"][0]), (k + ".sync_hi", v["sync"][1]),
                     (k + ".fixed_lo", v["fixed"][0]), (k + ".fixed_hi", v["fixed"][1])]
    return rows


def write_ledger_new(ctx, rows, prefix):
    """Ledger columns key,value,source.  Existing rows with the prefix are replaced; keys must not collide with other ledgers."""
    import pandas as pd
    fn = ctx.ledger_path()
    new = pd.DataFrame(rows, columns=["key", "value"])
    assert new["key"].is_unique, "duplicate keys"
    assert new["key"].str.startswith(prefix).all(), "key outside prefix"
    new["source"] = f"src/{ctx.sid_script} (plan P4_PLAN_REV3.md md5 {PLAN_MD5}); results/sim_TEST_sens_{ctx.sid}"
    if not ctx.smoke:
        for f in glob.glob(os.path.join(ROOT, "tables", "ledger_*.csv")):
            if os.path.abspath(f) == os.path.abspath(fn):
                continue
            ks = set(pd.read_csv(f, usecols=["key"])["key"])
            clash = ks & set(new["key"])
            assert not clash, f"key collision with {os.path.basename(f)}: {sorted(clash)[:3]}"
    if os.path.exists(fn):
        old = pd.read_csv(fn)
        new = pd.concat([old[~old["key"].str.startswith(prefix)], new], ignore_index=True)
    new.to_csv(fn, index=False)


def compare_ledger(rows_d, ref_csv, mapping, tol=1e-7):
    """mapping {our_key: ref_key}; returns (n compared, max abs diff, list of failures)."""
    import pandas as pd
    ref = pd.read_csv(os.path.join(ROOT, "tables", ref_csv)).set_index("key")["value"]
    n, mx, bad = 0, 0.0, []
    for ko, kr in mapping.items():
        if ko not in rows_d:
            continue
        if kr not in ref.index:
            bad.append((ko, kr, "missing in reference"))
            continue
        d = abs(rows_d[ko] - float(ref[kr]))
        n += 1
        mx = max(mx, d)
        if d > tol:
            bad.append((ko, kr, d))
    return n, mx, bad
