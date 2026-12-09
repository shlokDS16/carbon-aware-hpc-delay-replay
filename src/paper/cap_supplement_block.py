"""cap_supplement_block.py: writes the capacity-aware replay block of paper/sections/S_supplement.tmpl.tex.

Inserts (or replaces) the text between the markers "% >>> CAP BLOCK" and "% <<< CAP BLOCK" before
"\\subsection{All cells}", and the registry row after the X9 row. Every number is a <<key|fmt>> placeholder of
tables/ledger_TEST_cap.csv; a retained-share key that the ledger does not hold (capacity-free interval includes zero)
is written as "n/r". Usage (from paper_A): python src/paper/cap_supplement_block.py
"""
import io
import os

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SUPP = os.path.join(ROOT, "paper", "sections", "S_supplement.tmpl.tex")
LED = os.path.join(ROOT, "tables", "ledger_TEST_cap.csv")
BS = chr(92)
START, END = "% >>> CAP BLOCK", "% <<< CAP BLOCK"
TRACES = [("PM100", "PM100"), ("FDATA", "F-DATA"), ("KIT_FH2", "KIT FH2")]
CAPS = [("inf", "no limit"), ("real", "real"), ("r0.50", "load 0.50"), ("r0.70", "load 0.70"), ("r0.80", "load 0.80"),
        ("r0.90", "load 0.90")]


def main():
    keys = set(pd.read_csv(LED, usecols=["key"])["key"])

    def k(key, fmt):
        if key not in keys:
            if ".retained" in key:
                return "n/r"
            raise SystemExit("missing ledger key " + key)
        return "<<%s|%s>>" % (key, fmt)

    def st(tr, c, arm, stat, fmt):
        return k("cap.%s.S12.%s.%s.%s" % (tr, c, arm, stat), fmt)

    def ci(tr, c, arm, stat, fmt):
        a, b = st(tr, c, arm, stat + "_lo", fmt), st(tr, c, arm, stat + "_hi", fmt)
        return "n/r" if "n/r" in (a, b) else "(%s, %s)" % (a, b)

    rows = []
    for tr, name in TRACES:
        for j, (c, cname) in enumerate(CAPS):
            lead = name if j == 0 else ""
            if c == "inf":
                nodes, load, clip, kept_d, kept_o, rn = "", "", "", "", "", "0"
                kept_d_ci = ""
            else:
                nodes = k("cap.%s.C.%s" % (tr, c), "int")
                load = k("cap.%s.rho.%s" % (tr, c), ".2f")
                clip = k("cap.%s.clip_share.%s" % (tr, c), "pct2")
                kept_d = st(tr, c, "lgbm|req", "retained", "pct0")
                kept_d_ci = ci(tr, c, "lgbm|req", "retained", "pct0")
                kept_o = st(tr, c, "oracle|act", "retained", "pct0")
                rn = k("cap.%s.%s.runnow.delay" % (tr, c), ".2f")
            cells = [lead, cname, nodes, load, clip, st(tr, c, "lgbm|req", "saving", "pct2"), kept_d,
                     st(tr, c, "lgbm|pred", "saving", "pct2"), st(tr, c, "oracle|act", "saving", "pct2"), kept_o, rn,
                     st(tr, c, "lgbm|req", "delay", ".1f"), st(tr, c, "lgbm|req", "delay_extra", ".1f")]
            rows.append(" & ".join(cells) + " " + BS + BS)
            cells2 = ["", "", "", "", "", ci(tr, c, "lgbm|req", "saving", "pct2"), kept_d_ci, "", "", "", "",
                      ci(tr, c, "lgbm|req", "delay", ".1f"), ci(tr, c, "lgbm|req", "delay_extra", ".1f")]
            rows.append(" & ".join(cells2) + " " + BS + BS)
        rows.append(BS + "addlinespace")
    rows = rows[:-1]
    head = ("Trace & Capacity & Nodes & Load & Clipped & $D$ saving & $D$ kept & Pred.\\ saving & Oracle saving & "
            "Oracle kept & Run-now wait (h) & $D$ delay (h) & $D$ added (h) " + BS + BS)
    block = [
        START,
        BS + r"subsection{Capacity-aware replay (exploratory)}\label{sec:S:capacity}",
        "",
        BS + r"emph{Exploratory; plan \texttt{P5\_\allowbreak{}PLAN\_\allowbreak{}REV4.md}; ledger \texttt{ledger\_\allowbreak{}TEST\_\allowbreak{}cap.csv}; 12 h slack; intervals resample episodes (Section~\ref{sec:method:capacity}).} "
        "Table~" + BS + "ref{tabS:capacity} gives every capacity of the replay with a batch queue. The saving is against run-now at the same capacity, "
        "the kept share divides it by the capacity-free saving of the same arm on the same jobs, and the added delay is the mean delay of $D$ minus that of run-now. "
        "The clipped share is the share of node-hours lost when a job wider than the machine runs on all its nodes. "
        "Recorded waits in the scored weeks were " + k("cap.PM100.recorded.wait_mean", ".1f") + " h on average on PM100 (95th percentile "
        + k("cap.PM100.recorded.wait_p95", ".1f") + " h, " + k("cap.PM100.recorded.n", "int") + " jobs) and "
        + k("cap.KIT_FH2.recorded.wait_mean", ".1f") + " h on KIT FH2 (95th percentile " + k("cap.KIT_FH2.recorded.wait_p95", ".1f")
        + " h, " + k("cap.KIT_FH2.recorded.n", "int") + " jobs).",
        "",
        BS + "begin{table}[tbp]",
        BS + "centering",
        BS + "scriptsize",
        BS + "setlength{" + BS + "tabcolsep}{2.5pt}",
        BS + r"caption{Capacity-aware replay at 12 h slack (exploratory). Second row of each capacity: 95\,\% interval over episodes. n/r: not reported because the capacity-free interval includes zero.}\label{tabS:capacity}",
        BS + "resizebox{" + BS + "textwidth}{!}{%",
        BS + "begin{tabular}{@{}llrrrrrrrrrrr@{}}",
        BS + "toprule",
        head,
        BS + "midrule",
    ] + rows + [BS + "bottomrule", BS + "end{tabular}}", BS + "end{table}", END, ""]
    text = "\n".join(block)
    reg = ("CAP & Capacity-aware replay (first-come, first-served with EASY backfilling at real and synthetic node counts) "
           "& exploratory & P5" + BS + "_" + BS + "allowbreak{}PLAN" + BS + "_" + BS + "allowbreak{}REV4 & " + BS + "texttt{cap" + BS
           + "_" + BS + "allowbreak{}sim.py}; " + BS + "texttt{ledger" + BS + "_" + BS + "allowbreak{}TEST" + BS + "_" + BS
           + "allowbreak{}cap.csv} " + BS + BS)

    with io.open(SUPP, encoding="utf-8", newline="") as fh:
        t = fh.read()
    if START in t:
        a, b = t.index(START), t.index(END) + len(END) + 1
        t = t[:a] + text + t[b:]
    else:
        anchor = BS + "subsection{All cells}"
        assert t.count(anchor) == 1
        t = t.replace(anchor, text + "\n" + anchor)
    if "CAP & Capacity-aware replay" not in t:
        lines = t.split("\n")
        i = next(n for n, ln in enumerate(lines) if ln.startswith("X9 & Capacity-capped replay"))
        lines.insert(i + 1, reg)
        t = "\n".join(lines)
    assert chr(13) not in t
    with io.open(SUPP, "w", encoding="utf-8", newline="") as fh:
        fh.write(t)
    print("capacity block written:", len(rows), "table rows")


if __name__ == "__main__":
    main()
