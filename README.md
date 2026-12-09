# Carbon-aware delay scheduling of HPC batch jobs: replay code, ledgers and pre-registration

Code and small result files for the manuscript "Carbon-aware scheduling of HPC batch jobs under runtime uncertainty, imperfect carbon signals and finite capacity" (manuscript under review).
The raw data are not included. Licences of the inputs: EIA-930 (U.S. Energy Information Administration, public domain), PM100 and F-DATA
(CC BY 4.0), KIT ForHLR II workload log (Parallel Workloads Archive; citation request, see the manuscript).

- `src/`: pipeline (EIA-930 download and cleaning, job-trace preparation, forecasters, simulator, analysis, post-hoc and sensitivity scripts, figures).
- `tables/`: result ledgers (`ledger_*.csv`, one row per reported number) and table sources.
- `results/`: small JSON and CSV results (simulation arrays are not included).
- `research/`: pre-registration (`PREREG.md` with its md5 file), deviations, plans and checksums.
- `paper/ledger_used.csv`: every number in the manuscript with its source row.
- `SHA256SUMS.txt` (archive zip only): SHA-256 of every other file in the zip.

## Reproduce
1. Archive zip only: check the files with `sha256sum -c SHA256SUMS.txt` (run in the unzipped folder).
2. Every number in the manuscript is a row of `paper/ledger_used.csv`, which names the ledger and the result file it comes from.
3. Full rerun: obtain the inputs (EIA-930 with `bash src/download_eia930.sh`; PM100, F-DATA and the KIT FH2 log from the sources cited
   in the manuscript), then run the commands in `research/RUN_COMMANDS.md` in order (Python 3.14; package versions in `research/ENVIRONMENT.txt`).
4. `py src/rebuild_ledgers.py` rebuilds the frozen test ledgers and checks them for exact equality. It reads the simulation arrays
   (`results/sim_TEST*`, about 1.3 GB) that step 3 writes; they are not included because of their size and are available from the
   corresponding author on request.

Authors: Shlok Goenka and Ganesh Khekare, School of Computer Science and Engineering, Vellore Institute of Technology, Vellore, India.
Contact: Ganesh Khekare, ganesh.khekare@vit.ac.in (corresponding author).

## License
Code (`src/`): MIT License (`LICENSE`). Result ledgers, small result files and documentation (`tables/`, `results/`, `research/`, `paper/`): CC BY 4.0 (`LICENSE-DATA`).
