"""make_figures_zip.py: figures-only zip (submission/paper_A_figures_code.zip).

src/figures.py (with simcore.py, which Figure 4 imports), the result tables it reads for Figures 1 and 5-13, README.md,
requirements.txt and LICENSE. The input list was taken from a traced run of figures.py on 2026-11-19.
Usage (from paper_A): py -3.14 -I src/paper/make_figures_zip.py
"""
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "submission", "paper_A_figures_code.zip")
TOP = "paper_A_figures/"
INPUTS = ["results/analysis_TEST_PM100_w.json", "results/cap_TEST/summary.json"] + ["tables/" + f for f in (
    "ledger_DEV.csv", "ledger_TEST.csv", "ledger_TEST_nearlimit.csv", "ledger_TEST_posthoc.csv",
    "ledger_TEST_posthoc_armsync.csv", "ledger_TEST_secondary.csv", "ledger_TEST_sens_s1.csv", "ledger_TEST_sens_s2.csv",
    "ledger_TEST_sens_s2b.csv", "ledger_TEST_sens_s3a.csv", "ledger_TEST_sens_s3b.csv", "ledger_TEST_sens_s4.csv",
    "ledger_TEST_sens_shift.csv", "ledger_TEST_sens_x1.csv", "ledger_TEST_sens_x7.csv", "ledger_TEST_sens_x9.csv",
    "ledger_data.csv", "secondary_ba_character_TEST.csv", "secondary_delay.csv", "secondary_forecast_mae.csv",
    "secondary_forecast_mae_summary.csv", "secondary_per_ba_S12.csv", "secondary_retained_share.csv",
    "secondary_spearman_character.csv", "ba_eligibility.csv", "ba_utc_offset.csv")]
# figures.py: neutral names for the output-folder variables and the log file
EDITS = [('"A31_FIG_DIR"', '"FIG_DIR"'), ('"A31_SENS_DIR"', '"SENS_DIR"'), ('"a31_figures.log"', '"figures.log"'),
         ("(default: all 13, SPEC v1 numbering)", "(default: all 13; script numbers, see README.md for the printed numbers)"),
         ("SPEC v1 numbering", "script numbering"), ("# ================================================================= A31 additions: helpers", "# ================================================================= helpers")]
PINS = ["matplotlib==3.10.8", "numba==0.64.0", "numpy==2.4.2", "pandas==2.3.3", "pyarrow==25.0.1"]

README = """# Figures of the manuscript: plotting code

Plotting code for the 14 figures of "Carbon-aware scheduling of HPC batch jobs under runtime uncertainty, imperfect
carbon signals and finite capacity" (under review). Authors: Shlok Goenka and Ganesh Khekare (corresponding author, ganesh.khekare@vit.ac.in),
Vellore Institute of Technology, Vellore, India.

## Run
    pip install -r requirements.txt
    python src/figures.py 1 5 6 7 8 9 10 11 12 13
    python src/cap_sim.py --figure

Output: `figures/Figure_<n>.png` (300 dpi) and `figures/Figure_<n>.pdf` (vector), plus `figures/CAPTIONS.md` and
`figures/FIGURE_DATA.md`, which list the table row behind every plotted number. Every value is read from the tables in
`tables/` and `results/`; no number is typed into the code. Colours are the Okabe-Ito colour-blind-safe palette.

## Script number and printed figure number
| script | printed | content | inputs |
|---|---|---|---|
| 1 | Figure 1 | study design (schematic) | none (illustrative curves, labelled) |
| 2 | Figure 3 | carbon intensity of the 42 grids | derived grid data (not included) |
| 3 | Figure 2 | requested versus actual runtime | derived job traces (not included) |
| 4 | Figure 4 | worked example (ERCO, 12 h slack) | derived grid data and forecasts (not included) |
| 5 to 10 | Figures 5 to 10 | main results | `tables/`, `results/` (included) |
| 11 | Figure 13 | saving against runtime-estimate error | `tables/` (included) |
| 12 | Figure 11 | interval types and robustness variants | `tables/` (included) |
| 13 | Figure 12 | frozen analysis variants | `tables/` (included) |
| `cap_sim.py --figure` | Figure 14 | capacity-aware replay | `results/cap_TEST/summary.json` (included) |

Script figures 2 to 4 read the derived grid data, job traces and forecasts (about 140 MB; the KIT FH2 job data may not
be redistributed). The full pipeline that writes them is in the repository https://github.com/shlokDS16/carbon-aware-hpc-delay-replay.
Run from this folder, the commands above rebuild the other eleven figures; they match the submitted figures pixel for pixel.

## Licence
Code: MIT (`LICENSE`). Tables: CC BY 4.0.
"""


def main():
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("figures.py", "simcore.py", "simulate.py", "cap_core.py", "cap_sim.py"):
            with open(os.path.join(ROOT, "src", f), encoding="utf-8", newline="") as fh:
                t = fh.read()
            if f == "figures.py":
                for old, new in EDITS:
                    if old not in t:
                        sys.exit("edit target not found: " + old)
                    t = t.replace(old, new)
            if re.search(r"(?i)[a-z]:[\\/]users[\\/]|\b(codex|claude|owner)\b|\bA31\b", t):
                sys.exit("internal reference left in " + f)
            z.writestr(TOP + "src/" + f, t.encode("utf-8"))
        for rel in INPUTS:
            z.write(os.path.join(ROOT, rel), TOP + rel)
        z.writestr(TOP + "README.md", README)
        z.writestr(TOP + "requirements.txt", "\n".join(PINS) + "\n")
        z.write(os.path.join(ROOT, "submission", "repo_files", "LICENSE"), TOP + "LICENSE")
    with zipfile.ZipFile(OUT) as z:
        n = len(z.namelist())
    print("%s: %d files, %d bytes" % (OUT, n, os.path.getsize(OUT)))


if __name__ == "__main__":
    main()
