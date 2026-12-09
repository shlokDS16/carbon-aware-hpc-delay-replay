"""make_code_zip.py: code-only zip for the journal upload (submission/paper_A_code.zip).

Python sources of the pipeline (src/*.py), the EIA-930 download script and the emission-factor table, plus README.md,
requirements.txt, LICENSE (MIT) and CITATION.cff. No result files, ledgers, plans or manuscript tooling (src/paper).
The five frozen scripts are copied byte for byte so their md5 still matches the pre-registration.
Usage (from paper_A): py -3.14 -I src/paper/make_code_zip.py
"""
import hashlib
import os
import re
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(ROOT, "src")
OUT = os.path.join(ROOT, "submission", "paper_A_code.zip")
TOP = "carbon-aware-hpc-delay-replay/"
FROZEN = {"simcore.py": "e1032a51dfa070b9787b490936050ef4", "simulate.py": "1ede008932d484fff6753ce5f9345bbb",
          "analyze.py": "8178e63f4d6d09023836c4c3bee2efdc", "forecast.py": "3cc0e9ca068eaa35077c2be89acaba6b",
          "prep_jobs.py": "6a1fc5cb5d05649ce2f8acc99c28357d"}
# internal planning references in comments of non-frozen files (meaningless outside the project folder)
EDITS = {
    "clean_ci.py": [("  # D0003: 0.90 per period (was 0.95)", "  # 0.90 per period (was 0.95)")],
    "posthoc_inference.py": [("(panel decision D0016, research/PANEL_DECISIONS.md section C)", "(fixed before they were run)")],
    "sens_s5.py": [("tuned forecasters (owner rule 12), exactly as", "tuned forecasters, exactly as")],
}
PINS = ["lightgbm==4.7.0", "matplotlib==3.10.8", "numpy==2.4.2", "openpyxl==3.1.5", "pandas==2.3.3", "pyarrow==25.0.1",
        "scipy==1.17.1"]

README = """# Carbon-aware delay scheduling of HPC batch jobs: replay code

Python code for the manuscript "Carbon-aware scheduling of HPC batch jobs under runtime uncertainty, imperfect
carbon signals and finite capacity" (under review). Authors: Shlok Goenka and Ganesh Khekare (corresponding author, ganesh.khekare@vit.ac.in),
School of Computer Science and Engineering, Vellore Institute of Technology, Vellore, India.

## Requirements
Python 3.14 and the packages in `requirements.txt` (`pip install -r requirements.txt`).

## Inputs (not included)
- EIA-930 hourly balancing-authority data (public domain): `bash src/download_eia930.sh` (run from this folder).
- PM100 and F-DATA job traces (CC BY 4.0) and the KIT ForHLR II log (Parallel Workloads Archive): see the Data
  availability section of the manuscript for the sources.

## Pipeline (run from this folder, in this order)
| step | script |
|---|---|
| carbon-intensity series and cleaning | `src/extract_eia_co2.py`, `src/build_ci.py`, `src/clean_ci.py`, `src/validate_eia_ci.py`, `src/schema_check_ci.py`, `src/data_ledger.py` |
| job traces | `src/prep_jobs.py` |
| forecasts (LightGBM and baselines) | `src/forecast.py`, leakage check `src/forecast_leakcheck.py` |
| replay simulation | `src/simulate.py` (core in `src/simcore.py`) |
| inference (block bootstrap, Holm, Shapley split) | `src/analyze.py`, `src/posthoc_inference.py`, `src/posthoc_arm_sync.py`, `src/posthoc_impact.py` |
| secondary and robustness analyses | `src/secondary.py`, `src/sens_*.py` (tests: `src/sens_smoke_tests.py`, `src/sens_x_tests.py`) |
| capacity-aware replay (batch queue, EASY backfilling; Figure 14) | `src/cap_sim.py` (core in `src/cap_core.py`) |
| figures | `src/figures.py` |
| ledger rebuild check | `src/rebuild_ledgers.py` |

Scripts that take options list them with `--help`; the others run without arguments. The test-period replay (`--period TEST`) and the robustness scripts check
the frozen pre-registration and analysis plans (`research/*.md` with their `.md5` files) before they run; those files,
the result ledgers and the run commands are in the repository https://github.com/shlokDS16/carbon-aware-hpc-delay-replay. Copy its
`research/` folder next to `src/` to run the test period. The development period runs without them.

## Licence
MIT (`LICENSE`).
"""


def main():
    files = []
    for f in sorted(os.listdir(SRC)):
        p = os.path.join(SRC, f)
        if os.path.isfile(p) and f.endswith((".py", ".sh", ".csv")):
            files.append((p, "src/" + f))
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for p, arc in files:
            with open(p, "rb") as fh:
                data = fh.read()
            name = os.path.basename(p)
            if name in FROZEN:
                if hashlib.md5(data).hexdigest() != FROZEN[name]:
                    sys.exit("frozen file changed: " + name)
            for old, new in EDITS.get(name, []):
                t = data.decode("utf-8")
                if old not in t:
                    sys.exit("edit target not found in %s: %s" % (name, old))
                data = t.replace(old, new).encode("utf-8")
            t = data.decode("utf-8", "replace")
            if re.search(r"(?i)[a-z]:[\\/]users[\\/]|\b(codex|claude|owner)\b|\bD00\d\d\b", t):
                sys.exit("internal reference left in " + name)
            z.writestr(TOP + arc, data)
        z.writestr(TOP + "README.md", README)
        z.writestr(TOP + "requirements.txt", "\n".join(PINS) + "\n")
        for f in ("LICENSE", "CITATION.cff"):
            with open(os.path.join(ROOT, "submission", "repo_files", f), "rb") as fh:
                z.writestr(TOP + f, fh.read())
    with zipfile.ZipFile(OUT) as z:
        n = len(z.namelist())
    print("%s: %d files, %d bytes" % (OUT, n, os.path.getsize(OUT)))


if __name__ == "__main__":
    main()
