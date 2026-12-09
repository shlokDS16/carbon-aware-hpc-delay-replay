# P5 plan, revision 4: capacity-aware replay (frozen before any capacity result)

Written 2026-12-09 16:15 IST by the controller (Opus) after D0045. Status: post-freeze, exploratory extension of the
frozen study (PREREG.md md5 cfe984017ef7c790d851bfa2f519fde3 and all frozen scripts unchanged). Deviation rows 16+.
Only timing runs of the queue core (run-now, no emissions, no carbon outcome) were made before this freeze.

## 1. Question
Every frozen result is per job and capacity-free: a delayed job starts exactly at its planned start
(`src/simcore.py:38`). This extension asks how much of the emissions saving of carbon-aware delay survives when jobs
compete for a finite number of nodes under a standard batch scheduler, and what it costs in waiting time.

## 2. Workload and placement
- Jobs: `data/derived/jobs.parquet`. Simulated population (occupies nodes): every job of the trace with r_act_h > 0,
  r_req_h > 0 and nodes >= 1, in every state (failed, timed-out and cancelled jobs also hold nodes). Power weight
  power_w / 1000 kW, missing power = 1 kW per job (frozen convention; all of KIT FH2).
- Scored population (emissions and waits are reported on it): the frozen scored set, i.e. state COMPLETED,
  1/60 <= r_act_h <= 72, 0 < r_req_h <= 72, submitted inside the scored week, and planner window of 98 hourly
  intervals usable (the `ok` rule of `simulate.place_jobs`). Jobs outside it still occupy nodes.
- Episodes: E = 10 per trace. An episode is a scored week of 7 days that starts at a trace-local midnight D, with
  3 days of burn-in arrivals before D and 3 days of cool-down arrivals after D + 7 d; all arrivals in
  [D - 3 d, D + 10 d) are simulated, only those in [D, D + 7 d) are scored. Candidates: D = start of a coverage block
  + 3 d, then every 14 d while [D - 3 d, D + 10 d) stays inside the block. Coverage blocks: PM100 and KIT FH2 one
  block each, [first submission, last submission] in trace-local time (Europe/Rome, Europe/Berlin); F-DATA one block per
  calendar month of its five monthly files (2021-04, 2023-01, 2023-04, 2023-07, 2023-10, Asia/Tokyo; the few
  spill-over rows in other months are not used). The 10 episodes are the candidates at indices
  round(linspace(0, n_candidates - 1, 10)) of the chronologically sorted list.
- Placement on the TEST year: episode e (chronological) is mapped to anchor T_e = 2025-07-08 + 35 e days
  (e = 0..9, the last scored week starts on or after 2026-05-19, leaving at least 30 days of signal for queues and
  runtimes). The scored week starts at the first BA-local (standard time, frozen offsets) midnight on or after T_e with
  the same weekday as D. A job submitted at trace-local time x is placed at that BA-local start + (x - D), so local
  weekday and clock time are kept as in the frozen replay, and relative arrival times inside an episode are the same in
  every BA (the run-now queue is therefore BA-independent).

## 3. Cluster and scheduler
- Capacity in nodes; a job holds `nodes` whole nodes for its actual runtime. Node sharing, islands, partitions and
  GPUs are not modelled.
- Real node counts (verified 2026-12-09): Marconi100 980 (distinct node identifiers 0-979 in the PM100 job table;
  M100 ExaData paper, doi:10.1038/s41597-023-02174-3: "980+ computing nodes"); ForHLR II 1,173 (SWF header of the
  Parallel Workloads Archive log: 1,152 compute + 21 visualisation nodes); Fugaku 158,976 (RIKEN R-CCS "About
  Fugaku" page). F-DATA records the whole Fugaku workload of each month, so the real count is used.
- Headroom grid (fixed now): offered load L = sum(nodes x r_act) of all simulated jobs of the trace's 10 episode
  spans / (10 x 13 x 24 h). Capacities C_rho = ceil(L / rho) for rho in {0.50, 0.70, 0.80, 0.90}, plus the real
  count ("real"), plus infinity ("inf", no queue). A job wider than C runs on all C nodes (width clipped; the clipped
  node-hour share is reported per trace and capacity).
- Scheduler: FCFS with EASY backfilling (Lifka 1995, doi:10.1007/3-540-60153-8_35; Mu'alem and Feitelson 2001):
  queue priority = submission order; reservation for the queue head from requested walltimes; the whole queue is
  scanned for backfilling; actual runtime ends a job. Code `src/cap_core.py` (numba).
- Policies: a job enters the queue at its eligible time: submission (run-now) or its planned start from the frozen
  planner `simcore.plan_start` with the frozen signals (`fc_window` LightGBM, `window_signal_actual` oracle). No
  re-planning: a job that finds no free nodes waits in the queue. The policy applies to every simulated job.
- Arms: runnow; D = lgbm|req (deployable); lgbm|pred (history runtime prediction); oracle|act (perfect signal and
  runtime). Slack S = 12 h at every capacity; S = 6 and 24 h at "real" and rho = 0.80.

## 4. Grid side and BAs
- TEST-year signal and forecasts of the frozen study (`simulate.load_ba`, `load_fc`, `fc_window`); BA standard-time
  offsets from `tables/ba_utc_offset.csv`.
- PM100 and KIT FH2: all 42 eligible BAs. F-DATA: 14 BAs, positions 0, 3, 6, ..., 39 of the alphabetically sorted
  eligible list (rule fixed before results; full-scale Fugaku queues of about 0.4 million jobs per episode cost about
  15 min per BA).

## 5. Outcomes (scored population, pooled over BAs and episodes; ratios of sums)
1. saving(arm, C, S) = 1 - sum E_arm,C / sum E_runnow,C (same capacity; E = power-weighted realised emissions).
2. saving at C = inf on the same jobs, and retained share = saving(C) / saving(inf); reported only where the interval
   of saving(inf) excludes 0, otherwise the loss saving(inf) - saving(C) in pp is reported alone.
3. Waiting: mean and 95th percentile of the total delay start - submit (h) and of the queue wait start - eligible (h);
   mean bounded slowdown max(1, (start - submit + r_act) / max(r_act, 10 s)).
4. Utilisation in the scored week: busy node-hours of all simulated jobs inside [D, D + 7 d) / (C x 168 h).
5. Run-now emissions under capacity relative to run-now without capacity (diagnostic).
6. Per-BA counts: BAs with saving(D, C, 12) > 0.
Intervals: synchronised episode bootstrap: resample the 10 episodes with replacement, the same draws for every BA,
arm, capacity and slack; B = 2000, seed 20261209, 95 % percentile intervals. With 10 clusters the intervals are
approximate; this is stated. No hypothesis test, no multiplicity correction: all results are exploratory.
Headline numbers: PM100, D, S = 12 h: retained share at "real" and at rho = 0.80 and 0.90, and the mean total delay.

## 6. Checks (all must pass before any number is reported)
1. `src/cap_core.py` self-test (hand cases, FCFS order with whole-machine jobs, no backfill that delays the head).
2. C = inf: every job starts at its eligible time (exact equality), for every episode, arm and BA.
3. Frozen reproduction: with the frozen placement (`simulate.place_jobs`, frozen RNG, replicate 0) and C = inf, the
   capacity code path reproduces the frozen `results/sim_TEST/<trace>/<BA>.npz` per-day power-weighted sums of runnow,
   lgbm|req, lgbm|pred and oracle|act at S = 6, 12, 24 for two BAs per trace within relative 1e-6.
4. Conservation: sum(nodes x r_act) is identical for every arm and capacity of an episode, and equals the busy
   node-hours integrated over the whole simulated timeline.
5. Causality: start >= eligible >= submit for every job; peak concurrent nodes <= C.
6. Signal range: every realised run ends inside the signal array; the share of scored runs that touch an unusable
   (filled) hour is reported.
A failed check stops the run; if the simulator cannot be validated, the paper states the capacity replay as not done.

## 7. Outputs
`src/cap_sim.py` (driver and analysis), `results/cap_TEST/` (per trace and BA npz, checks json, summary json),
`tables/ledger_TEST_cap.csv` (one key per number; added to `fill_ledger.py` LEDGER_FILES), one figure (saving and
mean delay against headroom 1 - rho, per trace, D and oracle, S = 12 h), deviation rows 16+ in
`research/PREREG_DEVIATIONS.md`.
