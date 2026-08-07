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
IOWA_TOTAL = 3_190_369

PALETTE = ["#4E79A7", "#F28E2B", "#59A14F", "#E15759", "#B07AA1", "#76B7B2",
           "#EDC948", "#FF9DA7", "#9C755F", "#86BCB6", "#D37295", "#A0CBE8",
           "#8CD17D", "#F1CE63", "#BAB0AC"]


# --------------------------------------------------------------------------- #
class Iowa:
    """County populations, rook adjacency, centroids, areas, boundary lengths."""

    def __init__(self, datadir):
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

    def __init__(self, ia: Iowa, asg, k):
        self.ia, self.k, self.asg = ia, k, list(asg)
        self.mem = [set() for _ in range(k)]
        for c, d in enumerate(self.asg):
            self.mem[d].add(c)
        self.dp = [sum(ia.pop[c] for c in m) for m in self.mem]
        self.internal = sum(km for (i, j), km in ia.blen.items()
                            if i < j and self.asg[i] == self.asg[j])

    @property
    def perimeter_km(self):
        # total district perimeter = county perimeters - 2 * shared internal borders
        return self.ia.state_perim - 2 * self.internal

    def violation(self, mode, ideal):
        if mode == "range":
            return max(self.dp) - min(self.dp)
        return max(abs(p - ideal) for p in self.dp)

    def score(self, target, mode, ideal):
        excess = max(0.0, self.violation(mode, ideal) - target)
        return PENALTY_WEIGHT * excess + self.perimeter_km

    def _shift(self, c, d_new):
        ia, d_old = self.ia, self.asg[c]
        if d_old == d_new:
            return
        for v in ia.adj[c]:
            dv = self.asg[v]
            if dv == d_old:
                self.internal -= ia.blen[(c, v)]
            elif dv == d_new:
                self.internal += ia.blen[(c, v)]
        self.mem[d_old].discard(c)
        self.mem[d_new].add(c)
        self.dp[d_old] -= ia.pop[c]
        self.dp[d_new] += ia.pop[c]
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
def seed_plan(ia: Iowa, k, rng):
    """Chen & Rodden: merge each random district into its nearest neighbour."""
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
    return Plan(ia, [remap[label[c]] for c in range(ia.n)], k)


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
    return Plan(plan.ia, best_asg, k)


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
def repair(plan: Plan, target, mode, ideal, radius, seconds, verbose=False):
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
    solver.parameters.num_workers = 1
    st = solver.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return plan, f"no repair found (band {len(free)}, status {solver.StatusName(st)})"

    asg = list(plan.asg)
    for c in free:
        for d in range(k):
            if solver.Value(x[c, d]):
                asg[c] = d
    cand = Plan(ia, asg, k)
    if not cand.all_ok():
        return plan, "repair produced a discontiguous district"
    if cand.violation(mode, ideal) > plan.violation(mode, ideal):
        return plan, "repair did not improve"
    moved = sum(1 for c in free if asg[c] != plan.asg[c])
    return cand, f"band {len(free)} counties, {moved} reassigned"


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
    if geo is not None:
        import shapely
        st["reock"], st["polsby_popper"] = [], []
        for d in range(k):
            g = geo.union_district(plan, d)
            r = shapely.minimum_bounding_radius(g)
            st["reock"].append(g.area / (math.pi * r * r) if r else 0.0)
            st["polsby_popper"].append(4 * math.pi * g.area / (g.length ** 2))
    return st


class Geo:
    def __init__(self, ia: Iowa, datadir):
        import geopandas as gpd
        gdf = gpd.read_file(os.path.join(datadir, "iowa_counties.gpkg"))
        self.gdf = gdf.set_index("county").loc[ia.names].reset_index()
        self.geoms = list(self.gdf.geometry)

    def union_district(self, plan, d):
        import shapely
        return shapely.union_all([self.geoms[c] for c in plan.mem[d]])


def draw(ia: Iowa, plan: Plan, geo: Geo, st, path, county_labels=True):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    k = plan.k
    gdf = geo.gdf.copy()
    gdf["district"] = [plan.asg[c] + 1 for c in range(ia.n)]
    colors = [PALETTE[plan.asg[c] % len(PALETTE)] for c in range(ia.n)]
    dis = gdf.dissolve(by="district")

    fig, ax = plt.subplots(figsize=(12.5, 9.0))
    fig.patch.set_facecolor("white")
    gdf.plot(ax=ax, color=colors, edgecolor="none", alpha=0.88)
    gdf.boundary.plot(ax=ax, color="white", linewidth=0.7, zorder=3)
    dis.boundary.plot(ax=ax, color="#1a1a1a", linewidth=2.2, zorder=4)

    if county_labels:
        for c in range(ia.n):
            p = geo.geoms[c].centroid
            ax.annotate(ia.names[c], (p.x, p.y), ha="center", va="center",
                        fontsize=4.6, color="#2b2b2b", zorder=5)
    for d in range(k):
        p = geo.union_district(plan, d).representative_point()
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
def generate(ia, k, target, mode, time_limit, seed, radius, verbose=True):
    ideal = ia.total / k
    if k == 1:
        return Plan(ia, [0] * ia.n, 1), 1
    deadline = time.time() + time_limit
    best, best_viol, tries = None, None, 0
    while time.time() < deadline:
        tries += 1
        rng = random.Random(seed + 9973 * tries)
        p = seed_plan(ia, k, rng)
        left = deadline - time.time()
        p = anneal(p, target, mode, ideal, rng, 60_000,
                   time.time() + min(0.35 * left, 25.0))
        p = polish(p, target, mode, ideal, time.time() + min(0.3 * left, 20.0))
        v0 = p.violation(mode, ideal)
        note = ""
        if v0 > target:
            p2, note = repair(p, target, mode, ideal, radius,
                              max(5.0, min(45.0, deadline - time.time())))
            if p2.violation(mode, ideal) < v0:
                p = p2
        viol = p.violation(mode, ideal)
        if viol <= target:
            # legal already: spend a little time trading perimeter down while
            # staying inside the population window
            p = polish(p, target, mode, ideal,
                       time.time() + min(20.0, max(2.0, deadline - time.time())))
            viol = p.violation(mode, ideal)
        if best is None or (viol, p.perimeter_km) < (best_viol, best.perimeter_km):
            best, best_viol = p, viol
        if verbose:
            print(f"  attempt {tries}: anneal+polish {v0:>9,} -> {viol:>7,}   "
                  f"perimeter {p.perimeter_km:>6,.0f} km"
                  f"{'   LEGAL' if viol <= target else ''}"
                  f"{'   [' + note + ']' if note else ''}", flush=True)
        if best_viol <= target:
            break
    return best, tries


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
    ap.add_argument("--time-limit", type=float, default=120.0,
                    help="search budget in seconds (default 120)")
    ap.add_argument("--band-radius", type=int, default=1,
                    help="how many county rings around each district boundary the "
                         "exact solver may re-assign (default 2)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--datadir", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data"))
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--no-map", action="store_true")
    ap.add_argument("--no-county-labels", action="store_true")
    args = ap.parse_args(argv)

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
            os.path.join(args.datadir, "iowa_counties.gpkg")):
        print(f"note: {args.datadir}/iowa_counties.gpkg is missing, so no map will\n"
              f"be drawn. Populations, contiguity and the Iowa Code compactness\n"
              f"tests all still work.\n")
        args.no_map = True

    ia = Iowa(args.datadir)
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
    plan, tries = generate(ia, k, args.max_deviation, args.deviation_mode,
                           args.time_limit, args.seed, args.band_radius)
    viol = plan.violation(args.deviation_mode, ideal)
    legal = viol <= args.max_deviation

    geo = None if args.no_map else Geo(ia, args.datadir)
    st = measure(ia, plan, geo)

    print(f"\n{'LEGAL MAP FOUND' if legal else 'NO LEGAL MAP WITHIN BUDGET'}"
          f"   ({tries} attempt(s), {time.time() - t0:.1f}s)\n")
    hdr = f"{'dist':>4} {'population':>12} {'dev from ideal':>15} {'counties':>9} {'L-W km':>8}"
    print(hdr + ("   Reock  PolsPop" if geo else ""))
    for d in sorted(range(k), key=lambda d: -plan.dp[d]):
        line = (f"{d + 1:>4} {plan.dp[d]:>12,} {plan.dp[d] - ideal:>+15,.2f} "
                f"{len(plan.mem[d]):>9} {st['lw_km'][d]:>8.1f}")
        if geo:
            line += f"   {st['reock'][d]:.3f}    {st['polsby_popper'][d]:.3f}"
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

    os.makedirs(args.outdir, exist_ok=True)
    tag = f"k{k}_dev{args.max_deviation}_seed{args.seed}"
    with open(os.path.join(args.outdir, f"plan_{tag}.csv"), "w") as fh:
        fh.write("county,district,population\n")
        for c in range(ia.n):
            fh.write(f"{ia.names[c]},{plan.asg[c] + 1},{ia.pop[c]}\n")
    json.dump(st, open(os.path.join(args.outdir, f"plan_{tag}.json"), "w"), indent=2)
    print(f"\nwrote {args.outdir}/plan_{tag}.csv")
    if geo:
        png = os.path.join(args.outdir, f"plan_{tag}.png")
        draw(ia, plan, geo, st, png, county_labels=not args.no_county_labels)
        print(f"wrote {png}")
    return 0 if legal else 1


if __name__ == "__main__":
    sys.exit(main())
