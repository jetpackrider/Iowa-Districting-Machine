#!/usr/bin/env python3
"""
iowa_redistrict.py -- draw a legal Iowa congressional map for any district count.

Iowa is the rare state where congressional redistricting is a clean combinatorial
problem: counties are never split, so a map is just a partition of the 99 counties.
The rules enforced here are the binding ones from Iowa Code chapter 42 and the
Iowa Constitution:

  whole counties      counties are never divided        (Iowa Const. art. III)
  contiguity          s.42.4(2) -- counties that meet ONLY at a corner point are
                      not contiguous, so the adjacency graph is rook, not queen.
                      72 of Iowa's 294 touching county pairs are corner-only.
  population equality s.42.4(1) -- statutory ceiling is 1% of ideal, but the tool
                      targets a much tighter range by default: the 2021 enacted
                      map has an overall range of 94 people.
  compactness         s.42.4(4)(a) length-width and (b) perimeter, computed
                      exactly as the statute defines them, plus Reock and
                      Polsby-Popper for comparison with the literature.
  no political data   s.42.4(5) -- no election or registration data is loaded,
                      so none can be used.

Method, after Wang & Merrill 2025 (arXiv:2508.05848), which extends Chen & Rodden:
  1. seed    99 single-county districts, repeatedly merge a random district into
             its nearest neighbour by centroid distance until k remain.
  2. anneal  simulated annealing over contiguity-preserving moves.
  3. polish  best-improvement over single transfers and 1-for-1 / 1-for-2
             county exchanges.
  4. repair  the published algorithm stops at 1%; to reach a range of tens of
             people, freeze each district's interior and let a CP-SAT solver
             re-assign the counties in a narrow band along the district
             boundaries, with population and contiguity enforced exactly.

Usage:
    python3 iowa_redistrict.py -k 4
    python3 iowa_redistrict.py -k 3 --max-deviation 50 --seed 7
    python3 iowa_redistrict.py -k 6 --max-deviation 8000
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import sys
import time

PENALTY_WEIGHT = 1000.0   # people-equivalent cost of 1 km of district perimeter
SHAPE_WEIGHT = 1000.0     # puts shape_cost on the same scale as perimeter in km
CAP_WEIGHT = 20_000.0     # ratchet ceiling: strong enough that the cap binds
IOWA_TOTAL = 3_190_369


def compactness_floor(k):
    """A minimum worst-district Polsby-Popper that a reasonable k-district
    Iowa map should meet. More districts = smaller districts = harder to be
    compact, so the floor scales down with k.

    These are advisory, not legal requirements — Iowa's enacted k=4 map has a
    worst-district PP around 0.12-0.13. The floor is set just below that.
    """
    if k <= 3: return 0.18
    if k <= 4: return 0.13
    if k <= 5: return 0.10
    return 0.08  # k=6 is the max with whole counties


# --------------------------------------------------------------------------- #
# Block memory: tracks which counties tend to land in the same district across
# runs, so seed_plan can start from pre-merged clusters instead of 99
# individuals. Pure speed — the solver already finds good maps on its own.

def _bank_path(k, suffix):
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "bank",
        f"k{k}_{suffix}.json")


def update_cooccurrence(k, asg, ia):
    """After a legal run, record which county pairs shared a district."""
    import collections
    path = _bank_path(k, "cooccur")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {}
    if os.path.exists(path):
        try:
            data = json.load(open(path))
        except Exception:
            pass
    runs = data.get("runs", 0) + 1
    same = data.get("same", {})
    # Group counties by district in this run
    by_d = collections.defaultdict(list)
    for c, d in enumerate(asg):
        by_d[d].append(c)
    for members in by_d.values():
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                key = f"{members[i]},{members[j]}"
                same[key] = same.get(key, 0) + 1
    data = {"runs": runs, "same": same}
    json.dump(data, open(path, "w"))
    return runs


def derive_blocks(k, ia, threshold=0.8, min_runs=5, max_block=25):
    """Build county blocks from co-occurrence: two ADJACENT counties are in
    the same block if they shared a district in at least `threshold` of
    recorded runs. Adjacency is required because a block must be physically
    contiguous. The threshold is high (80%) so only very stable pairings
    survive, and transitive chaining is limited by geography.

    Returns a list of lists of county indices, or None if no data.
    """
    path = _bank_path(k, "cooccur")
    if not os.path.exists(path):
        return None
    try:
        data = json.load(open(path))
    except Exception:
        return None
    runs = data.get("runs", 0)
    if runs < min_runs:
        return None
    same = data.get("same", {})
    adj_set = {frozenset((i, j)) for i in range(ia.n) for j in ia.adj[i]}

    parent = list(range(ia.n))
    size = [1] * ia.n
    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb:
            return
        if size[ra] + size[rb] > max_block:
            return  # block would be too big — skip this merge
        parent[ra] = rb
        size[rb] += size[ra]

    for key, count in same.items():
        if count / runs < threshold:
            continue
        i, j = map(int, key.split(","))
        if frozenset((i, j)) not in adj_set:
            continue  # not adjacent — can't form a contiguous block
        union(i, j)

    import collections
    groups = collections.defaultdict(list)
    for c in range(ia.n):
        groups[find(c)].append(c)
    blocks = list(groups.values())
    # Only useful if it actually reduces the entity count
    if len(blocks) >= ia.n - 2:
        return None
    return blocks


def default_workers(share=1):
    """CP-SAT threads for one process, given how many run concurrently.

    Falls back to 1 wherever the core count is unavailable, so single-core and
    restricted machines behave exactly as before.
    """
    try:
        cores = os.cpu_count() or 1
    except NotImplementedError:
        cores = 1
    return max(1, cores // max(1, share))

PALETTE = ["#4E79A7", "#F28E2B", "#59A14F", "#E15759", "#B07AA1", "#76B7B2",
           "#EDC948", "#FF9DA7", "#9C755F", "#86BCB6", "#D37295", "#A0CBE8",
           "#8CD17D", "#F1CE63", "#BAB0AC"]


# --------------------------------------------------------------------------- #
class Iowa:
    """County populations, rook adjacency, centroids, areas, boundary lengths."""

    def __init__(self, datadir, queen=False):
        self.names, self.pop, self.x, self.y, self.area, self.perim = [], [], [], [], [], []
        with open(os.path.join(datadir, "iowa_counties.csv")) as fh:
            for row in csv.DictReader(fh):
                self.names.append(row["county"])
                self.pop.append(int(row["population"]))
                self.x.append(float(row["x_utm"]))
                self.y.append(float(row["y_utm"]))
                self.area.append(float(row["area_km2"]))
                self.perim.append(float(row["perim_km"]))
        self.n = len(self.pop)
        self.total = sum(self.pop)
        self.idx = {n: i for i, n in enumerate(self.names)}
        self.state_perim = sum(self.perim)

        adj = [[] for _ in range(self.n)]
        self.blen = {}
        for rec in json.load(open(os.path.join(datadir, "iowa_adjacency.json"))):
            a, b = rec[0], rec[1]
            km = float(rec[2]) if len(rec) > 2 else 1.0
            i, j = self.idx[a], self.idx[b]
            adj[i].append(j)
            adj[j].append(i)
            self.blen[(i, j)] = self.blen[(j, i)] = km

        # Iowa Code §42.4(2): corner-only touches are not contiguous. Queen
        # mode overrides that for high-k maps where rook contiguity is too
        # restrictive, or for anyone who wants to explore.
        if queen:
            corner_file = os.path.join(datadir, "iowa_corner_adjacency.json")
            if os.path.exists(corner_file):
                added = 0
                for a, b in json.load(open(corner_file)):
                    i, j = self.idx[a], self.idx[b]
                    if j not in adj[i]:
                        adj[i].append(j)
                        adj[j].append(i)
                        self.blen[(i, j)] = self.blen[(j, i)] = 0.0
                        added += 1
                print(f"queen contiguity: added {added} corner-only edges "
                      f"(§42.4(2) override)")
            else:
                print("warning: --queen requested but iowa_corner_adjacency.json "
                      "not found; using rook adjacency")

        self.adj = [tuple(a) for a in adj]
        if self.total != IOWA_TOTAL:
            print(f"warning: total is {self.total:,}, expected {IOWA_TOTAL:,}")

    def connected(self, members):
        if not members:
            return False
        it = iter(members)
        start = next(it)
        seen = {start}
        stack = [start]
        while stack:
            u = stack.pop()
            for v in self.adj[u]:
                if v in members and v not in seen:
                    seen.add(v)
                    stack.append(v)
        return len(seen) == len(members)


# --------------------------------------------------------------------------- #
class Plan:
    """County->district assignment with incrementally maintained statistics."""

    def __init__(self, ia: Iowa, asg, k, shape=None, cap=None):
        self.ia, self.k, self.asg = ia, k, list(asg)
        self.mem = [set() for _ in range(k)]
        for c, d in enumerate(self.asg):
            self.mem[d].add(c)
        self.dp = [sum(ia.pop[c] for c in m) for m in self.mem]
        # Per-district geometry, maintained incrementally alongside population.
        # County areas partition the district exactly and shared borders cancel
        # in pairs, so these reproduce the dissolved-polygon area and perimeter
        # without any geometry library.
        self.darea = [sum(ia.area[c] for c in m) for m in self.mem]
        self.dperim_sum = [sum(ia.perim[c] for c in m) for m in self.mem]
        self.dinternal = [0.0] * k
        for (i, j), km in ia.blen.items():
            if i < j and self.asg[i] == self.asg[j]:
                self.dinternal[self.asg[i]] += km
        # shape: exponent of the power mean over per-district Polsby-Popper, or
        # None for the original perimeter-only objective. cap: ratchet ceiling.
        self.shape, self.cap = shape, cap

    def like(self, asg):
        """A new plan over the same data, carrying this plan's objective."""
        return Plan(self.ia, asg, self.k, self.shape, self.cap)

    @property
    def internal(self):
        return sum(self.dinternal)

    @property
    def perimeter_km(self):
        # total district perimeter = county perimeters - 2 * shared internal borders
        return self.ia.state_perim - 2 * self.internal

    def district_perimeter(self, d):
        return self.dperim_sum[d] - 2 * self.dinternal[d]

    def pp(self, d):
        """Polsby-Popper for one district: 4*pi*area / perimeter^2."""
        p = self.district_perimeter(d)
        if p <= 0 or self.darea[d] <= 0:
            return 0.0
        return 4 * math.pi * self.darea[d] / (p * p)

    def shape_cost(self, power=None):
        """Power mean of 1/PP over districts. Lower is more compact.

        power=1 weighs every district equally; as it grows the worst district
        dominates, so the objective slides from "tidy plan" to "no bad shapes".
        """
        p = self.shape if power is None else power
        if p is None:
            p = 1.0
        terms = []
        for d in range(self.k):
            pp = self.pp(d)
            terms.append(1e6 if pp <= 0 else 1.0 / pp)
        return (sum(t ** p for t in terms) / self.k) ** (1.0 / p)

    def violation(self, mode, ideal):
        if mode == "range":
            return max(self.dp) - min(self.dp)
        return max(abs(p - ideal) for p in self.dp)

    def score(self, target, mode, ideal):
        excess = max(0.0, self.violation(mode, ideal) - target)
        s = PENALTY_WEIGHT * excess
        if self.shape is None:
            return s + self.perimeter_km
        cost = self.shape_cost()
        if self.cap is not None:
            s += CAP_WEIGHT * max(0.0, cost - self.cap)
        return s + SHAPE_WEIGHT * cost

    def _shift(self, c, d_new):
        ia, d_old = self.ia, self.asg[c]
        if d_old == d_new:
            return
        for v in ia.adj[c]:
            dv = self.asg[v]
            if dv == d_old:
                self.dinternal[d_old] -= ia.blen[(c, v)]
            elif dv == d_new:
                self.dinternal[d_new] += ia.blen[(c, v)]
        self.mem[d_old].discard(c)
        self.mem[d_new].add(c)
        self.dp[d_old] -= ia.pop[c]
        self.dp[d_new] += ia.pop[c]
        self.darea[d_old] -= ia.area[c]
        self.darea[d_new] += ia.area[c]
        self.dperim_sum[d_old] -= ia.perim[c]
        self.dperim_sum[d_new] += ia.perim[c]
        self.asg[c] = d_new

    def apply(self, moves):
        undo = [(c, self.asg[c]) for c, _ in moves]
        for c, d in moves:
            self._shift(c, d)
        return undo

    def revert(self, undo):
        for c, d in reversed(undo):
            self._shift(c, d)

    def districts_ok(self, districts):
        for d in districts:
            if not self.mem[d] or not self.ia.connected(self.mem[d]):
                return False
        return True

    def all_ok(self):
        return self.districts_ok(range(self.k))

    def boundary(self, d, other=None):
        out = []
        for c in self.mem[d]:
            for v in self.ia.adj[c]:
                dv = self.asg[v]
                if dv != d and (other is None or dv == other):
                    out.append(c)
                    break
        return out


# --------------------------------------------------------------------------- #
def seed_plan(ia: Iowa, k, rng, shape=None, cap=None, blocks=None):
    """Chen & Rodden: merge each random district into its nearest neighbour.

    With blocks (a list of county-index lists), start from those pre-merged
    groups instead of 99 individual counties. This is purely a speed boost:
    fewer entities to merge means faster seeding, and the blocks come from
    co-occurrence memory so they are structurally sound.
    """
    if blocks:
        label = [0] * ia.n
        mem, cx, cy, wt = {}, {}, {}, {}
        for bi, group in enumerate(blocks):
            mem[bi] = set(group)
            for c in group:
                label[c] = bi
            areas = [ia.area[c] for c in group]
            cx[bi] = sum(ia.x[c] * ia.area[c] for c in group) / sum(areas)
            cy[bi] = sum(ia.y[c] * ia.area[c] for c in group) / sum(areas)
            wt[bi] = sum(areas)
    else:
        label = list(range(ia.n))
        mem = {i: {i} for i in range(ia.n)}
        cx = {i: ia.x[i] for i in range(ia.n)}
        cy = {i: ia.y[i] for i in range(ia.n)}
        wt = {i: ia.area[i] for i in range(ia.n)}
    while len(mem) > k:
        d = rng.choice(list(mem))
        nbrs = {label[v] for u in mem[d] for v in ia.adj[u]} - {d}
        if not nbrs:
            continue
        e = min(sorted(nbrs), key=lambda t: (cx[t] - cx[d]) ** 2 + (cy[t] - cy[d]) ** 2)
        w = wt[d] + wt[e]
        cx[d] = (cx[d] * wt[d] + cx[e] * wt[e]) / w
        cy[d] = (cy[d] * wt[d] + cy[e] * wt[e]) / w
        wt[d] = w
        for u in mem[e]:
            label[u] = d
        mem[d] |= mem.pop(e)
        del cx[e], cy[e], wt[e]
    remap = {d: i for i, d in enumerate(sorted(mem))}
    return Plan(ia, [remap[label[c]] for c in range(ia.n)], k, shape, cap)


def anneal(plan: Plan, target, mode, ideal, rng, iters, deadline):
    k = plan.k
    if k < 2:
        return plan
    cur = plan.score(target, mode, ideal)
    best, best_asg = cur, list(plan.asg)
    t_hot = max(cur * 0.05, 5_000.0)
    for it in range(iters):
        if (it & 511) == 0 and time.time() > deadline:
            break
        temp = t_hot * (1.0 / t_hot) ** (it / iters)
        if rng.random() < 0.65:
            d1 = (max(range(k), key=lambda d: plan.dp[d])
                  if rng.random() < 0.7 else rng.randrange(k))
            if len(plan.mem[d1]) < 2:
                continue
            cand = plan.boundary(d1)
            if not cand:
                continue
            c = rng.choice(cand)
            opts = sorted({plan.asg[v] for v in plan.ia.adj[c]} - {d1})
            d2 = (min(opts, key=lambda d: plan.dp[d])
                  if rng.random() < 0.7 else rng.choice(opts))
            moves, touched = [(c, d2)], (d1,)
        else:
            c = rng.randrange(plan.ia.n)
            d1 = plan.asg[c]
            opts = sorted({plan.asg[v] for v in plan.ia.adj[c]} - {d1})
            if not opts:
                continue
            d2 = rng.choice(opts)
            if len(plan.mem[d1]) < 2 or len(plan.mem[d2]) < 2:
                continue
            cand2 = plan.boundary(d2, d1)
            if not cand2:
                continue
            c2 = rng.choice(cand2)
            moves, touched = [(c, d2), (c2, d1)], (d1, d2)

        undo = plan.apply(moves)
        if not plan.districts_ok(touched):
            plan.revert(undo)
            continue
        new = plan.score(target, mode, ideal)
        if new <= cur or rng.random() < math.exp((cur - new) / max(temp, 1e-9)):
            cur = new
            if new < best:
                best, best_asg = new, list(plan.asg)
        else:
            plan.revert(undo)
    return plan.like(best_asg)


def polish(plan: Plan, target, mode, ideal, deadline, pair_cap=3000):
    """Deterministic best-improvement: transfers, 1-for-1 and 1-for-2 exchanges."""
    k = plan.k
    if k < 2:
        return plan
    cur = plan.score(target, mode, ideal)
    while time.time() < deadline:
        best = [1e-9, None, None]

        def consider(moves, touched):
            undo = plan.apply(moves)
            if plan.districts_ok(touched):
                gain = cur - plan.score(target, mode, ideal)
                if gain > best[0]:
                    best[0], best[1], best[2] = gain, moves, touched
            plan.revert(undo)

        for d1 in range(k):
            if len(plan.mem[d1]) < 2:
                continue
            for c in plan.boundary(d1):
                for d2 in sorted({plan.asg[v] for v in plan.ia.adj[c]} - {d1}):
                    consider([(c, d2)], (d1,))

        budget = pair_cap
        for d1 in range(k):
            for d2 in range(d1 + 1, k):
                b1, b2 = plan.boundary(d1, d2), plan.boundary(d2, d1)
                if not b1 or not b2:
                    continue
                for c in b1:
                    for c2 in b2:
                        consider([(c, d2), (c2, d1)], (d1, d2))
                for src, dst, bs, bd in ((d1, d2, b1, b2), (d2, d1, b2, b1)):
                    if len(plan.mem[dst]) <= 2:
                        continue
                    for c in bs:
                        for i in range(len(bd)):
                            for j in range(i + 1, len(bd)):
                                if budget <= 0:
                                    break
                                budget -= 1
                                consider([(c, dst), (bd[i], src), (bd[j], src)],
                                         (d1, d2))

        if best[1] is None:
            break
        plan.apply(best[1])
        cur = plan.score(target, mode, ideal)
    return plan


# --------------------------------------------------------------------------- #
def repair(plan: Plan, target, mode, ideal, radius, seconds, verbose=False, workers=1):
    """Freeze district interiors; let CP-SAT redo the boundary band exactly.

    Contiguity is encoded with a level/parent rule: every re-assignable county
    must have a same-district neighbour that is either frozen or has a strictly
    lower level, which forces a path back to the frozen core of its district.
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return plan, "ortools not installed"
    ia, k = plan.ia, plan.k

    frontier = {c for c in range(ia.n)
                if any(plan.asg[v] != plan.asg[c] for v in ia.adj[c])}
    band = set(frontier)
    for _ in range(radius - 1):
        band |= {v for c in list(band) for v in ia.adj[c]}

    # every district must keep a non-empty, connected frozen core
    for d in range(k):
        core = plan.mem[d] - band
        interior = sorted(plan.mem[d] & band,
                          key=lambda c: -sum(1 for v in ia.adj[c]
                                             if plan.asg[v] == d))
        while interior and (not core or not ia.connected(core)):
            c = interior.pop(0)
            band.discard(c)
            core = plan.mem[d] - band
        if not core or not ia.connected(core):
            return plan, "could not keep a connected frozen core"

    free = sorted(band)
    if not free:
        return plan, "empty band"
    base = [sum(ia.pop[c] for c in plan.mem[d] - band) for d in range(k)]

    m = cp_model.CpModel()
    x = {(c, d): m.NewBoolVar(f"x{c}_{d}") for c in free for d in range(k)}
    for c in free:
        m.AddExactlyOne(x[c, d] for d in range(k))
    span = max(2 * target, 20_000)
    lo, hi = int(ideal - span), int(ideal + span)
    dp = [m.NewIntVar(lo, hi, f"p{d}") for d in range(k)]
    for d in range(k):
        m.Add(dp[d] == base[d] + sum(ia.pop[c] * x[c, d] for c in free))
    mn = m.NewIntVar(lo, hi, "mn")
    mx = m.NewIntVar(lo, hi, "mx")
    m.AddMinEquality(mn, dp)
    m.AddMaxEquality(mx, dp)
    viol = m.NewIntVar(0, 2 * span, "viol")
    if mode == "range":
        m.Add(viol == mx - mn)
    else:
        m.AddMaxEquality(viol, [mx - int(ideal), int(math.ceil(ideal)) - mn])

    lvl = {c: m.NewIntVar(1, len(free), f"l{c}") for c in free}
    for c in free:
        for d in range(k):
            support = []
            for v in ia.adj[c]:
                if v not in band:
                    if plan.asg[v] == d:
                        support.append(None)  # frozen neighbour already in d
                else:
                    b = m.NewBoolVar(f"s{c}_{v}_{d}")
                    m.AddImplication(b, x[v, d])
                    m.Add(lvl[v] + 1 <= lvl[c]).OnlyEnforceIf(b)
                    support.append(b)
            if any(s is None for s in support):
                continue  # trivially supportable
            if not support:
                m.Add(x[c, d] == 0)
            else:
                m.AddBoolOr(support).OnlyEnforceIf(x[c, d])

    # stay close to the annealed shape: minimise the number of counties moved
    m.Minimize(1000 * viol + sum(1 - x[c, plan.asg[c]] for c in free))
    for c in free:
        m.AddHint(x[c, plan.asg[c]], 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return plan, f"no repair found (band {len(free)}, status {solver.StatusName(st)})"

    asg = list(plan.asg)
    for c in free:
        for d in range(k):
            if solver.Value(x[c, d]):
                asg[c] = d
    cand = plan.like(asg)
    if not cand.all_ok():
        return plan, "repair produced a discontiguous district"
    if cand.violation(mode, ideal) > plan.violation(mode, ideal):
        return plan, "repair did not improve"
    moved = sum(1 for c in free if asg[c] != plan.asg[c])
    return cand, f"band {len(free)} counties, {moved} reassigned"


# --------------------------------------------------------------------------- #
def pop_window(ia: Iowa, k, target, mode):
    """Per-district population bounds implied by the tolerance.

    Under a range tolerance the districts sum to the state total, so no district
    can sit further than target*(k-1)/k from ideal.
    """
    ideal = ia.total / k
    slack = target * (k - 1) / k if mode == "range" else target
    return int(math.floor(ideal - slack)), int(math.ceil(ideal + slack))


def exact_feasible(ia: Iowa, k, target, mode, seconds, workers=1, hint=None):
    """Exhaustive CP-SAT search over whole-county partitions.

    This is the escalation path when the heuristic probe comes up empty. Unlike
    the probe, an INFEASIBLE answer here is a proof: no legal map exists at this
    k and tolerance, however long you search.

    Returns (verdict, asg, message) with verdict in feasible/infeasible/unknown.
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return "unknown", None, "ortools not installed, cannot decide"

    n = ia.n
    lo, hi = pop_window(ia, k, target, mode)
    ideal = ia.total / k
    m = cp_model.CpModel()

    x = {(c, d): m.NewBoolVar(f"x{c}_{d}") for c in range(n) for d in range(k)}
    for c in range(n):
        m.AddExactlyOne(x[c, d] for d in range(k))

    dp = [m.NewIntVar(lo, hi, f"p{d}") for d in range(k)]
    for d in range(k):
        m.Add(dp[d] == sum(ia.pop[c] * x[c, d] for c in range(n)))
    mn, mx = m.NewIntVar(lo, hi, "mn"), m.NewIntVar(lo, hi, "mx")
    m.AddMinEquality(mn, dp)
    m.AddMaxEquality(mx, dp)
    if mode == "range":
        m.Add(mx - mn <= target)
    else:
        m.Add(mx <= int(math.floor(ideal + target)))
        m.Add(mn >= int(math.ceil(ideal - target)))

    # Contiguity by single-commodity flow: each district has one root, every
    # other member of it absorbs one unit, and flow may only cross an edge whose
    # endpoints are both in that district. A component with no root would have
    # demand it cannot source, so districts come out connected. This propagates
    # far better than a level/rank encoding over the whole 99-county graph.
    root = {(c, d): m.NewBoolVar(f"r{c}_{d}") for c in range(n) for d in range(k)}
    for d in range(k):
        m.AddExactlyOne(root[c, d] for c in range(n))
    arcs = [(u, v) for u in range(n) for v in ia.adj[u]]
    f = {(u, v, d): m.NewIntVar(0, n, f"f{u}_{v}_{d}") for u, v in arcs for d in range(k)}
    for u, v in arcs:
        for d in range(k):
            m.Add(f[u, v, d] == 0).OnlyEnforceIf(x[u, d].Not())
            m.Add(f[u, v, d] == 0).OnlyEnforceIf(x[v, d].Not())
    for c in range(n):
        for d in range(k):
            m.AddImplication(root[c, d], x[c, d])
            inflow = sum(f[v, c, d] for v in ia.adj[c])
            outflow = sum(f[c, v, d] for v in ia.adj[c])
            m.Add(inflow - outflow == x[c, d]).OnlyEnforceIf(root[c, d].Not())

    # Districts are interchangeable; force their lowest-indexed members to
    # increase with the label, which removes k! duplicate solutions.
    pre = {}
    for d in range(k):
        for c in range(n):
            pre[c, d] = m.NewBoolVar(f"pre{c}_{d}")
            if c == 0:
                m.Add(pre[c, d] == x[c, d])
            else:
                m.AddMaxEquality(pre[c, d], [pre[c - 1, d], x[c, d]])
    for d in range(1, k):
        m.Add(x[0, d] == 0)
        for c in range(1, n):
            m.AddImplication(x[c, d], pre[c - 1, d - 1])

    # The best plan the heuristic reached is usually close to legal even when it
    # is not legal, so it is a useful place to start looking.
    if hint is not None:
        for c in range(n):
            for d in range(k):
                m.AddHint(x[c, d], 1 if hint[c] == d else 0)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    st = solver.Solve(m)

    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        asg = [next(d for d in range(k) if solver.Value(x[c, d])) for c in range(n)]
        return "feasible", asg, f"exact search found a legal map in {solver.WallTime():.1f}s"
    if st == cp_model.INFEASIBLE:
        return "infeasible", None, (
            f"PROVEN IMPOSSIBLE: exhaustive search shows no legal {k}-district map "
            f"exists within {target:,} people ({mode}). Proved in "
            f"{solver.WallTime():.1f}s. Raise --max-deviation or change k.")
    return "unknown", None, (
        f"exact search inconclusive after {solver.WallTime():.1f}s "
        f"(status {solver.StatusName(st)}) — neither found nor ruled out")


def shape_weights(plan: Plan, power):
    """Per-district weights that linearise the power mean around this plan.

    The power mean of 1/PP is not expressible to CP-SAT, but its gradient is:
    a district contributes in proportion to (1/PP)^power, so weighting each
    district's perimeter by that makes the exact solver spend its effort where
    the power slider says it should. Normalised to mean 1 so the objective keeps
    the same scale whatever the exponent.
    """
    raw = []
    for d in range(plan.k):
        pp = plan.pp(d)
        raw.append(1e3 if pp <= 0 else (1.0 / pp) ** power)
    avg = sum(raw) / len(raw)
    return [r / avg for r in raw] if avg > 0 else [1.0] * plan.k


def band_optimize(plan: Plan, target, mode, ideal, radius, seconds, workers=1,
                  weights=None):
    """Exactly minimise weighted district perimeter over a boundary band.

    Freezes district interiors and lets CP-SAT reassign everything within
    `radius` rings of a district boundary, subject to population and contiguity.
    With uniform weights this minimises total perimeter, the statutory
    42.4(4)(b) measure; with weights from shape_weights it leans on the
    districts the power slider cares about.

    An OPTIMAL status that cannot beat the incumbent is a proof, but a local
    one: it rules out rearrangements inside the band, not a different partition
    somewhere else in the space.

    Returns (verdict, plan, message); verdict in optimal/improved/unknown.
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return "unknown", plan, "ortools not installed"
    ia, k = plan.ia, plan.k

    band = {c for c in range(ia.n)
            if any(plan.asg[v] != plan.asg[c] for v in ia.adj[c])}
    for _ in range(radius - 1):
        band |= {v for c in list(band) for v in ia.adj[c]}
    for d in range(k):
        core = plan.mem[d] - band
        interior = sorted(plan.mem[d] & band,
                          key=lambda c: -sum(1 for v in ia.adj[c] if plan.asg[v] == d))
        while interior and (not core or not ia.connected(core)):
            band.discard(interior.pop(0))
            core = plan.mem[d] - band
        if not core or not ia.connected(core):
            return "unknown", plan, "could not keep a connected frozen core"

    free = sorted(band)
    if not free:
        return "unknown", plan, "empty band"

    m = cp_model.CpModel()
    x = {(c, d): m.NewBoolVar(f"x{c}_{d}") for c in free for d in range(k)}
    for c in free:
        m.AddExactlyOne(x[c, d] for d in range(k))

    def assigned(c, d):
        """Literal for 'county c sits in district d', constant when frozen."""
        return x[c, d] if c in band else (1 if plan.asg[c] == d else 0)

    lo, hi = pop_window(ia, k, max(target, 1), mode)
    lo, hi = min(lo, min(plan.dp)) - 1, max(hi, max(plan.dp)) + 1
    base = [sum(ia.pop[c] for c in plan.mem[d] - band) for d in range(k)]
    dp = [m.NewIntVar(lo, hi, f"p{d}") for d in range(k)]
    for d in range(k):
        m.Add(dp[d] == base[d] + sum(ia.pop[c] * x[c, d] for c in free))
    mn, mx = m.NewIntVar(lo, hi, "mn"), m.NewIntVar(lo, hi, "mx")
    m.AddMinEquality(mn, dp)
    m.AddMaxEquality(mx, dp)
    if mode == "range":
        m.Add(mx - mn <= target)
    else:
        m.Add(mx <= int(math.floor(ideal + target)))
        m.Add(mn >= int(math.ceil(ideal - target)))

    lvl = {c: m.NewIntVar(1, len(free), f"l{c}") for c in free}
    for c in free:
        for d in range(k):
            support = []
            for v in ia.adj[c]:
                if v not in band:
                    if plan.asg[v] == d:
                        support.append(None)
                else:
                    b = m.NewBoolVar(f"s{c}_{v}_{d}")
                    m.AddImplication(b, x[v, d])
                    m.Add(lvl[v] + 1 <= lvl[c]).OnlyEnforceIf(b)
                    support.append(b)
            if any(s is None for s in support):
                continue
            if not support:
                m.Add(x[c, d] == 0)
            else:
                m.AddBoolOr(support).OnlyEnforceIf(x[c, d])

    # Objective: sum over districts of weight_d * perimeter_d, in metres so the
    # coefficients stay integral. perimeter_d = (county perimeters in d) minus
    # twice the border shared inside d.
    w = weights if weights is not None else [1.0] * k
    scale = [max(1, int(round(w[d] * 1000))) for d in range(k)]
    obj, const = [], 0

    for d in range(k):
        for c in range(ia.n):
            lit = assigned(c, d)
            pm = int(round(ia.perim[c] * 1000))
            if isinstance(lit, int):
                const += scale[d] * pm * lit
            else:
                obj.append((scale[d] * pm, lit))

    for (i, j), km in ia.blen.items():
        if i >= j:
            continue
        blen = int(round(km * 1000))
        for d in range(k):
            li, lj = assigned(i, d), assigned(j, d)
            if isinstance(li, int) and isinstance(lj, int):
                const -= 2 * scale[d] * blen * li * lj
                continue
            bd = m.NewBoolVar(f"both{i}_{j}_{d}")
            impossible = False
            for lit in (li, lj):
                if isinstance(lit, int):
                    if lit == 0:
                        impossible = True
                else:
                    m.AddImplication(bd, lit)
            if impossible:
                m.Add(bd == 0)
            else:
                # bd carries a negative coefficient, so the solver raises it
                # whenever allowed; the implications above already stop it
                # unless both ends sit in d. Stating the converse too only
                # helps propagation.
                lits = [l for l in (li, lj) if not isinstance(l, int)]
                if len(lits) == 2:
                    m.AddBoolAnd([bd]).OnlyEnforceIf(lits)
                elif len(lits) == 1:
                    m.AddImplication(lits[0], bd)
            obj.append((-2 * scale[d] * blen, bd))

    m.Minimize(const + sum(coef * lit for coef, lit in obj))
    for c in free:
        m.AddHint(x[c, plan.asg[c]], 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return "unknown", plan, (
            f"inconclusive (band {len(free)}, status {solver.StatusName(st)})")

    asg = list(plan.asg)
    for c in free:
        for d in range(k):
            if solver.Value(x[c, d]):
                asg[c] = d
    cand = plan.like(asg)
    ok = cand.all_ok() and cand.violation(mode, ideal) <= target

    def weighted(p):
        return sum(w[d] * p.district_perimeter(d) for d in range(k))

    # Even without a proof, CP-SAT knows a bound on what this band could reach.
    # Reporting the gap turns an unhelpful "don't know" into "within x% of the
    # best this neighbourhood allows".
    gap_txt = ""
    try:
        value, bound = solver.ObjectiveValue(), solver.BestObjectiveBound()
        if value:
            gap_txt = f", within {100.0 * abs(value - bound) / abs(value):.2f}% of the bound"
    except Exception:
        pass

    gain = weighted(plan) - weighted(cand) if ok else 0.0
    if ok and gain > 1e-6:
        return "improved", cand, (
            f"improved over a {len(free)}-county band: weighted perimeter down "
            f"{gain:,.1f} km, total perimeter "
            f"{plan.perimeter_km:,.0f} -> {cand.perimeter_km:,.0f} km{gap_txt}")
    if st == cp_model.OPTIMAL:
        return "optimal", plan, (
            f"proved optimal over a {len(free)}-county band: no reassignment "
            f"within {radius} ring(s) of a district boundary lowers weighted "
            f"perimeter while staying legal. Local, not global.")
    return "unknown", plan, (
        f"not proven over a {len(free)}-county band in {seconds:.0f}s{gap_txt}. "
        f"No better map was found, but none was ruled out either.")


# --------------------------------------------------------------------------- #
def preflight(ia: Iowa, k, target, mode):
    if k < 1 or k > ia.n:
        return False, f"k must be between 1 and {ia.n} (Iowa has {ia.n} counties)."
    ideal = ia.total / k
    slack = target * (k - 1) / k if mode == "range" else target
    ceiling = ideal + slack
    big = max(range(ia.n), key=lambda c: ia.pop[c])
    if ia.pop[big] > ceiling:
        return False, (
            f"PROVABLY IMPOSSIBLE: {ia.names[big]} County has {ia.pop[big]:,} people, "
            f"above the {ceiling:,.0f} ceiling for one district at k={k}. Counties "
            f"cannot be split, so no legal map exists at this tolerance.\n"
            f"Try a smaller k, or raise --max-deviation to at least "
            f"{math.ceil((ia.pop[big] - ideal) * k / max(k - 1, 1)):,}.")
    return True, ""


def measure(ia: Iowa, plan: Plan, geo=None):
    k = plan.k
    ideal = ia.total / k
    st = {"k": k, "ideal": ideal, "pops": list(plan.dp),
          "range": max(plan.dp) - min(plan.dp),
          "max_dev": max(abs(p - ideal) for p in plan.dp),
          "counties": [len(m) for m in plan.mem],
          "perimeter_km": plan.perimeter_km}
    st["max_dev_pct"] = 100.0 * st["max_dev"] / ideal
    lw = []
    for d in range(k):
        xs = [ia.x[c] for c in plan.mem[d]]
        ys = [ia.y[c] for c in plan.mem[d]]
        lw.append(abs((max(xs) - min(xs)) - (max(ys) - min(ys))) / 1000.0)
    st["lw_km"] = lw
    st["lw_total_km"] = sum(lw)
    # County areas and shared borders reconstruct the dissolved district exactly,
    # so Polsby-Popper needs no geometry library and is always reported.
    st["polsby_popper"] = [plan.pp(d) for d in range(k)]
    if geo is not None:
        st["reock"] = [geo.reock(plan, d) for d in range(k)]
    return st


# --------------------------------------------------------------------------- #
def _min_enclosing_circle(points, rng):
    """Welzl's algorithm, expected linear time. Returns (cx, cy, radius)."""
    def circle_two(a, b):
        cx, cy = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
        return cx, cy, math.hypot(a[0] - cx, a[1] - cy)

    def circle_three(a, b, c):
        ax, ay, bx, by, cx_, cy_ = a[0], a[1], b[0], b[1], c[0], c[1]
        d = 2.0 * (ax * (by - cy_) + bx * (cy_ - ay) + cx_ * (ay - by))
        if abs(d) < 1e-12:
            return None
        ux = ((ax * ax + ay * ay) * (by - cy_) + (bx * bx + by * by) * (cy_ - ay)
              + (cx_ * cx_ + cy_ * cy_) * (ay - by)) / d
        uy = ((ax * ax + ay * ay) * (cx_ - bx) + (bx * bx + by * by) * (ax - cx_)
              + (cx_ * cx_ + cy_ * cy_) * (bx - ax)) / d
        return ux, uy, math.hypot(ax - ux, ay - uy)

    def inside(c, p):
        return c is not None and math.hypot(p[0] - c[0], p[1] - c[1]) <= c[2] + 1e-7

    pts = list({(round(x, 3), round(y, 3)) for x, y in points})
    rng.shuffle(pts)
    c = None
    for i, p in enumerate(pts):
        if inside(c, p):
            continue
        c = (p[0], p[1], 0.0)
        for j, q in enumerate(pts[:i]):
            if inside(c, q):
                continue
            c = circle_two(p, q)
            for r in pts[:j]:
                if inside(c, r):
                    continue
                cand = circle_three(p, q, r)
                if cand is not None:
                    c = cand
    return c or (0.0, 0.0, 0.0)


class Geo:
    """County outlines, read from plain JSON.

    Only Reock needs geometry now, and a minimum enclosing circle over the
    district's vertices gives it exactly — the circle that bounds a polygon is
    the one that bounds its vertices. Area comes from the county table, so this
    file is never the source of a reported area or perimeter.
    """

    def __init__(self, ia: Iowa, datadir):
        with open(os.path.join(datadir, "iowa_counties.geojson")) as fh:
            blob = json.load(fh)
        by_name = {c["name"]: c["rings"] for c in blob["counties"]}
        missing = [n for n in ia.names if n not in by_name]
        if missing:
            raise ValueError(f"geojson is missing {len(missing)} counties: "
                             f"{', '.join(missing[:3])}...")
        self.rings = [by_name[n] for n in ia.names]
        self.bounds = blob.get("bounds")
        self._rng = random.Random(12345)

    def reock(self, plan: Plan, d):
        pts = [p for c in plan.mem[d] for ring in self.rings[c] for p in ring]
        if not pts:
            return 0.0
        _, _, r = _min_enclosing_circle(pts, self._rng)
        if r <= 0:
            return 0.0
        # darea is km^2; the outlines are metres, so match units before dividing
        return (plan.darea[d] * 1e6) / (math.pi * r * r)


def draw(ia: Iowa, plan: Plan, datadir, st, path, county_labels=True):
    """Optional PNG. The web UI draws its own map from the county outlines, so
    this is the only place geopandas and matplotlib are still needed."""
    import geopandas as gpd
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    k = plan.k
    src = gpd.read_file(os.path.join(datadir, "iowa_counties.gpkg"))
    gdf = src.set_index("county").loc[ia.names].reset_index()
    gdf["district"] = [plan.asg[c] + 1 for c in range(ia.n)]
    colors = [PALETTE[plan.asg[c] % len(PALETTE)] for c in range(ia.n)]
    dis = gdf.dissolve(by="district")

    fig, ax = plt.subplots(figsize=(12.5, 9.0))
    fig.patch.set_facecolor("white")
    gdf.plot(ax=ax, color=colors, edgecolor="none", alpha=0.88)
    gdf.boundary.plot(ax=ax, color="white", linewidth=0.7, zorder=3)
    dis.boundary.plot(ax=ax, color="#1a1a1a", linewidth=2.2, zorder=4)

    geoms = list(gdf.geometry)
    if county_labels:
        for c in range(ia.n):
            p = geoms[c].centroid
            ax.annotate(ia.names[c], (p.x, p.y), ha="center", va="center",
                        fontsize=4.6, color="#2b2b2b", zorder=5)
    for d in range(k):
        p = dis.loc[d + 1].geometry.representative_point()
        ax.annotate(f"{d + 1}\n{plan.dp[d]:,}", (p.x, p.y), ha="center", va="center",
                    fontsize=12.5, fontweight="bold", color="#111111", zorder=6,
                    bbox=dict(boxstyle="round,pad=0.34", fc="white", ec="#333333",
                              lw=1.0, alpha=0.92))

    ax.set_title(f"Iowa congressional districts, k = {k}\n"
                 f"whole counties, rook contiguity, ideal population "
                 f"{st['ideal']:,.0f}", fontsize=15, fontweight="bold", pad=12)
    foot = (f"overall range {st['range']:,} people    |    max deviation "
            f"{st['max_dev']:,.1f} ({st['max_dev_pct']:.4f}% of ideal)    |    "
            f"length-width {st['lw_total_km']:,.0f} km    |    perimeter "
            f"{st['perimeter_km']:,.0f} km")
    if "reock" in st:
        foot += (f"\nReock min {min(st['reock']):.3f} / mean "
                 f"{sum(st['reock']) / k:.3f}     Polsby-Popper min "
                 f"{min(st['polsby_popper']):.3f} / mean "
                 f"{sum(st['polsby_popper']) / k:.3f}")
    fig.text(0.5, 0.05, foot, ha="center", fontsize=9, color="#333333")
    fig.text(0.5, 0.014, "Population: 2020 Census PL 94-171. Boundaries: Census "
             "cb_2020. Rules: Iowa Code ch. 42. No political data used.",
             ha="center", fontsize=7, color="#777777")
    ax.set_axis_off()
    ax.set_aspect("equal")
    plt.subplots_adjust(top=0.90, bottom=0.11)
    fig.savefig(path, dpi=190, facecolor="white")
    plt.close(fig)


# --------------------------------------------------------------------------- #
def generate(ia, k, target, mode, time_limit, seed, radius, verbose=True,
             workers=1, shape=None, cap=None, patience=5, diminishing=False,
             hint_asg=None, blocks=None):
    """Search for a legal plan. Stops when one is found, when `patience`
    consecutive attempts fail to improve the best, or when `time_limit`
    seconds elapse — whichever comes first.

    With `diminishing`, also stops early if the most recent improvement was
    less than 1% of the first one — the search has hit the point of
    diminishing returns and there is little to gain from waiting.
    """
    ideal = ia.total / k
    if k == 1:
        return Plan(ia, [0] * ia.n, 1, shape, cap), 1
    deadline = time.time() + time_limit
    best, best_viol, tries = None, None, 0
    last_improvement = 0
    first_gain = None

    # A banked plan from a previous run seeds the best-known starting point,
    # but does NOT short-circuit the search. Each seed still explores from
    # scratch; the hint just sets the bar they have to beat.
    if hint_asg is not None:
        hint = Plan(ia, hint_asg, k, shape, cap)
        if hint.all_ok():
            hv = hint.violation(mode, ideal)
            best, best_viol = hint, hv
            last_improvement = 0
            first_gain = max(hv, 1)
            if verbose:
                print(f"  seed bank baseline: range {hv:,}"
                      f"{'   LEGAL' if hv <= target else ''}", flush=True)

    while time.time() < deadline:
        tries += 1
        rng = random.Random(seed + 9973 * tries)
        p = seed_plan(ia, k, rng, shape, cap, blocks=blocks)
        left = deadline - time.time()
        p = anneal(p, target, mode, ideal, rng, 60_000,
                   time.time() + min(0.35 * left, 25.0))
        p = polish(p, target, mode, ideal, time.time() + min(0.3 * left, 20.0))
        v0 = p.violation(mode, ideal)
        note = ""
        if v0 > target:
            p2, note = repair(p, target, mode, ideal, radius,
                              max(5.0, min(45.0, deadline - time.time())),
                              workers=workers)
            if p2.violation(mode, ideal) < v0:
                p = p2
        viol = p.violation(mode, ideal)
        if viol <= target:
            p = polish(p, target, mode, ideal,
                       time.time() + min(20.0, max(2.0, deadline - time.time())))
            viol = p.violation(mode, ideal)
        if best is None or (viol, p.perimeter_km) < (best_viol, best.perimeter_km):
            gain = (best_viol - viol) if best_viol is not None else max(viol, 1)
            if first_gain is None:
                first_gain = max(gain, 1)
            best, best_viol = p, viol
            last_improvement = tries
        if verbose:
            print(f"  attempt {tries}: anneal+polish {v0:>9,} -> {viol:>7,}   "
                  f"perimeter {p.perimeter_km:>6,.0f} km"
                  f"{'   LEGAL' if viol <= target else ''}"
                  f"{'   [' + note + ']' if note else ''}", flush=True)
        if best_viol <= target:
            break
        stalled = tries - last_improvement
        if stalled >= patience:
            if verbose:
                print(f"  stalled: no improvement in {stalled} attempt(s)", flush=True)
            break
        if diminishing and first_gain and stalled >= 2:
            last_gain = best_viol - viol  # gain from the most recent improvement
            if last_gain < 0.01 * first_gain:
                if verbose:
                    print(f"  diminishing returns: last gain {last_gain:.0f} < "
                          f"1% of first {first_gain:.0f}", flush=True)
                break
    return best, tries


def ratchet(ia: Iowa, k, target, mode, power, time_limit, seed, radius,
            workers=1, prove_each=False, verbose=True, patience=5,
            diminishing=False, hint_asg=None, blocks=None):
    """Establish feasibility, then tighten a compactness cap until it stops giving.

    Phase 1 asks only whether a legal map exists at all, cheaply. If the
    heuristic comes up empty the question goes to CP-SAT, which can answer it
    definitively rather than leaving it open.

    Phase 2 ratchets: each rung caps shape_cost slightly below what the current
    map achieves and re-searches from that map. A rung that fails halves the step
    rather than ending the climb, so the ladder converges on the frontier instead
    of stopping at the first refusal.

    Phase 3 asks CP-SAT to prove the result cannot be improved along its
    boundary. Returns (plan_or_None, info).
    """
    ideal = ia.total / k
    t0 = time.time()
    deadline = t0 + time_limit
    info = {"power": power, "feasibility": None, "rungs": [], "proof": None,
            "start_cost": None, "final_cost": None}

    def snapshot(p):
        pps = [p.pp(d) for d in range(k)]
        return {"cost": p.shape_cost(), "min_pp": min(pps), "mean_pp": sum(pps) / k,
                "perimeter_km": p.perimeter_km, "range": max(p.dp) - min(p.dp)}

    # -- phase 1: is a legal map possible at all? ---------------------------
    # Short and patience-based: stops as soon as a legal map is found, not
    # after a fixed time slice. The escalation to exact CP-SAT only happens
    # if the heuristic truly can't find anything.
    probe_budget = min(max(15.0, 0.15 * time_limit), 30.0)
    if verbose:
        print(f"\nphase 1  feasibility probe (patience {patience}, max {probe_budget:.0f}s)")
    plan, _ = generate(ia, k, target, mode, probe_budget, seed, radius,
                       verbose=verbose, workers=workers, patience=patience,
                       diminishing=diminishing, hint_asg=hint_asg,
                       blocks=blocks)
    legal = plan is not None and plan.violation(mode, ideal) <= target

    if legal:
        info["feasibility"] = {"verdict": "feasible", "proved": False,
                               "message": f"probe found a legal map in "
                                          f"{time.time() - t0:.1f}s"}
    else:
        budget = min(max(20.0, 0.35 * time_limit), 150.0)
        if verbose:
            print(f"  nothing legal found — escalating to exact CP-SAT ({budget:.0f}s)")
        verdict, asg, msg = exact_feasible(ia, k, target, mode, budget, workers,
                                           hint=plan.asg if plan else None)
        info["feasibility"] = {"verdict": verdict, "proved": verdict == "infeasible",
                               "message": msg}
        if verbose:
            print(f"  {msg}")
        if verdict == "infeasible":
            return None, info
        if verdict != "feasible":
            return plan, info
        plan = Plan(ia, asg, k)

    # -- phase 2: tighten until it stops giving -----------------------------
    best = Plan(ia, plan.asg, k, power)
    cost = best.shape_cost()
    info["start_cost"] = cost
    # The final proof runs on the improved map, whose band is usually wider than
    # the one we started from, so it needs a real slice rather than a token one.
    reserve = min(max(15.0, 0.10 * time_limit), 30.0)
    if verbose:
        s = snapshot(best)
        print(f"\nphase 2  ratchet (power {power:g}, "
              f"start shape cost {cost:.4f}, worst PP {s['min_pp']:.4f})")

    # Each rung hands a boundary band to CP-SAT and takes the exact optimum for
    # a perimeter objective weighted toward the districts the power slider cares
    # about. When a radius can no longer improve, widen it: the neighbourhood
    # grows, the standard gets stricter, and each success re-weights the
    # objective around the new map. Re-running the heuristic from scratch does
    # not work here — a random restart is as hard as the original problem and
    # nearly always lands worse than the incumbent.
    rung, r, max_r = 0, max(1, radius), max(4, radius + 3)
    stalled_at, retries = None, 0
    while time.time() < deadline - reserve and r <= max_r:
        rung += 1
        left = deadline - reserve - time.time()
        slice_s = max(8.0, min(left, 25.0))
        w = shape_weights(best, power)
        verdict, cand, msg = band_optimize(best, target, mode, ideal, r,
                                           slice_s, workers, weights=w)
        new_cost = cand.shape_cost(power) if verdict == "improved" else cost
        accepted = verdict == "improved" and new_cost < cost - 1e-9

        # A rung can find a lower weighted perimeter that still does not lower
        # the power mean; that is not an improvement by the slider's measure.
        if accepted:
            status = "improved"
        elif verdict == "optimal":
            status = "optimal"
        elif verdict == "improved":
            status = "no gain"
        else:
            status = "timeout"

        entry = {"rung": rung, "radius": r, "verdict": verdict, "status": status,
                 "accepted": accepted, "message": msg,
                 **snapshot(cand if accepted else best)}
        info["rungs"].append(entry)
        if verbose:
            print(f"  rung {rung:>2} (radius {r}): {status:8s} "
                  f"cost {entry['cost']:7.4f}  worst PP {entry['min_pp']:.4f}  "
                  f"perim {entry['perimeter_km']:>6,.0f} km  "
                  f"range {entry['range']:>5,}  "
                  f"{'ACCEPT' if accepted else 'widening band'}", flush=True)

        if accepted:
            best, cost = Plan(ia, cand.asg, k, power), new_cost
            stalled_at, retries = None, 0
        else:
            if verdict == "optimal":
                # this radius is exhausted; only a wider band can help now
                stalled_at = r
                r, retries = r + 1, 0
            elif prove_each and retries < 2 and time.time() < deadline - reserve:
                # the solver ran out of time rather than proving anything. With
                # prove-each-rung the point is not to widen until the current
                # radius is genuinely settled, so try it again.
                retries += 1
                if verbose:
                    print(f"            not proven — retrying radius {r} "
                          f"({retries}/2)", flush=True)
            else:
                r, retries = r + 1, 0

    info["final_cost"] = cost
    info["max_radius_proved"] = stalled_at

    # -- phase 3: how good is this, provably? -------------------------------
    # Uniform weights here: the claim people care about is the statutory
    # 42.4(4)(b) perimeter test, not the slider-weighted objective.
    # Don't dump the entire remaining budget into the proof — it's a nice-to-have,
    # not the main event. Cap it at the reserve amount.
    left = max(8.0, min(deadline - time.time(), reserve))
    if verbose:
        print(f"\nphase 3  band-optimality proof ({left:.0f}s, total perimeter)")
    verdict, proved, msg = band_optimize(best, target, mode, ideal,
                                         max(1, radius), left, workers)
    if verdict == "improved":
        best = Plan(ia, proved.asg, k, power)
        info["final_cost"] = best.shape_cost(power)
    info["proof"] = {"verdict": verdict, "message": msg}
    if verbose:
        print(f"  {verdict}: {msg}")
    return best, info


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Generate a legal Iowa congressional map from whole counties.")
    ap.add_argument("-k", "--districts", type=int, required=True,
                    help="number of districts to draw")
    ap.add_argument("--max-deviation", type=int, default=100,
                    help="population tolerance in people (default 100; the 2021 "
                         "enacted map has an overall range of 94)")
    ap.add_argument("--deviation-mode", choices=["range", "ideal"], default="range",
                    help="'range' = largest minus smallest district (default); "
                         "'ideal' = largest departure from ideal")
    ap.add_argument("--time-limit", type=float, default=600.0,
                    help="hard ceiling in seconds (default 600). The search "
                         "normally stops earlier via --patience")
    ap.add_argument("--patience", type=int, default=5,
                    help="stop after this many consecutive attempts without "
                         "improvement (default 5)")
    ap.add_argument("--diminishing-returns", action="store_true",
                    help="also stop early when the most recent gain is less "
                         "than 1%% of the first one")
    ap.add_argument("--hint", default=None,
                    help="CSV file with a known-good county,district assignment "
                         "to try before random seeding (from the seed bank)")
    ap.add_argument("--band-radius", type=int, default=1,
                    help="how many county rings around each district boundary the "
                         "exact solver may re-assign (default 1; --ratchet widens "
                         "this itself as each radius is exhausted)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--ratchet", action="store_true",
                    help="confirm a legal map is possible first, then improve "
                         "compactness exactly over widening boundary bands, then "
                         "prove the result cannot be bettered along its boundary")
    ap.add_argument("--shape-power", type=float, default=3.0,
                    help="exponent of the power mean over per-district "
                         "Polsby-Popper: 1 optimises the whole plan evenly, "
                         "higher values concentrate on the worst district "
                         "(default 3)")
    ap.add_argument("--prove-each-rung", action="store_true",
                    help="widen the band only once the current radius is provably "
                         "exhausted, retrying a rung that merely ran out of time. "
                         "Slower, but the ladder cannot step past an improvement "
                         "it never had time to find")
    ap.add_argument("--workers", type=int, default=0,
                    help="CP-SAT threads (default: one per core; use 1 for "
                         "reproducible runs)")
    ap.add_argument("--blocks", action="store_true",
                    help="use co-occurrence memory to pre-merge counties into "
                         "blocks for faster seeding. Off by default because it "
                         "reduces map diversity — the memory accumulates "
                         "regardless, this flag only controls whether it is used")
    ap.add_argument("--no-bank", action="store_true",
                    help="do not load the seed bank for this run. Used for "
                         "seeds after the first in best-of-N so they explore "
                         "independently")
    ap.add_argument("--queen", action="store_true",
                    help="allow corner-only contiguity (queen adjacency). "
                         "Iowa Code 42.4(2) says corners do not count, so the "
                         "default is rook; this overrides it for high-k maps "
                         "or exploration")
    ap.add_argument("--datadir", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data"))
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--png", action="store_true",
                    help="also render a PNG of the map. Needs geopandas and "
                         "matplotlib; everything else runs on ortools alone")
    ap.add_argument("--no-map", action="store_true",
                    help="skip the county outlines entirely, so Reock is not "
                         "reported. Population and the Iowa Code tests are "
                         "unaffected")
    ap.add_argument("--no-county-labels", action="store_true")
    args = ap.parse_args(argv)
    if args.workers <= 0:
        args.workers = default_workers(1)

    missing = [f for f in ("iowa_counties.csv", "iowa_adjacency.json")
               if not os.path.exists(os.path.join(args.datadir, f))]
    if missing:
        print(f"missing data file(s) in {args.datadir}: {', '.join(missing)}\n\n"
              f"The data bundle ships next to this script as ./data. If it did not\n"
              f"come along, rebuild it from primary sources with:\n\n"
              f"    python3 build_data.py --pdf <2020 census county pdf> "
              f"--outdir {args.datadir}\n\n"
              f"or point --datadir at wherever you keep it.")
        return 3
    if not args.no_map and not os.path.exists(
            os.path.join(args.datadir, "iowa_counties.geojson")):
        print(f"note: {args.datadir}/iowa_counties.geojson is missing, so Reock\n"
              f"will not be reported. Population, contiguity, Polsby-Popper and the\n"
              f"Iowa Code compactness tests all still work. Rebuild it with:\n"
              f"    python export_geojson.py --datadir {args.datadir}\n")
        args.no_map = True

    ia = Iowa(args.datadir, queen=args.queen)
    k = args.districts
    ideal = ia.total / k
    print(f"Iowa 2020 population {ia.total:,} across {ia.n} counties")
    print(f"k = {k} -> ideal district population {ideal:,.2f}")
    print(f"target: {args.deviation_mode} deviation <= {args.max_deviation:,} people")
    print(f"(Iowa Code 42.4(1) statutory ceiling is 1% of ideal = "
          f"{0.01 * ideal:,.0f} people)\n")

    ok, why = preflight(ia, k, args.max_deviation, args.deviation_mode)
    if not ok:
        print(why)
        return 2

    t0 = time.time()
    ratchet_info = None

    # Seed bank: load a known-good assignment for this k if one exists.
    # Skip when --no-bank is set (used for seeds after the first in best-of-N).
    hint_asg = None
    bank_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bank")
    bank_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bank")
    bank_file = os.path.join(bank_dir, f"k{k}.csv")
    hint_file = args.hint or bank_file
    if hint_file and os.path.exists(hint_file) and not args.no_bank:
        try:
            hint_asg = []
            with open(hint_file) as fh:
                for row in csv.DictReader(fh):
                    hint_asg.append(int(row["district"]) - 1)
            if len(hint_asg) != ia.n:
                hint_asg = None
            elif verbose_hint := (hint_file == bank_file):
                print(f"loaded seed bank: {hint_file}")
        except Exception:
            hint_asg = None

    # Derive blocks from co-occurrence memory for a faster seed.
    # Blocks are opt-in (--blocks flag): the memory accumulates on every
    # legal run regardless, but using it reduces diversity because all seeds
    # converge to the same structural basin.
    blocks = None
    if args.blocks and not args.no_bank:
        blocks = derive_blocks(k, ia)
        if blocks:
            print(f"block memory: {len(blocks)} blocks from co-occurrence data "
                  f"(reducing seed from {ia.n} entities)")

    if args.ratchet:
        plan, ratchet_info = ratchet(
            ia, k, args.max_deviation, args.deviation_mode, args.shape_power,
            args.time_limit, args.seed, args.band_radius, args.workers,
            prove_each=args.prove_each_rung,
            patience=args.patience, diminishing=args.diminishing_returns,
            hint_asg=hint_asg, blocks=blocks)
        tries = len(ratchet_info["rungs"])
        if plan is None:
            print(f"\n{ratchet_info['feasibility']['message']}")
            return 2
    else:
        plan, tries = generate(ia, k, args.max_deviation, args.deviation_mode,
                               args.time_limit, args.seed, args.band_radius,
                               workers=args.workers, patience=args.patience,
                               diminishing=args.diminishing_returns,
                               hint_asg=hint_asg, blocks=blocks)
    viol = plan.violation(args.deviation_mode, ideal)
    legal = viol <= args.max_deviation

    geo = None if args.no_map else Geo(ia, args.datadir)
    st = measure(ia, plan, geo)
    st["shape_power"] = args.shape_power if args.ratchet else None
    st["shape_cost"] = plan.shape_cost(args.shape_power)
    st["compactness_floor"] = compactness_floor(k)
    st["meets_floor"] = legal and min(st["polsby_popper"]) >= st["compactness_floor"]
    if ratchet_info is not None:
        st["ratchet"] = ratchet_info

    print(f"\n{'LEGAL MAP FOUND' if legal else 'NO LEGAL MAP WITHIN BUDGET'}"
          f"   ({tries} attempt(s), {time.time() - t0:.1f}s)\n")
    hdr = (f"{'dist':>4} {'population':>12} {'dev from ideal':>15} {'counties':>9} "
           f"{'L-W km':>8} {'PolsPop':>8}")
    print(hdr + ("   Reock" if geo else ""))
    for d in sorted(range(k), key=lambda d: -plan.dp[d]):
        line = (f"{d + 1:>4} {plan.dp[d]:>12,} {plan.dp[d] - ideal:>+15,.2f} "
                f"{len(plan.mem[d]):>9} {st['lw_km'][d]:>8.1f} "
                f"{st['polsby_popper'][d]:>8.3f}")
        if geo:
            line += f"   {st['reock'][d]:.3f}"
        print(line)
    print(f"\noverall range      {st['range']:,} people")
    print(f"max deviation      {st['max_dev']:,.2f} "
          f"({st['max_dev_pct']:.5f}% of ideal)")
    print(f"contiguity         {'PASS' if plan.all_ok() else 'FAIL'} "
          f"(rook; corner-only touches rejected)")
    print(f"county splits      0 (whole counties by construction)")
    print(f"length-width       {st['lw_total_km']:,.1f} km cumulated "
          f"[42.4(4)(a), lower is better]")
    print(f"perimeter          {st['perimeter_km']:,.0f} km cumulated "
          f"[42.4(4)(b), lower is better]")
    print(f"statutory 1% test  "
          f"{'PASS' if st['max_dev'] <= 0.01 * ideal else 'FAIL'}")
    print(f"worst district     Polsby-Popper {min(st['polsby_popper']):.3f} "
          f"(mean {sum(st['polsby_popper']) / k:.3f})")
    floor = compactness_floor(k)
    worst_pp = min(st["polsby_popper"])
    if legal:
        if worst_pp >= floor:
            print(f"compactness floor  PASS (worst PP {worst_pp:.3f} >= {floor:.2f})")
        else:
            print(f"compactness floor  BELOW STANDARD (worst PP {worst_pp:.3f} < {floor:.2f})")
    if ratchet_info is not None:
        acc = sum(1 for r in ratchet_info["rungs"] if r["accepted"])
        sc, fc = ratchet_info["start_cost"], ratchet_info["final_cost"]
        if sc is not None and fc is not None:
            print(f"ratchet            {acc} of {len(ratchet_info['rungs'])} rungs "
                  f"improved; shape cost {sc:.4f} -> {fc:.4f}")
        else:
            print(f"ratchet            phase 2 did not run — feasibility was not established")
        print(f"feasibility        {ratchet_info['feasibility']['verdict']}"
              f"{' (proved)' if ratchet_info['feasibility'].get('proved') else ''}")
        if ratchet_info.get("proof"):
            print(f"optimality         {ratchet_info['proof']['verdict']} — "
                  f"{ratchet_info['proof']['message']}")

    os.makedirs(args.outdir, exist_ok=True)
    tag = f"k{k}_dev{args.max_deviation}_seed{args.seed}"
    with open(os.path.join(args.outdir, f"plan_{tag}.csv"), "w") as fh:
        fh.write("county,district,population\n")
        for c in range(ia.n):
            fh.write(f"{ia.names[c]},{plan.asg[c] + 1},{ia.pop[c]}\n")
    json.dump(st, open(os.path.join(args.outdir, f"plan_{tag}.json"), "w"), indent=2)
    print(f"\nwrote {args.outdir}/plan_{tag}.csv")

    # Seed bank: if this plan is legal, save it as the warm-start hint for
    # next time and update the co-occurrence memory for block derivation.
    if legal:
        bank_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bank")
        os.makedirs(bank_dir, exist_ok=True)
        # Update co-occurrence memory for block derivation
        n_runs = update_cooccurrence(k, plan.asg, ia)
        bank_metrics = os.path.join(bank_dir, f"k{k}.json")
        bank_csv = os.path.join(bank_dir, f"k{k}.csv")
        prev = None
        if os.path.exists(bank_metrics):
            try:
                prev = json.load(open(bank_metrics))
            except Exception:
                pass
        cur_pp = min(st["polsby_popper"])
        cur_perim = st["perimeter_km"]
        # Bank on worst-district PP first, then perimeter
        should_bank = (
            prev is None
            or cur_pp > prev.get("min_pp", 0)
            or (abs(cur_pp - prev.get("min_pp", 0)) < 1e-6
                and cur_perim < prev.get("perimeter_km", float("inf")))
        )
        if should_bank:
            with open(bank_csv, "w") as fh:
                fh.write("county,district,population\n")
                for c in range(ia.n):
                    fh.write(f"{ia.names[c]},{plan.asg[c] + 1},{ia.pop[c]}\n")
            json.dump({"min_pp": cur_pp, "perimeter_km": cur_perim,
                       "range": st["range"], "seed": args.seed},
                      open(bank_metrics, "w"), indent=2)
            print(f"seed bank: new best for k={k} "
                  f"(worst PP {cur_pp:.4f}, perimeter {cur_perim:,.0f} km)")

    if args.png:
        png = os.path.join(args.outdir, f"plan_{tag}.png")
        try:
            draw(ia, plan, args.datadir, st, png,
                 county_labels=not args.no_county_labels)
            print(f"wrote {png}")
        except ImportError as exc:
            print(f"note: --png needs geopandas and matplotlib ({exc}). The CSV "
                  f"and metrics were written; the web UI draws its own map.")
    return 0 if legal else 1


if __name__ == "__main__":
    sys.exit(main())
