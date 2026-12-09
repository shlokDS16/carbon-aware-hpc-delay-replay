"""I1 (post-freeze, exploratory): S1 workload-sample inference with more outer draws.

Binding plan: research/P4_PLAN_REV3.md item I1 (md5 7dad2130dd211de0008e89b946d67ad3). Runs src/sens_s1.py unchanged
(same statistics, same seed scheme FIRST_SEED + m, B = 200 inner, 20,000 jobs per BA, S = 12 h) with a larger --n-outer,
and only redirects outputs: intermediate files go to results/sens_i1_work/ (so the 30-draw S1 files stay untouched), the ledger
is tables/ledger_TEST_sens_i1.csv, the log is logs/sens_i1.log, and keys are renamed sens.s1. -> sens.i1. plus sens.i1.n_outer.
The original-users control is skipped (already done in S1: keys sens.s1ctl.*, 30 draws; it is not re-run).
Usage: py src/sens_i1.py --n-outer 200 --workers 2 [--smoke --bas CISO,ERCO --n-jobs 2000 --B 50 --n-outer 2]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sens_common as C  # noqa: E402
import sens_s1 as S1  # noqa: E402

_Base = C.Ctx
_orig_write = C.write_ledger


class CtxI1(_Base):
    def __init__(self, sid, smoke=False):
        super().__init__("i1", smoke)
        self.res = os.path.join(C.ROOT, "results", "_smoke_sens_i1" if smoke else "sens_i1_work")
        self.tab = self.res if smoke else os.path.join(C.ROOT, "tables")
        os.makedirs(self.res, exist_ok=True)


def write_ledger_i1(ctx, rows, replace_prefix):
    n = S1.__dict__.get("N_OUTER_ARG")
    rows = [(k.replace("sens.s1.", "sens.i1.", 1) if k.startswith("sens.s1.") else k, v) for k, v in rows]
    rows.append(("sens.i1.n_outer", n))
    _orig_write(ctx, rows, "sens.i1.")


if __name__ == "__main__":
    if "--no-control" not in sys.argv:
        sys.argv.append("--no-control")
    if "--n-outer" in sys.argv:
        S1.N_OUTER_ARG = int(sys.argv[sys.argv.index("--n-outer") + 1])
    else:
        S1.N_OUTER_ARG = 30
    C.Ctx = CtxI1
    C.write_ledger = write_ledger_i1
    S1.main()
