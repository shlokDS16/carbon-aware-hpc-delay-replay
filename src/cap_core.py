"""Node-capacity queue simulator: FCFS with EASY backfilling on requested walltime (numba).

Jobs are indexed in priority order (index 0 = highest priority = earliest submission). A job enters the queue at its
eligible time elig[j] (its submit time for run-now, its planned start for a carbon-aware arm) and starts at the first
scheduling pass at which the EASY rule lets it start:
  1. start queued jobs from the head while the head fits in the free nodes;
  2. if the head does not fit, reserve for it the earliest time (shadow time) at which enough nodes are free, assuming
     every running job ends at its requested end (start + requested walltime, or now if overdue);
  3. scan the rest of the queue in priority order (at most `depth` jobs) and start every job that fits in the free
     nodes and either ends, by its requested walltime, before the shadow time or uses only nodes the head does not
     need at the shadow time.
A job holds its nodes for its actual runtime. Scheduling passes run at every arrival and completion time.
See research/P5_PLAN_REV4.md.
"""
import numpy as np
from numba import njit


@njit(cache=True)
def _heap_push(hk, hj, hn, key, job):
    i = hn
    hk[i] = key
    hj[i] = job
    while i > 0:
        p = (i - 1) // 2
        if hk[p] <= hk[i]:
            break
        hk[p], hk[i] = hk[i], hk[p]
        hj[p], hj[i] = hj[i], hj[p]
        i = p
    return hn + 1


@njit(cache=True)
def _heap_pop(hk, hj, hn):
    job = hj[0]
    hn -= 1
    hk[0] = hk[hn]
    hj[0] = hj[hn]
    i = 0
    while True:
        l = 2 * i + 1
        if l >= hn:
            break
        c = l
        if l + 1 < hn and hk[l + 1] < hk[l]:
            c = l + 1
        if hk[i] <= hk[c]:
            break
        hk[c], hk[i] = hk[i], hk[c]
        hj[c], hj[i] = hj[i], hj[c]
        i = c
    return job, hn


@njit(cache=True)
def _bisect_right_f(a, n, x):
    lo, hi = 0, n
    while lo < hi:
        m = (lo + hi) // 2
        if x < a[m]:
            hi = m
        else:
            lo = m + 1
    return lo


@njit(cache=True)
def _bisect_left_i(a, n, x):
    lo, hi = 0, n
    while lo < hi:
        m = (lo + hi) // 2
        if a[m] < x:
            lo = m + 1
        else:
            hi = m
    return lo


@njit(cache=True)
def simulate(elig, nodes, r_act, r_req, capacity, depth):
    """Return start times [n]. Arrays are in priority order; nodes must all be <= capacity."""
    n = elig.shape[0]
    start = np.full(n, np.nan)
    order = np.argsort(elig, kind="mergesort")          # arrival order; ties keep priority order
    queue = np.empty(n, np.int64)                       # queued job indices, ascending = priority order
    qn = 0
    rk = np.empty(n, np.float64)                        # running jobs sorted by requested end
    rj = np.empty(n, np.int64)
    rn = 0
    hk = np.empty(n, np.float64)                        # completion heap (actual end)
    hj = np.empty(n, np.int64)
    hn = 0
    free = capacity
    ia = 0
    done = 0
    started_flag = np.zeros(n, np.bool_)
    while done < n:
        t_arr = elig[order[ia]] if ia < n else np.inf
        t_end = hk[0] if hn > 0 else np.inf
        t = t_arr if t_arr < t_end else t_end
        # completions
        while hn > 0 and hk[0] <= t:
            j, hn = _heap_pop(hk, hj, hn)
            free += nodes[j]
            key = start[j] + r_req[j]
            p = _bisect_right_f(rk, rn, key) - 1
            while rj[p] != j:
                p -= 1
            for q in range(p, rn - 1):
                rk[q] = rk[q + 1]
                rj[q] = rj[q + 1]
            rn -= 1
            done += 1
        # arrivals
        while ia < n and elig[order[ia]] <= t:
            j = order[ia]
            p = _bisect_left_i(queue, qn, j)
            for q in range(qn, p, -1):
                queue[q] = queue[q - 1]
            queue[p] = j
            qn += 1
            ia += 1
        # 1. start from the head
        h = 0
        while h < qn and nodes[queue[h]] <= free:
            j = queue[h]
            start[j] = t
            free -= nodes[j]
            hn = _heap_push(hk, hj, hn, t + r_act[j], j)
            key = t + r_req[j]
            p = _bisect_right_f(rk, rn, key)
            for q in range(rn, p, -1):
                rk[q] = rk[q - 1]
                rj[q] = rj[q - 1]
            rk[p] = key
            rj[p] = j
            rn += 1
            h += 1
        if h > 0:
            for q in range(h, qn):
                queue[q - h] = queue[q]
            qn -= h
        if qn == 0:
            continue
        # 2. shadow time for the blocked head
        need = nodes[queue[0]]
        acc = free
        shadow = np.inf
        extra = 0
        for k in range(rn):
            acc += nodes[rj[k]]
            if acc >= need:
                shadow = rk[k] if rk[k] > t else t
                extra = acc - need
                break
        # 3. backfill
        nb = 0
        lim = qn if depth <= 0 else min(qn, depth + 1)
        for s in range(1, lim):
            if free <= 0:
                break
            j = queue[s]
            w = nodes[j]
            if w > free:
                continue
            ends_before = t + r_req[j] <= shadow
            if ends_before or w <= extra:
                if not ends_before:
                    extra -= w
                start[j] = t
                started_flag[j] = True
                free -= w
                hn = _heap_push(hk, hj, hn, t + r_act[j], j)
                key = t + r_req[j]
                p = _bisect_right_f(rk, rn, key)
                for q in range(rn, p, -1):
                    rk[q] = rk[q - 1]
                    rj[q] = rj[q - 1]
                rk[p] = key
                rj[p] = j
                rn += 1
                nb += 1
        if nb > 0:
            w_ = 0
            for q in range(qn):
                j = queue[q]
                if not started_flag[j]:
                    queue[w_] = j
                    w_ += 1
            qn = w_
    return start


def busy_node_hours(start, r_act, nodes, t0, t1):
    """Node-hours inside [t0, t1) of jobs running over [start, start + r_act)."""
    a = np.clip(start, t0, t1)
    b = np.clip(start + r_act, t0, t1)
    return float(np.sum(nodes * (b - a)))


def max_concurrent_nodes(start, r_act, nodes):
    """Peak sum of nodes over time (event sweep); ends before starts at equal times."""
    t = np.concatenate([start, start + r_act])
    d = np.concatenate([nodes, -nodes]).astype(np.int64)
    o = np.lexsort((d, t))
    return int(np.max(np.cumsum(d[o])))


def _selftest():
    rng = np.random.default_rng(1)
    # infinite capacity: every job starts at its eligible time
    n = 5000
    e = np.sort(rng.uniform(0, 500, n))
    nd = rng.integers(1, 64, n)
    ra = rng.uniform(0.02, 20, n)
    rq = ra * rng.uniform(1, 5, n)
    s = simulate(e, nd, ra, rq, int(nd.sum()) + 1, 0)
    assert np.array_equal(s, e), "infinite capacity must start every job at its eligible time"
    # finite capacity: invariants
    C = 256
    s = simulate(e, nd, ra, rq, C, 0)
    assert np.all(np.isfinite(s)) and np.all(s >= e - 1e-12)
    assert max_concurrent_nodes(s, ra, nd) <= C, "capacity exceeded"
    # FCFS without backfilling opportunity: equal widths = whole machine, so order is preserved
    s2 = simulate(e[:200], np.full(200, C), ra[:200], rq[:200], C, 0)
    assert np.all(np.diff(s2) >= 0) and np.allclose(s2[1:], np.maximum(e[1:200], s2[:-1] + ra[:199]))
    # tiny hand case: C=4; A(4 nodes,2h) at 0; B(4,1h) at 0.1; C(1,0.5h req 0.5) at 0.2 cannot backfill (no free)
    s3 = simulate(np.array([0.0, 0.1, 0.2]), np.array([4, 4, 1]), np.array([2.0, 1.0, 0.5]),
                  np.array([2.0, 1.0, 0.5]), 4, 0)
    assert np.allclose(s3, [0.0, 2.0, 3.0]), s3
    # backfill case: C=4; A(3,2h) at 0; B(4,1h) at 0.1 waits (shadow 2.0); C(1, req 1h) at 0.2 backfills (ends 1.2<2)
    s4 = simulate(np.array([0.0, 0.1, 0.2]), np.array([3, 4, 1]), np.array([2.0, 1.0, 1.0]),
                  np.array([2.0, 1.0, 1.0]), 4, 0)
    assert np.allclose(s4, [0.0, 2.0, 0.2]), s4
    # no backfill that would delay the head: C(1, req 3h) would end after the shadow and the head needs all 4 nodes
    s5 = simulate(np.array([0.0, 0.1, 0.2]), np.array([3, 4, 1]), np.array([2.0, 1.0, 1.0]),
                  np.array([2.0, 1.0, 3.0]), 4, 0)
    assert np.allclose(s5, [0.0, 2.0, 3.0]), s5
    print("cap_core selftest ok")


if __name__ == "__main__":
    _selftest()
