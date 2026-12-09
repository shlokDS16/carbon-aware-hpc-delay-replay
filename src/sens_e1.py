"""E1 (research/P4_PLAN_REV3.md, binding, md5 in research/P4_PLAN_REV3.md5): validation of our hourly carbon-intensity signal
against EIA's published hourly CO2 emissions intensity for generated electricity, for the eight eligible BAs with the largest
TRAIN mean generation.  Post-freeze, exploratory.  Extends src/validate_eia_ci.py (ERCO only; frozen, not edited).

Selection rule (fixed before any validation result was computed): among the 42 eligible BAs of tables/ba_eligibility.csv, the eight
with the largest mean of gen_total_mw over TRAIN (2018-07-01 .. 2024-06-30) hours of data/derived/ci_hourly.parquet with
gen_total_mw > 0 and a non-missing ci.  Source of the EIA series: per-BA workbook
https://www.eia.gov/electricity/gridmonitor/knownissues/xls/<BA>.xlsx, sheet "Published Hourly Data"; the CO2 columns are extracted
by header name (this script; the frozen src/extract_eia_co2.py uses fixed column positions that are wrong for BAs with other interchange or subregion columns, e.g. PJM) into data/raw/eia930_emissions/<BA>_co2_hourly.csv.

Signals compared with EIA (lb/kWh x 453.592 = g/kWh): ci (lifecycle, the paper's signal), ci_direct (IPCC AR5 direct medians) and
ci_direct_eia (EIA FAQ 74 US 2023 fleet factors), exactly as in validate_eia_ci.py, but built on the FINAL ci_hourly.parquet
(validate_eia_ci.py used the provisional ci_hourly_v0.parquet).  Hours with gen_total_mw <= 0 or missing ci are dropped.
Metrics per BA and period (TRAIN, DEV, TEST; same date bounds as validate_eia_ci.py): n hours, hourly Pearson r, bias (ours minus
EIA), MAE, daily-mean r (calendar UTC days, resample('D').mean() dropna, as in validate_eia_ci.py), and the mean within-day Spearman
rank correlation of the 24 hourly values over UTC days with all 24 hours present in both series (the quantity a delay planner uses;
days with a constant series are skipped and counted); the same within local-calendar day (BA offset of simulate.ba_offsets()).
Usage: py -3.14 src/sens_e1.py [--smoke] [--no-download]
Outputs: tables/e1_validation.csv, tables/ledger_TEST_sens_e1.csv (keys sens.e1.*), results/sens_e1.json, logs/sens_e1.log
"""
import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sens_common as C  # noqa: E402

ROOT = C.ROOT
RAW = os.path.join(ROOT, "data", "raw", "eia930_emissions")
LB2G = 453.592
SIGS = ["ci", "ci_direct", "ci_direct_eia"]
PERIODS = [("TRAIN", "2018-07-01", "2024-06-30"), ("DEV", "2024-07-01", "2025-06-30"), ("TEST", "2025-07-01", "2026-06-30")]
DIRF = {"coal": 760, "natural_gas": 370, "nuclear": 0, "oil": 1116, "hydro": 0, "solar": 0, "wind": 0, "other": 0, "unknown": 575}
DIRF_EIA = {"coal": 1048, "natural_gas": 435, "oil": 1116}
NSEL = 8


def select_bas():
    el = pd.read_csv(os.path.join(ROOT, "tables", "ba_eligibility.csv"))
    bas = sorted(el[el["eligible"]]["ba"])
    d = pd.read_parquet(os.path.join(ROOT, "data", "derived", "ci_hourly.parquet"), columns=["ba", "utc", "ci", "gen_total_mw"],
                        filters=[("ba", "in", bas)])
    d["utc"] = pd.to_datetime(d["utc"], utc=True)
    t = d[(d["utc"] >= "2018-07-01") & (d["utc"] < "2024-07-01") & (d["gen_total_mw"] > 0) & d["ci"].notna()]
    r = t.groupby("ba")["gen_total_mw"].mean().sort_values(ascending=False)
    return list(r.index[:NSEL]), r


def extract_by_name(src, dst):
    """Stream-read the sheet 'Published Hourly Data' and keep BA, UTC time, Adjusted net generation and every 'CO2 ...' column, chosen by
    header NAME (the column positions differ between BAs, so the fixed positions of src/extract_eia_co2.py cannot be reused)."""
    import csv
    import openpyxl
    wb = openpyxl.load_workbook(src, read_only=True)
    it = wb["Published Hourly Data"].iter_rows(values_only=True)
    hdr = next(it)
    keep = [i for i, c in enumerate(hdr) if c in ("BA", "UTC time", "Adjusted net generation") or (isinstance(c, str) and c.startswith("CO2 "))]
    assert "CO2 Emissions Intensity for Generated Electricity" in [hdr[i] for i in keep], "intensity column missing in " + src
    with open(dst, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow([hdr[i] for i in keep])
        for r in it:
            w.writerow([r[i] for i in keep])


def ensure_csv(ba, log):
    csv_p = os.path.join(RAW, f"{ba}_co2_hourly.csv")
    if os.path.exists(csv_p):
        return csv_p
    x = os.path.join(RAW, f"{ba}.xlsx")
    if not os.path.exists(x):
        raise FileNotFoundError(x)
    log(f"extracting CO2 columns of {ba}.xlsx by header name")
    extract_by_name(x, csv_p)
    return csv_p


def within_day_spearman(df, key, sig):
    """Mean Spearman rank correlation (sig vs eia) over groups with exactly 24 hours; constant series skipped."""
    g = df.groupby(key)
    vals, skipped, days = [], 0, 0
    for _, x in g:
        if len(x) != 24:
            continue
        days += 1
        if x[sig].nunique() < 2 or x["eia"].nunique() < 2:
            skipped += 1
            continue
        vals.append(x[sig].rank().corr(x["eia"].rank()))
    return (float(np.nanmean(vals)) if vals else np.nan), days, skipped


def stat(x, ba, period, off):
    r = {"ba": ba, "period": period, "n_hours": int(len(x)), "eia_mean": float(x["eia"].mean())}
    if len(x) < 48:
        return r
    dd = x.set_index("utc")[SIGS + ["eia"]].resample("D").mean().dropna()
    loc = x["utc"] + pd.Timedelta(hours=off) - pd.Timedelta(hours=1)          # local start of the end-of-hour interval
    x = x.assign(uday=x["utc"].dt.floor("D") - pd.Timedelta(hours=0), lday=loc.dt.floor("D"))
    # an end-of-hour stamp 00:00 belongs to the previous UTC day's last hour
    x["uday"] = (x["utc"] - pd.Timedelta(hours=1)).dt.floor("D")
    for s in SIGS:
        r[f"r_hourly_{s}"] = float(np.corrcoef(x[s], x["eia"])[0, 1])
        r[f"bias_{s}"] = float((x[s] - x["eia"]).mean())
        r[f"mae_{s}"] = float((x[s] - x["eia"]).abs().mean())
        r[f"r_daily_{s}"] = float(np.corrcoef(dd[s], dd["eia"])[0, 1]) if len(dd) > 2 else np.nan
        sp, nd, sk = within_day_spearman(x, "uday", s)
        r[f"spearman_utcday_{s}"] = sp
        sp2, nd2, sk2 = within_day_spearman(x, "lday", s)
        r[f"spearman_localday_{s}"] = sp2
    r["n_days_utc"], r["n_days_utc_skipped_ci"] = nd, sk
    r["n_days_local"] = nd2
    r["n_days_daily_r"] = int(len(dd))
    return r


def main():
    smoke = "--smoke" in sys.argv
    ctx = C.Ctx("e1", smoke)
    log = ctx.log
    want = open(os.path.join(ROOT, "research", "P4_PLAN_REV3.md5")).read().split()[0]
    got = C.md5_file(os.path.join(ROOT, "research", "P4_PLAN_REV3.md"))
    if want != got:
        sys.exit("research/P4_PLAN_REV3.md changed after its md5 was written")
    C.verify_frozen()
    log("START e1 smoke=" + str(smoke) + "; P4_PLAN_REV3.md md5 " + got)
    sel, r = select_bas()
    log("selected BAs (largest TRAIN mean generation, MW): " + ", ".join(f"{b} {r[b]:.0f}" for b in sel))
    log("next five by TRAIN mean generation (not used): " + ", ".join(f"{b} {r[b]:.0f}" for b in r.index[NSEL:NSEL + 5]))
    bas = sel[:2] if smoke else sel
    offs = C.sim.ba_offsets()
    d = pd.read_parquet(os.path.join(ROOT, "data", "derived", "ci_hourly.parquet"), filters=[("ba", "in", bas)])
    d["utc"] = pd.to_datetime(d["utc"], utc=True)
    d["ci_direct"] = sum(d["share_" + k].fillna(0) * v for k, v in DIRF.items())
    d["ci_direct_eia"] = sum(d["share_" + k].fillna(0) * v for k, v in DIRF_EIA.items())
    rows, sizes = [], {}
    for ba in bas:
        csv = ensure_csv(ba, log)
        xl = os.path.join(RAW, f"{ba}.xlsx")
        sizes[ba] = {"xlsx_bytes": os.path.getsize(xl) if os.path.exists(xl) else None,
                     "url": f"https://www.eia.gov/electricity/gridmonitor/knownissues/xls/{ba}.xlsx"}
        e = pd.read_csv(csv)
        e["utc"] = pd.to_datetime(e["UTC time"], utc=True)
        e["eia"] = e["CO2 Emissions Intensity for Generated Electricity"] * LB2G
        e = e[["utc", "eia"]].dropna()
        x = d[d["ba"] == ba]
        m = x.merge(e, on="utc", how="inner")
        m = m[(m["ci"].notna()) & (m["gen_total_mw"] > 0)]
        log(f"{ba}: EIA hours {len(e)}, our hours {len(x)}, merged valid {len(m)}")
        yr = m["utc"].dt.tz_convert(None)
        rows.append(stat(m, ba, "ALL", offs[ba]))
        for lab, a, b in PERIODS:
            s = m[(yr >= a) & (yr < pd.Timestamp(b) + pd.Timedelta(days=1))]
            rows.append(stat(s, ba, lab, offs[ba]))
        del m
    tab = pd.DataFrame(rows)
    out_tab = os.path.join(ctx.tab, "e1_validation.csv")
    tab.to_csv(out_tab, index=False)
    L = [("sens.e1.meta.selection_rule", "eight eligible BAs with largest TRAIN mean gen_total_mw (hours with gen>0 and ci valid)"),
         ("sens.e1.meta.n_bas", len(bas)), ("sens.e1.meta.bas", ",".join(bas)),
         ("sens.e1.meta.source", "https://www.eia.gov/electricity/gridmonitor/knownissues/xls/<BA>.xlsx sheet Published Hourly Data"),
         ("sens.e1.meta.signal_build", "ci_hourly.parquet (final)")]
    for b in sel:
        L.append((f"sens.e1.meta.train_mean_gen_mw.{b}", float(r[b])))
        if b in sizes:
            L.append((f"sens.e1.meta.xlsx_bytes.{b}", sizes[b]["xlsx_bytes"]))
    metrics = ["n_hours", "eia_mean"] + [f"{k}_{s}" for s in SIGS for k in ("r_hourly", "bias", "mae", "r_daily", "spearman_utcday",
                                                                         "spearman_localday")] + ["n_days_utc", "n_days_local", "n_days_daily_r"]
    for _, rw in tab.iterrows():
        for mname in metrics:
            if mname in rw and pd.notna(rw[mname]):
                nm = mname
                for s in SIGS[::-1]:
                    if mname.endswith("_" + s):
                        nm = mname[:-len(s) - 1] + "." + s
                        break
                L.append((f"sens.e1.{rw['ba']}.{rw['period']}.{nm}", float(rw[mname])))
    for per in ["ALL", "TRAIN", "DEV", "TEST"]:
        t = tab[tab["period"] == per]
        for s in SIGS:
            for k in ("r_hourly", "bias", "mae", "r_daily", "spearman_utcday", "spearman_localday"):
                c = f"{k}_{s}"
                if c in t:
                    v = t[c].dropna()
                    if len(v):
                        L += [(f"sens.e1.median.{per}.{k}.{s}", float(v.median())), (f"sens.e1.min.{per}.{k}.{s}", float(v.min())),
                              (f"sens.e1.max.{per}.{k}.{s}", float(v.max()))]
    C.write_ledger(ctx, L, "sens.e1.")
    json.dump({"bas": bas, "sizes": sizes, "train_mean_gen_mw": {b: float(r[b]) for b in r.index[:12]}},
              open(os.path.join(ctx.res, "sens_e1.json"), "w"), indent=1)
    pd.set_option("display.width", 250)
    te = tab[tab["period"] == "TEST"]
    log("TEST summary:\n" + te[["ba", "n_hours"] + [f"{k}_{s}" for s in ("ci", "ci_direct") for k in ("r_hourly", "r_daily", "spearman_utcday", "bias")]].round(3).to_string())
    log("ledger " + ctx.ledger_path())
    ctx.footer()


if __name__ == "__main__":
    main()
