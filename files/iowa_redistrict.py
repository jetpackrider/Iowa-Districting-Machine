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
import collections
import csv
import json
import math
import os
import random
import sys
import time

PENALTY_WEIGHT = 1000.0   # people-equivalent cost of 1 km of district perimeter
SHAPE_WEIGHT = 1000.0     # puts shape_cost on the same scale as perimeter in km
# Dispersion is measured and reported, not optimised against. It is a real and
# complementary signal -- on one map a district scored 0.368 Polsby-Popper and
# 0.928 dispersion (tight, ragged edge) while another scored 0.381 and 0.623
# (smooth edge, drawn out), so the boundary measure alone does not see a long
# smooth ribbon, which is exactly what bisection likes to produce.
#
# But putting it in the objective made every map worse, measured at weight 400
# against weight 0 over three seeds: perimeter rose on all three (7,013 ->
# 7,648 km, 6,510 -> 7,467, 6,384 -> 7,040), mean Polsby-Popper fell, and mean
# dispersion itself fell (0.551 -> 0.506). score() runs in the anneal inner
# loop, so a term that costs anything buys fewer iterations, and fewer
# iterations lose more than a better objective wins. Raise this only alongside
# a longer budget, and check the same A/B before believing it helped.
DISPERSION_WEIGHT = 0.0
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
    if k <= 6: return 0.08
    # With precinct splitting (k > 6), districts are smaller and can be
    # more compact, but packing k of them into the state is harder.
    if k <= 20: return 0.15
    if k <= 50: return 0.15
    return 0.12  # k up to 100 (Iowa House)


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
    """Loads either county or precinct data and builds the adjacency graph.

    The unit parameter selects the data files:
      "counties"  → iowa_counties.csv + iowa_adjacency.json
      "precincts" → iowa_precincts.csv + iowa_precincts_adjacency.json

    Everything downstream (Plan, generate, anneal, polish, repair, ratchet)
    is graph-generic — it works on any set of nodes and edges.
    """

    def __init__(self, datadir, queen=False, unit="counties"):
        self.unit = unit
        self.names, self.pop, self.x, self.y, self.area, self.perim = [], [], [], [], [], []

        if unit == "blocks":
            csv_file = os.path.join(datadir, "iowa_blocks.csv")
            adj_file = os.path.join(datadir, "iowa_blocks_adjacency.json")
            name_col = "geoid"
        elif unit == "precincts":
            csv_file = os.path.join(datadir, "iowa_precincts.csv")
            adj_file = os.path.join(datadir, "iowa_precincts_adjacency.json")
            name_col = "precinct"
        else:
            csv_file = os.path.join(datadir, "iowa_counties.csv")
            adj_file = os.path.join(datadir, "iowa_adjacency.json")
            name_col = "county"

        # Which county each unit belongs to. For counties that is the unit
        # itself; for precincts it is the parent, which is what lets a
        # legislative map report how many counties it had to split.
        self.county = []
        # For blocks, the precinct they sit in. A block plan is exact but has
        # no drawable geometry, so this is what lets it be rolled up to
        # something the map can show.
        self.parent = [] if unit == "blocks" else None
        # Which incorporated city each unit sits in, empty outside one.
        # §42.4(3) counts split cities alongside split counties.
        self.city = []
        with open(csv_file) as fh:
            for row in csv.DictReader(fh):
                self.names.append(row[name_col])
                self.county.append(row.get("county", row[name_col]))
                self.city.append(row.get("city", ""))
                if self.parent is not None:
                    self.parent.append(row["precinct"])
                self.pop.append(int(row["population"]))
                self.x.append(float(row["x_utm"]))
                self.y.append(float(row["y_utm"]))
                self.area.append(float(row["area_km2"]))
                self.perim.append(float(row["perim_km"]))
        self.n = len(self.pop)
        self.total = sum(self.pop)
        self.idx = {n: i for i, n in enumerate(self.names)}
        self.state_perim = sum(self.perim)

        # The precinct table predates city awareness, and rebuilding it needs
        # the TIGER shapefiles it was made from. Every block knows its
        # precinct and its city, so a precinct's city is the one holding most
        # of its people -- derived here rather than rebuilt there, which makes
        # holding cities whole work at precinct precision from the shipped
        # files alone. City limits do not follow precinct lines, so a precinct
        # straddling a limit is assigned wholesale to the city holding its
        # majority; block-level measurement afterwards reports what that cost.
        if unit == "precincts" and not any(self.city):
            votes = {}
            bpath = os.path.join(datadir, "iowa_blocks.csv")
            if os.path.exists(bpath):
                with open(bpath) as fh:
                    for row in csv.DictReader(fh):
                        if not row.get("city"):
                            continue
                        v = votes.setdefault(row["precinct"], {})
                        v[row["city"]] = v.get(row["city"], 0) + int(row["population"])
                for i, name in enumerate(self.names):
                    v = votes.get(name)
                    if v:
                        self.city[i] = max(v, key=v.get)

        adj = [[] for _ in range(self.n)]
        self.blen = {}
        for rec in json.load(open(adj_file)):
            km = float(rec[2]) if len(rec) > 2 else 1.0
            if unit != "counties":
                # Precinct and block adjacency use integer indices
                i, j = int(rec[0]), int(rec[1])
            else:
                # County adjacency uses name strings
                i, j = self.idx[rec[0]], self.idx[rec[1]]
            adj[i].append(j)
            adj[j].append(i)
            self.blen[(i, j)] = self.blen[(j, i)] = km

        # Iowa Code §42.4(2): corner-only touches are not contiguous. Queen
        # mode overrides that for high-k maps where rook contiguity is too
        # restrictive, or for anyone who wants to explore.
        # The corner file lists county pairs by name, so it cannot be applied
        # to a precinct graph — every lookup would miss. Precinct maps do not
        # need it anyway: corner-only touches are a county-shape artefact, and
        # a precinct graph is dense enough that rook contiguity never binds.
        if queen and unit != "counties":
            print("note: --queen applies to county maps only; ignoring it for "
                  f"{unit}")
        elif queen:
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

    def subgraph(self, members):
        """A standalone Iowa over `members` only, re-indexed from zero.

        Bisection solves each sub-region with the same machinery as the whole
        state, so a region has to look like an Iowa. Edges leaving the subset
        are dropped: from inside the region those are outer boundary, exactly
        as the state border is for the full problem. `parent` maps local
        indices back so the caller can stitch the answer together.
        """
        members = sorted(members)
        remap = {c: i for i, c in enumerate(members)}
        sub = object.__new__(Iowa)
        sub.unit = self.unit
        sub.parent_index = members
        sub.names = [self.names[c] for c in members]
        sub.county = [self.county[c] for c in members]
        sub.city = [self.city[c] for c in members]
        sub.parent = None if self.parent is None else [self.parent[c] for c in members]
        sub.pop = [self.pop[c] for c in members]
        sub.x = [self.x[c] for c in members]
        sub.y = [self.y[c] for c in members]
        sub.area = [self.area[c] for c in members]
        sub.perim = [self.perim[c] for c in members]
        sub.n = len(members)
        sub.total = sum(sub.pop)
        sub.idx = {n: i for i, n in enumerate(sub.names)}
        sub.state_perim = sum(sub.perim)

        adj = [[] for _ in range(sub.n)]
        sub.blen = {}
        for c in members:
            i = remap[c]
            for v in self.adj[c]:
                j = remap.get(v)
                if j is not None:
                    adj[i].append(j)
                    sub.blen[(i, j)] = sub.blen[(j, i)] = self.blen[(c, v)]
        sub.adj = [tuple(a) for a in adj]
        return sub

    def components(self, nodes):
        """Connected components of `nodes` within this graph."""
        S, seen, out = set(nodes), set(), []
        for s in S:
            if s in seen:
                continue
            comp, stack = [], [s]
            seen.add(s)
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in self.adj[u]:
                    if v in S and v not in seen:
                        seen.add(v)
                        stack.append(v)
            out.append(comp)
        return out

    def contract(self, groups):
        """Merge each group into a single node; everything else stays itself.

        This is how a city is kept whole: not by asking the search to prefer
        it, but by removing the seam it would be cut along. A contracted graph
        has no representation of half a city, so no cut can produce one.

        Area adds and perimeter subtracts twice the borders that became
        internal, which reproduces the dissolved shape exactly — the same
        identity Plan uses to keep geometry without a geometry library.
        Centroids are population-weighted so the sweep sees a city where its
        people are.
        """
        gid = {}
        for i, g in enumerate(groups):
            for c in g:
                gid[c] = i
        nxt = len(groups)
        for c in range(self.n):
            if c not in gid:
                gid[c] = nxt
                nxt += 1
        mem = [[] for _ in range(nxt)]
        for c in range(self.n):
            mem[gid[c]].append(c)

        sub = object.__new__(Iowa)
        sub.unit, sub.n = self.unit, nxt
        sub.parent_index = mem
        sub.pop = [sum(self.pop[c] for c in m) for m in mem]
        sub.area = [sum(self.area[c] for c in m) for m in mem]
        sub.names = [self.names[m[0]] if len(m) == 1
                     else f"{self.city[m[0]] or self.county[m[0]]} +{len(m) - 1}"
                     for m in mem]
        sub.county = [self.county[m[0]] for m in mem]
        sub.city = [self.city[m[0]] for m in mem]
        sub.parent = None if self.parent is None else [self.parent[m[0]] for m in mem]

        def centre(i, axis):
            tot = sub.pop[i]
            if tot:
                return sum(axis[c] * self.pop[c] for c in mem[i]) / tot
            return sum(axis[c] for c in mem[i]) / len(mem[i])
        sub.x = [centre(i, self.x) for i in range(nxt)]
        sub.y = [centre(i, self.y) for i in range(nxt)]

        adj = [set() for _ in range(nxt)]
        blen, internal = {}, [0.0] * nxt
        for (u, v), km in self.blen.items():
            if u >= v:
                continue
            gu, gv = gid[u], gid[v]
            if gu == gv:
                internal[gu] += km
            else:
                adj[gu].add(gv)
                adj[gv].add(gu)
                blen[(gu, gv)] = blen.get((gu, gv), 0.0) + km
                blen[(gv, gu)] = blen[(gu, gv)]
        sub.perim = [sum(self.perim[c] for c in mem[i]) - 2 * internal[i]
                     for i in range(nxt)]
        sub.adj = [tuple(sorted(a)) for a in adj]
        sub.blen = blen
        sub.total = sum(sub.pop)
        sub.idx = {n: i for i, n in enumerate(sub.names)}
        sub.state_perim = sum(sub.perim)
        return sub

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
        # Area-weighted first and second moments, kept incrementally for the
        # same reason area and perimeter are: score() runs in the anneal inner
        # loop, and recomputing a centroid over every member each call is O(n)
        # per move -- survivable on 99 counties, fatal on 175,199 blocks.
        # Parallel-axis lets the second moment about the district's own centre
        # be recovered from these three sums in constant time.
        self.dax = [sum(ia.area[c] * ia.x[c] for c in m) for m in self.mem]
        self.day = [sum(ia.area[c] * ia.y[c] for c in m) for m in self.mem]
        self.dar = [sum(ia.area[c] * (ia.x[c] ** 2 + ia.y[c] ** 2) for c in m)
                    for m in self.mem]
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

    def moment(self, d):
        """Dispersion compactness: how tightly a district's people sit together.

        Polsby-Popper answers a different question than it looks like it does.
        It is a ratio of area to perimeter, so it punishes a ragged edge and
        is almost blind to a district that is smooth but long -- and a smooth
        200 km ribbon is exactly the shape a bisection likes to produce. Reock
        catches that, but it needs a minimum enclosing circle around real
        geometry, so it is unavailable at block precision where there are no
        outlines to enclose.

        This is the moment-of-inertia measure, which needs only what every
        unit table already carries: a centroid, a population and an area. It
        compares a district's population-weighted second moment about its own
        centre against the second moment of a disc of the same area holding
        the same people. A disc scores 1; anything drawn out scores lower,
        however tidy its edges.
        """
        total = self.darea[d]
        if total <= 0 or not self.mem[d]:
            return 0.0
        cx, cy = self.dax[d] / total, self.day[d] / total
        # Parallel axis: E[r^2] about the centroid, in km^2 -- the tables hold
        # metres, so scale once.
        second = (self.dar[d] / total - cx * cx - cy * cy) / 1e6
        if second <= 0:
            return 1.0
        # A disc of area A has mean squared radius A / (2*pi), and the disc
        # minimises it for a given area, so the ratio never exceeds 1 except
        # through centroid error on coarse units -- which the clamp absorbs
        # rather than conceals.
        ideal_second = self.darea[d] / (2 * math.pi)
        return min(1.0, ideal_second / second)

    def dispersion_cost(self, power=None):
        """Power mean of 1/moment, matching how shape_cost treats 1/PP."""
        p = self.shape if power is None else power
        if p is None:
            p = 1.0
        terms = []
        for d in range(self.k):
            m = self.moment(d)
            terms.append(1e6 if m <= 0 else 1.0 / m)
        return (sum(t ** p for t in terms) / self.k) ** (1.0 / p)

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
        # Dispersion applies on both branches. It used to sit only on the
        # shape branch, and self.shape is None on the ordinary path, so the
        # term was unreachable and an A/B against weight zero came back
        # byte-identical.
        disp = DISPERSION_WEIGHT * self.dispersion_cost()
        if self.shape is None:
            return s + self.perimeter_km + disp
        cost = self.shape_cost()
        if self.cap is not None:
            s += CAP_WEIGHT * max(0.0, cost - self.cap)
        return s + SHAPE_WEIGHT * cost + disp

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
        ax, ay = ia.area[c] * ia.x[c], ia.area[c] * ia.y[c]
        ar = ia.area[c] * (ia.x[c] ** 2 + ia.y[c] ** 2)
        self.dax[d_old] -= ax
        self.dax[d_new] += ax
        self.day[d_old] -= ay
        self.day[d_new] += ay
        self.dar[d_old] -= ar
        self.dar[d_new] += ar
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


def repair_county_splits(ia: Iowa, asg, k, target, mode, verbose=True):
    """Reduce small-county splits via absorb-and-shed.

    For each small county split between districts: move the minority
    fragment to the majority (absorb), then if the majority overflows, shed
    equal-population blocks to a neighbour through an already-split county
    (shed). The shed doesn't add new splits because it happens inside large
    counties that are split regardless.

    Iterates until no fragment is fixable. Each fix changes the population
    distribution, potentially making other fragments fixable.
    """
    ideal = ia.total / k
    if mode == "range":
        lo, hi = int(ideal - target / 2), int(ideal + target / 2)
    else:
        lo, hi = int(ideal - target), int(ideal + target)

    county_pop = {}
    for c in range(ia.n):
        county_pop.setdefault(ia.county[c], 0)
        county_pop[ia.county[c]] += ia.pop[c]
    must_split = {cy for cy, p in county_pop.items() if p > hi}

    def dp():
        d = [0] * k
        for c in range(ia.n):
            d[asg[c]] += ia.pop[c]
        return d

    def try_shed(d_over, amount):
        """Move ~amount people from d_over to neighbours, in split counties."""
        d = dp()
        candidates = []
        for c in range(ia.n):
            if asg[c] != d_over:
                continue
            for v in ia.adj[c]:
                d_t = asg[v]
                if d_t == d_over or d[d_t] + ia.pop[c] > hi:
                    continue
                in_split = ia.county[c] in must_split
                # Also OK if the target already has blocks in this county
                if not in_split:
                    has_county = any(ia.county[b] == ia.county[c]
                                     for b in range(ia.n)
                                     if asg[b] == d_t and b != c)
                    if not has_county:
                        continue
                candidates.append((0 if in_split else 1, -ia.pop[c], c, d_t))
                break
        candidates.sort()
        moved = 0
        for _, _, c, d_t in candidates:
            if moved >= amount:
                break
            d[d_over] -= ia.pop[c]
            d[d_t] += ia.pop[c]
            if d[d_over] < lo or d[d_t] > hi:
                d[d_over] += ia.pop[c]
                d[d_t] -= ia.pop[c]
                continue
            survivors = set(b for b in range(ia.n) if asg[b] == d_over) - {c}
            if not survivors or not ia.connected(survivors):
                d[d_over] += ia.pop[c]
                d[d_t] -= ia.pop[c]
                continue
            asg[c] = d_t
            moved += ia.pop[c]
        return moved

    fixed = 0
    deadline = time.time() + 120
    while time.time() < deadline:
        d = dp()
        cy_d = {}
        for c in range(ia.n):
            cy_d.setdefault(ia.county[c], {}).setdefault(asg[c], []).append(c)
        best_fix = None
        for cy, dists in cy_d.items():
            if cy in must_split or len(dists) <= 1:
                continue
            maj = max(dists, key=lambda dd: sum(ia.pop[c] for c in dists[dd]))
            for d_min in dists:
                if d_min == maj:
                    continue
                frag = dists[d_min]
                frag_pop = sum(ia.pop[c] for c in frag)
                slack = hi - d[maj]
                if frag_pop <= slack:
                    best_fix = (cy, d_min, maj, frag, 0)
                    break
                overflow = frag_pop - slack
                if overflow <= 5000:
                    best_fix = (cy, d_min, maj, frag, overflow)
                    break
            if best_fix:
                break
        if not best_fix:
            break
        cy, d_min, maj, frag, overflow = best_fix
        if overflow > 0:
            shed = try_shed(maj, overflow + 1)
            if shed < overflow:
                continue  # couldn't shed enough
        # Contiguity check for d_min
        survivors = set(c for c in range(ia.n) if asg[c] == d_min) - set(frag)
        if not survivors or not ia.connected(survivors):
            continue
        for c in frag:
            asg[c] = maj
        fixed += 1

    if verbose and fixed:
        d = sorted(dp())
        seen = {}
        for c in range(ia.n):
            seen.setdefault(ia.county[c], set()).add(asg[c])
        ns = sum(1 for s in seen.values() if len(s) > 1)
        print(f"  repair splits: {fixed} fragments consolidated, "
              f"range {d[-1]-d[0]:,}, {ns} counties split")
    return asg


def consolidate_counties(ia: Iowa, asg, k, target, mode, verbose=True):
    """Move entire county fragments to reduce splits.

    Single-block moves (refine_plan) cannot un-split a county because a block
    is ~18 people — far too small to matter when a county holds thousands in
    each of two districts. This pass moves ALL of a county's blocks in a
    minority district at once, which actually removes the split.

    The user's strategy: a district smaller than a county should sit entirely
    inside it, and a county that must be split should share that split with a
    district that doesn't split anything else. Moving minority fragments to
    the majority district achieves the first, and clearing a district out of
    a county it barely touches achieves the second.
    """
    ideal = ia.total / k
    if mode == "range":
        lo, hi = int(ideal - target / 2), int(ideal + target / 2)
    else:
        lo, hi = int(ideal - target), int(ideal + target)

    # county -> {district: [block indices]}
    cy_d = {}
    for c in range(ia.n):
        cy_d.setdefault(ia.county[c], {}).setdefault(asg[c], []).append(c)

    moved = 0
    for cy, dists in cy_d.items():
        if len(dists) <= 1:
            continue  # not split
        # Majority district has the most blocks (by population)
        maj = max(dists, key=lambda d: sum(ia.pop[c] for c in dists[d]))
        for d, blocks in list(dists.items()):
            if d == maj:
                continue
            frag_pop = sum(ia.pop[c] for c in blocks)
            # Would adding this fragment overflow the majority district?
            if sum(ia.pop[c] for c in (asg[i] == maj for i in range(ia.n))) + frag_pop > hi:
                continue
            # Would removing it empty the minority district?
            remaining = sum(1 for c in range(ia.n) if asg[c] == d) - len(blocks)
            if remaining < 1:
                continue
            # Would the minority district stay connected?
            survivors = set(c for c in range(ia.n) if asg[c] == d) - set(blocks)
            if not ia.connected(survivors):
                continue
            # Would the majority district stay connected with the new blocks?
            maj_members = set(c for c in range(ia.n) if asg[c] == maj) | set(blocks)
            if not ia.connected(maj_members):
                continue
            # Population check after move
            new_maj = sum(ia.pop[c] for c in maj_members)
            new_min = sum(ia.pop[c] for c in survivors)
            if new_maj > hi or new_min < lo:
                continue
            # Move
            for c in blocks:
                asg[c] = maj
            moved += len(blocks)
            del dists[d]

    # Also try the reverse: if the majority has only slightly more than the
    # minority, moving the majority's blocks to the minority might be better
    # (fewer blocks moved = less disruption). Already covered by the above
    # since we iterate all minority districts.

    if verbose and moved:
        ns = sum(1 for d in cy_d.values() if len(d) > 1)
        print(f"  consolidate: moved {moved:,} blocks, {ns} counties still split")

    # County swap pass: if two districts each have fragments in the other's
    # majority county, swapping those fragments can un-split both counties
    # with a net population change of only the difference — small enough to
    # stay in the window where absorption was not.
    improved = True
    while improved:
        improved = False
        cy_d2 = {}
        for c in range(ia.n):
            cy_d2.setdefault(ia.county[c], {}).setdefault(asg[c], []).append(c)
        for cy_a, dists_a in cy_d2.items():
            if len(dists_a) <= 1:
                continue
            maj_a = max(dists_a, key=lambda d: sum(ia.pop[c] for c in dists_a[d]))
            for d_min, frag_a in dists_a.items():
                if d_min == maj_a:
                    continue
                # d_min holds frag_a blocks of cy_a. Does d_min have a
                # majority county that maj_a also has a fragment of?
                cy_d3 = {}
                for c in range(ia.n):
                    if asg[c] == d_min:
                        cy_d3.setdefault(ia.county[c], []).append(c)
                for cy_b, frag_b_all in cy_d3.items():
                    if cy_b == cy_a:
                        continue
                    # Does maj_a have blocks in cy_b?
                    maj_in_b = [c for c in range(ia.n)
                                if asg[c] == maj_a and ia.county[c] == cy_b]
                    if not maj_in_b:
                        continue
                    # Would swapping frag_a (in d_min) with maj_in_b (in maj_a)
                    # un-split either county?
                    pop_a = sum(ia.pop[c] for c in frag_a)   # d_min -> maj_a
                    pop_b = sum(ia.pop[c] for c in maj_in_b)  # maj_a -> d_min
                    new_dmin = sum(ia.pop[c] for c in range(ia.n)
                                   if asg[c] == d_min) - pop_a + pop_b
                    new_maj = sum(ia.pop[c] for c in range(ia.n)
                                  if asg[c] == maj_a) - pop_b + pop_a
                    if new_dmin > hi or new_dmin < lo:
                        continue
                    if new_maj > hi or new_maj < lo:
                        continue
                    # Contiguity check
                    dmin_survive = (set(c for c in range(ia.n) if asg[c] == d_min)
                                    - set(frag_a)) | set(maj_in_b)
                    maj_survive = (set(c for c in range(ia.n) if asg[c] == maj_a)
                                   - set(maj_in_b)) | set(frag_a)
                    if not ia.connected(dmin_survive) or not ia.connected(maj_survive):
                        continue
                    # Do the swap
                    for c in frag_a:
                        asg[c] = maj_a
                    for c in maj_in_b:
                        asg[c] = d_min
                    moved += len(frag_a) + len(maj_in_b)
                    improved = True
                    break
                if improved:
                    break
            if improved:
                break

    if verbose and moved:
        ns = sum(1 for c in range(ia.n)
                 if len({asg[i] for i in range(ia.n) if ia.county[i] == ia.county[c]}) > 1)
        # recount properly
        seen = {}
        for c in range(ia.n):
            seen.setdefault(ia.county[c], set()).add(asg[c])
        ns = sum(1 for s in seen.values() if len(s) > 1)
        print(f"  consolidate+swap: moved {moved:,} blocks, "
              f"{ns} counties still split")
    return asg


def improve_shape(ia: Iowa, plan: Plan, seconds=60.0, ceiling=None,
                  verbose=True, rounds=40):
    """Spend leftover time shortening the boundary, holding population still.

    A legislative map is finished the moment bisection produces something
    legal, which at k=100 takes about 100 seconds of a 400-second budget. The
    other three quarters were spent on nothing. There is also no shape phase
    at legislative scale: the ratchet only runs on the whole-county path, so
    whatever shape the bisection happened to produce was the shape you got.

    So this takes any boundary unit whose move shortens the map and is legal.
    `ceiling` defaults to the spread the plan already has, which makes every
    move free -- and measured, free is where the value is: holding the spread
    at 81 saves 945 km and lifts the worst district from 0.086 to 0.111, while
    spending the whole statutory allowance of 319 saves 1,071 km and leaves
    the worst district slightly worse at 0.110. The population slack is not
    worth taking.

    Supersedes an earlier pass that only moved units off the wrong side of a
    boundary. That was the same idea with a weaker test and about a third of
    the benefit.
    """
    if ceiling is None:
        ceiling = max(plan.dp) - min(plan.dp)
    deadline = time.time() + seconds
    start_perim = plan.perimeter_km
    moved = 0

    # Cities the search was told to keep whole. A shorter boundary is not
    # worth dividing one for: without this the pass traded 10 county splits
    # for 23 city splits, and §42.4(3) counts both the same way.
    city_mix = {}
    if any(ia.city):
        for c in range(ia.n):
            if ia.city[c]:
                key = (ia.city[c], ia.county[c])
                city_mix.setdefault(key, {})
                m = city_mix[key]
                m[plan.asg[c]] = m.get(plan.asg[c], 0) + 1

    def divides_a_city(c, d_old, d_new):
        if not city_mix or not ia.city[c]:
            return False
        m = city_mix[(ia.city[c], ia.county[c])]
        was = len(m) > 1
        now = len(m) + (0 if d_new in m else 1) - (1 if m.get(d_old) == 1 else 0)
        return now > 1 and not was

    def apply_city(c, d_old, d_new):
        if not city_mix or not ia.city[c]:
            return
        m = city_mix[(ia.city[c], ia.county[c])]
        m[d_old] -= 1
        if m[d_old] == 0:
            del m[d_old]
        m[d_new] = m.get(d_new, 0) + 1
    for _ in range(rounds):
        improved = 0
        for c in range(ia.n):
            here = plan.asg[c]
            best, gain = None, 1e-9
            for d in {plan.asg[v] for v in ia.adj[c]}:
                if d == here:
                    continue
                delta = 0.0
                for v in ia.adj[c]:
                    km = ia.blen[(c, v)]
                    if plan.asg[v] != d:
                        delta += km
                    if plan.asg[v] != here:
                        delta -= km
                if delta < -gain:
                    if ia.pop[c]:
                        dp = list(plan.dp)
                        dp[here] -= ia.pop[c]
                        dp[d] += ia.pop[c]
                        if max(dp) - min(dp) > ceiling:
                            continue
                    if divides_a_city(c, here, d):
                        continue
                    best, gain = d, -delta
            if best is None:
                continue
            plan._shift(c, best)
            plan.asg[c] = best
            if plan.districts_ok((here, best)):
                apply_city(c, here, best)
                improved += 1
                moved += 1
            else:
                plan._shift(c, here)
                plan.asg[c] = here
            if time.time() > deadline:
                break
        if not improved or time.time() > deadline:
            break
    if verbose and moved:
        print(f"  shape pass: {moved:,} {ia.unit} moved, perimeter "
              f"{start_perim:,.0f} -> {plan.perimeter_km:,.0f} km "
              f"(spread held at {ceiling:,})")
    return moved


def refine_plan(ia: Iowa, asg, k, target, mode, seconds, verbose=True):
    """Single-block polish: reduce city splits at the margins.

    After consolidate_counties handles the large county fragments, this pass
    cleans up city boundaries where a single block or two sits on the wrong
    side. Only accepts moves that reduce city splits without worsening
    perimeter.
    """
    ideal = ia.total / k
    deadline = time.time() + seconds
    plan = Plan(ia, asg, k)

    # label -> {district: count} for both counties and cities
    def make_map(key_fn):
        m = {}
        for c in range(ia.n):
            key = key_fn(c)
            if key:
                m.setdefault(key, {})
                m[key][plan.asg[c]] = m[key].get(plan.asg[c], 0) + 1
        return m

    cy_d = make_map(lambda c: ia.county[c])
    ci_d = make_map(lambda c: ia.city[c])

    def split_delta(label_map, key, d_old, d_new):
        if not key:
            return 0
        d = label_map.get(key, {})
        before = len(d) > 1
        d2 = dict(d)
        d2[d_old] = d2.get(d_old, 0) - 1
        if d2[d_old] <= 0:
            del d2[d_old]
        d2[d_new] = d2.get(d_new, 0) + 1
        return int(len(d2) > 1) - int(before)  # -1 if un-splits

    rounds = 0
    while time.time() < deadline:
        improved = False
        for d_old in range(k):
            if time.time() > deadline:
                break
            if len(plan.mem[d_old]) <= 1:
                continue
            for c in list(plan.boundary(d_old)):
                cy, ci = ia.county[c], ia.city[c]
                # Is either subdivision split?
                cy_split = len(cy_d.get(cy, {})) > 1
                ci_split = ci and len(ci_d.get(ci, {})) > 1
                if not cy_split and not ci_split:
                    continue  # block's county and city are both whole
                best_d, best_perim = None, plan.perimeter_km
                for d_new in sorted({plan.asg[v] for v in ia.adj[c]} - {d_old}):
                    # Population window
                    if mode == "range":
                        lo_d, hi_d = ideal - target/2, ideal + target/2
                    else:
                        lo_d, hi_d = ideal - target, ideal + target
                    if plan.dp[d_new] + ia.pop[c] > hi_d:
                        continue
                    if plan.dp[d_old] - ia.pop[c] < lo_d:
                        continue
                    # Must reduce at least one split
                    dcy = split_delta(cy_d, cy, d_old, d_new)
                    dci = split_delta(ci_d, ci, d_old, d_new)
                    if dcy >= 0 and dci >= 0:
                        continue
                    # Must not worsen perimeter
                    undo = plan.apply([(c, d_new)])
                    ok = plan.districts_ok((d_old,))
                    new_perim = plan.perimeter_km
                    if not ok or new_perim > best_perim + 0.5:
                        plan.revert(undo)
                        continue
                    best_perim, best_d = new_perim, d_new
                    plan.revert(undo)
                if best_d is not None:
                    plan.apply([(c, best_d)])
                    for lm, key in ((cy_d, cy), (ci_d, ci)):
                        if key:
                            lm[key][d_old] -= 1
                            if lm[key][d_old] <= 0:
                                del lm[key][d_old]
                            lm[key][best_d] = lm[key].get(best_d, 0) + 1
                    improved = True
        rounds += 1
        if not improved:
            break

    if verbose:
        ns = sum(1 for d in cy_d.values() if len(d) > 1)
        cs = sum(1 for d in ci_d.values() if len(d) > 1)
        pps = sorted(plan.pp(d) for d in range(k))
        print(f"  refine: {rounds} round(s) -> {ns} county splits, "
              f"{cs} city splits, worst PP {pps[0]:.3f} (mean {sum(pps)/k:.3f})")
    return plan.asg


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
        if not plan.mem[d]:
            lw.append(0.0)
            continue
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

    # Contiguity has to travel with the metrics. The CLI checked it and the
    # web UI did not — it drew a green "Rook contiguity" chip unconditionally,
    # so a map the CLI called FAIL showed as passing in the browser.
    st["contiguous"] = plan.all_ok()

    # How many counties this plan cuts. Zero by construction when counties are
    # the unit; a real and legally interesting count when precincts are, since
    # §42.4(3) asks legislative maps to keep counties whole as far as equal
    # population allows. Reporting it as zero for a precinct map, as the
    # county-only assumption did, states the opposite of what happened.
    st["unit"] = ia.unit
    st["units"] = st["counties"]
    if ia.unit == "counties":
        st["county_splits"] = 0
    else:
        seen = {}
        for c in range(ia.n):
            seen.setdefault(ia.county[c], set()).add(plan.asg[c])
        st["county_splits"] = sum(1 for ds in seen.values() if len(ds) > 1)
        st["counties_total"] = len(seen)

        # §42.4(3) counts divided cities on the same footing as counties. The
        # pieces a city is actually cut into are worth reporting next to the
        # fewest it could possibly be cut into, because for a city bigger than
        # a district the second number is not zero and the difference is the
        # only part the search is answerable for.
        if any(ia.city):
            # Counted the same way protection defines a city, or the two
            # disagree and the report blames the map for divisions no map
            # made. A city's unit of account is its largest connected run
            # inside one county: a piece across a county line is divided by a
            # boundary nobody chose, and a detached exclave cannot be joined
            # to the main body without breaking contiguity. city_groups
            # excludes both from what it protects, so both are excluded here
            # from what it is judged on. Every remaining division is one the
            # search actually chose to make.
            cores, strays = {}, {}
            by_city = {}
            for c in range(ia.n):
                if ia.city[c]:
                    by_city.setdefault((ia.city[c], ia.county[c]), []).append(c)
            for (name, _county), nodes in by_city.items():
                comps = sorted(ia.components(nodes),
                               key=lambda g: -sum(ia.pop[c] for c in g))
                cores.setdefault(name, []).append(comps[0])
                for exclave in comps[1:]:
                    strays.setdefault(name, []).extend(exclave)

            cities = {}
            for name, core_list in cores.items():
                # One entry per county core, so a city spanning a county line
                # is two things to keep whole rather than one thing to blame.
                for i, core in enumerate(core_list):
                    key = name if len(core_list) == 1 else f"{name} #{i + 1}"
                    cities[key] = {plan.asg[c] for c in core}

            floor = minimum_city_pieces(ia, max(plan.dp))
            st["city_splits"] = sum(1 for ds in cities.values() if len(ds) > 1)
            st["cities_total"] = len(cities)
            st["city_pieces"] = sum(len(ds) - 1 for ds in cities.values())
            st["city_pieces_floor"] = sum(v - 1 for v in floor.values())
            st["city_exclave_units"] = sum(len(v) for v in strays.values())
            # The core count above is what protection promises and so what it
            # is fairly judged on. But a reader thinks of West Des Moines as
            # one city, not as a Polk core and a Dallas core, so the plain
            # statewide count rides along -- otherwise "0 divided" would be
            # true of the thing measured and misleading about the map.
            whole_city = {}
            for c in range(ia.n):
                if ia.city[c]:
                    whole_city.setdefault(ia.city[c], set()).add(plan.asg[c])
            st["city_splits_statewide"] = sum(
                1 for ds in whole_city.values() if len(ds) > 1)
            st["cities_over_floor"] = sorted(
                name for name, ds in cities.items()
                if len(ds) > floor.get(name.split(" #")[0], 1))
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
    """Outlines for Reock and the optional PNG, read from plain JSON.

    For counties: iowa_counties.geojson
    For precincts: iowa_precincts.geojson
    """

    def __init__(self, ia: Iowa, datadir):
        if ia.unit == "precincts":
            gj_path = os.path.join(datadir, "iowa_precincts.geojson")
            key = "precincts"
        else:
            gj_path = os.path.join(datadir, "iowa_counties.geojson")
            key = "counties"
        with open(gj_path) as fh:
            blob = json.load(fh)
        by_name = {c["name"]: c["rings"] for c in blob[key]}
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
            # Inconclusive is not a verdict, and it used to be treated as one:
            # the probe returned its best illegal map and stopped, ending a
            # 300-second run at 135 seconds with 165 unused. Nothing had been
            # ruled out -- other seeds of the same run found legal maps on
            # their first or second anneal -- so the honest thing is to go on
            # trying with the time that is left. The exact search stays in the
            # record because a later INFEASIBLE is still worth knowing.
            left = deadline - time.time()
            if left > 5:
                if verbose:
                    print(f"  inconclusive, not impossible — back to the "
                          f"heuristic with {left:.0f}s left")
                plan2, _ = generate(ia, k, target, mode, left * 0.75, seed + 1000,
                                    radius, verbose=verbose, workers=workers,
                                    patience=max(patience, 12),
                                    diminishing=diminishing,
                                    hint_asg=plan.asg if plan else hint_asg,
                                    blocks=blocks)
                if plan2 is not None and plan2.violation(mode, ideal) <= target:
                    plan = plan2
                    info["feasibility"] = {
                        "verdict": "feasible", "proved": False,
                        "message": f"found after an inconclusive exact search, "
                                   f"{time.time() - t0:.1f}s"}
                else:
                    return plan2 or plan, info
            else:
                return plan, info
        else:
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


# --------------------------------------------------------------------------- #
# Recursive bisection: state-legislative maps.
#
# At k >= 7 no whole-county map exists — Polk alone outgrows a district — so
# legislative maps must cut counties and the atomic unit becomes the precinct.
# Searching 2,536 precincts flat does not work. seed_plan merges 2,536
# singletons into k groups the anneal cannot rebalance, and the resulting
# repair band runs to ~650 precincts, far past what CP-SAT will close: a k=50
# run leaves districts ranging from about 1,400 to 87,000 people.
#
# Bisection sidesteps that. Splitting a region holding kk districts into parts
# holding kk//2 and the rest is a two-way cut, the easiest partition problem
# there is, and it bottoms out at single districts in about log2(k) levels.
# Contiguity holds by construction rather than by constraint: each part is
# grown outward from one seed, so it is connected before anything checks it.
#
# It also gives nesting for free. Iowa's House districts sit two to a Senate
# district, so a 100-district map is the 50-district map with one more level
# of recursion — which is how the state itself draws them.
COUNTY_SPLIT_PENALTY = 6.0   # how much dearer an intra-county cut is
CITY_SPLIT_PENALTY = 4.0     # and again inside a city, on top of that
CITY_AWARE_SWEEP = True      # sweep whole cities; off only to measure its worth
# The largest city worth locking, as a share of a district, where the lock is
# taken once and cannot be undone.
#
# Where a release ladder exists the ceiling can be a whole district: locking
# too much is recoverable, because the ladder frees cities largest-first until
# the map solves, and starting greedy is how k=7 came to hold all 1,050 city
# cores whole including Des Moines.
#
# The senate pass has no ladder. It locks once, and if that fails the whole
# nested solve fails. There the measured ceiling stands: a locked city is one
# indivisible node, and at k=100 a district is 31,904 people while dozens of
# cities are most of that, so locking them leaves a packing problem with
# nothing fine enough to trade back. Raising this to a full district there
# turned 22 free cities into locked ones and the senate pass went from solving
# to "violation 18,864".
CITY_LOCK_SHARE = 0.35
# What one divided county or city costs the exact splitters, against a
# tie-break of one unit moved. Large enough that the count dominates, since
# §42.4(3) counts subdivisions divided and is indifferent to how far in.
COUNTY_SPLIT_COST = 400
CITY_SPLIT_COST = 250
NEST_SENATE_TRIES = 6        # redraws of the senate map when one will not halve


def county_clusters(ia: Iowa, ideal, verbose=True):
    """Pre-split large counties into chunks, keep small counties whole.

    Returns a list of block-index groups for contraction. Each small county
    is one group (unsplittable). Each large county is split into contiguous
    chunks near `ideal` population via block-level bisection within the
    county.

    The resulting hybrid graph — small counties as atomic nodes, large-county
    chunks as roughly equal nodes — can then be solved at senate level.
    Because small counties are atomic, the senate cut can only split large
    counties, which must be split anyway.
    """
    county_blocks = {}
    county_pop = {}
    for c in range(ia.n):
        county_blocks.setdefault(ia.county[c], []).append(c)
        county_pop.setdefault(ia.county[c], 0)
        county_pop[ia.county[c]] += ia.pop[c]

    hi = ideal * 1.01
    groups = []
    n_large = 0
    for cy, blocks in county_blocks.items():
        total = county_pop[cy]
        if total <= hi:
            groups.append(blocks)
        else:
            n_large += 1
            n_chunks = max(2, round(total / ideal))
            sub = ia.subgraph(blocks)
            rng = random.Random(hash(cy) % (2**31))
            chunk_target = int(total * 0.02 / n_chunks)
            asg, _ = solve_by_bisection(
                sub, n_chunks, max(chunk_target, int(ideal * 0.05)),
                "range", rng.randrange(2**31), 60, 1,
                verbose=False, _refine=False)
            if asg is not None:
                for d in range(n_chunks):
                    chunk = [sub.parent_index[c] for c in range(sub.n)
                             if asg[c] == d]
                    if chunk:
                        groups.append(chunk)
            else:
                groups.append(blocks)

    if verbose:
        print(f"  county clusters: {len(groups)} groups "
              f"({n_large} large counties pre-split)")
    return groups
VISIBLE_BORDER_KM = 0.05     # shortest join that still reads as one shape
BISECT_DRIFT = 0.5           # share of its band an interior region may use


def city_groups(ia: Iowa, hi, cap=None, verbose=True):
    """Sets of units that must not be separated, one per protected city.

    §42.4(3): "The number of counties and cities divided among more than one
    district shall be as small as possible." A city small enough to sit inside
    one district has no excuse for being divided, so it becomes one node and
    the search loses the ability to divide it.

    A city's protected core is its largest connected run of units inside a
    single county. That is the two exclusions: a city reaching across a county
    line is already divided by a boundary nobody chose, and a detached exclave
    cannot be held to the main body without breaking contiguity. Neither is a
    split anyone did.

    Enclaves go the other way. A pocket of unincorporated land ringed entirely
    by one city is reachable only through that city, so contracting the city
    without it would strand it — it could only ever join the surrounding
    district, and if it did not, that district would be disconnected. Such
    pockets are absorbed, which is why they are also counted in the city's
    population when deciding whether it still fits inside a district.

    Cities too big for one district are left free here; nothing can keep them
    whole, and minimum_city_pieces reports what they cost.
    """
    if cap is None:
        cap = hi
    by_city = {}
    for c in range(ia.n):
        if ia.city[c]:
            by_city.setdefault((ia.city[c], ia.county[c]), []).append(c)

    groups, oversized, too_rigid = [], [], []
    for (name, _county), nodes in by_city.items():
        comps = sorted(ia.components(nodes),
                       key=lambda g: -sum(ia.pop[c] for c in g))
        core = comps[0]
        pop = sum(ia.pop[c] for c in core)
        if pop > hi:
            oversized.append(name)
        elif pop > cap:
            # Lockable in principle, ruinous in practice. A locked city is one
            # indivisible node, so the sweep can only stop on a multiple of
            # it: overshoot by a city worth most of a district and the miss is
            # tens of thousands against a window of a few hundred, with
            # nothing left nearby fine enough to trade back. Locking every
            # city, measured, finds no legal map at all. These stay free and
            # are held together by the sweep order and the cut price instead.
            too_rigid.append(name)
        else:
            groups.append(list(core))

    in_group = {}
    for i, g in enumerate(groups):
        for c in g:
            in_group[c] = i
    free = [c for c in range(ia.n) if c not in in_group]
    absorbed = 0
    # Enclave detection is O(free_nodes × degree) and took 320 seconds on
    # 175k blocks — five minutes to find 63 blocks (0.04%). The cost is in
    # walking the giant rural component's neighbours. Only small pockets
    # surrounded by a single city can be enclaves, so skip any component
    # larger than a threshold: it always has edges to the outside.
    for comp in ia.components(free):
        if len(comp) > 200:
            continue
        touching, escapes = set(), False
        for c in comp:
            for v in ia.adj[c]:
                if v in in_group:
                    touching.add(in_group[v])
                elif v not in comp:
                    escapes = True
        if len(touching) == 1 and not escapes:
            groups[touching.pop()].extend(comp)
            absorbed += len(comp)

    if verbose:
        print(f"cities: {len(groups):,} locked whole, {len(too_rigid)} left free "
              f"(too large to lock without stranding the population window), "
              f"{len(oversized)} bigger than a district, "
              f"{absorbed} enclave units absorbed")
    return groups, sorted(set(oversized))


def rollup_to_precincts(pia: Iowa, tally):
    """Precinct-resolution picture of a block plan, kept contiguous.

    A block plan cannot be drawn — 175,199 outlines — so the map shows each
    precinct in the district holding most of its people. Taken literally that
    picture is not contiguous: a precinct split three ways collapses to one
    colour, and doing that along a seam strands pieces. Measured on a k=100
    plan whose blocks are perfectly contiguous, the majority picture had 17
    districts in more than one piece. The plan was legal and the map said
    otherwise, which is the worse of the two failures.

    So strays are folded into a neighbour: each district keeps its largest
    piece, and every other piece joins whichever adjacent district holds the
    most people inside it — a district that is genuinely there, not an
    arbitrary one. This shifts the drawn boundary within precincts that are
    split anyway, and never inside a precinct that is not. The block CSV
    remains the plan of record; only the picture is adjusted.
    """
    idx = {n: i for i, n in enumerate(pia.names)}

    # A district can be a minority everywhere it appears. At k=100 a district
    # holds about twenty precincts' worth of people but may be spread as
    # slivers across forty, never the largest share of any one of them — so
    # majority-rule erases it and the map draws 98 districts for a 100-district
    # plan. Give each such district the precinct where it holds the most people
    # before anything else is decided, so every district survives the roll-up.
    best_home = {}
    for name, v in tally.items():
        if name not in idx:
            continue
        for d, pop in v.items():
            if d not in best_home or pop > best_home[d][1]:
                best_home[d] = (name, pop)
    claimed = {}
    for d, (name, _pop) in best_home.items():
        majority = max(tally[name], key=tally[name].get)
        if majority != d and name not in claimed:
            claimed[name] = d

    asg = [0] * pia.n
    for name, v in tally.items():
        i = idx.get(name)
        if i is not None and v:
            asg[i] = claimed.get(name, max(v, key=v.get))

    # Contiguity for the picture is stricter than contiguity for the law. Two
    # precincts joined by a border a few metres long are legally connected and
    # the solver is right to treat them so, but at any useful zoom that join is
    # invisible and the district reads as two pieces with an island floating in
    # a neighbour. Connectivity here therefore ignores borders shorter than
    # VISIBLE_BORDER_KM, so such a piece gets folded into the district around
    # it. This only moves colour inside precincts that are already split; the
    # block plan and every legal test are untouched.
    def visible_components(members):
        S, seen, out = set(members), set(), []
        for s in S:
            if s in seen:
                continue
            comp, stack = [], [s]
            seen.add(s)
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in pia.adj[u]:
                    if (v in S and v not in seen
                            and pia.blen.get((u, v), 0.0) >= VISIBLE_BORDER_KM):
                        seen.add(v)
                        stack.append(v)
            out.append(comp)
        return out

    for _ in range(8):
        mem = {}
        for i, d in enumerate(asg):
            mem.setdefault(d, set()).add(i)
        changed = False
        for d, members in mem.items():
            comps = visible_components(members)
            if len(comps) <= 1:
                continue
            comps.sort(key=lambda comp: -sum(pia.pop[c] for c in comp))
            # A district that only exists because a precinct was reserved for
            # it has one piece and no larger one to fall back to; folding that
            # piece away would erase the district the reservation just saved.
            if len(members) == 1 and pia.names[next(iter(members))] in claimed:
                continue
            for stray in comps[1:]:
                if any(pia.names[c] in claimed for c in stray):
                    continue
                stray_set = set(stray)
                score = {}
                for c in stray:
                    for v in pia.adj[c]:
                        if v in stray_set:
                            continue
                        # Prefer a district that actually holds people inside
                        # this stray; fall back to sheer contact length.
                        held = sum(tally.get(pia.names[u], {}).get(asg[v], 0)
                                   for u in stray)
                        score[asg[v]] = max(score.get(asg[v], 0), held or 1)
                if not score:
                    continue
                best = max(score, key=score.get)
                for c in stray:
                    asg[c] = best
                changed = True
        if not changed:
            break
    return asg


def minimum_city_pieces(ia: Iowa, hi):
    """The fewest pieces each oversized city can possibly be cut into.

    A district holds at most `hi` people, so it can take at most `hi` of any
    one city: a city of P people touches no fewer than ceil(P / hi) districts,
    whatever the map. This is a property of arithmetic, not of the search, so
    it is the floor to report an achieved count against.
    """
    pops = {}
    for c in range(ia.n):
        if ia.city[c]:
            pops[ia.city[c]] = pops.get(ia.city[c], 0) + ia.pop[c]
    return {name: math.ceil(p / hi) for name, p in pops.items() if p > hi}


# --------------------------------------------------------------------------- #
def _grow_part(sub: Iowa, aim, rng, tries=32, want=4, deadline=None):
    """Grow one connected part of `sub` to about `aim` people.

    Growth is Prim-like along a swept direction: start at the far end of an
    axis, then repeatedly absorb whichever untaken neighbour sits nearest
    along it. The part is connected at every step. Its complement is not
    guaranteed connected, so that is checked and the direction retried.

    Returns up to `want` distinct candidates as (part, pop), closest to `aim`
    first. More than one matters because a cut that is legal here can still
    leave a child that cannot be cut at all, and the only way back out is to
    have another direction to try.
    """
    # 32 sweeps was set for 99 counties. Over 175k blocks each sweep is a
    # full Prim growth, and 32 of them is most of the solve time. The graph
    # is dense enough at that scale that 8 directions find good cuts.
    tries = min(tries, max(8, 2000 // max(1, sub.n // 1000)))
    """Grow one connected part of `sub` to about `aim` people.

    Growth is Prim-like along a swept direction: start at the far end of an
    axis, then repeatedly absorb whichever untaken neighbour sits nearest
    along it. The part is connected at every step. Its complement is not
    guaranteed connected, so that is checked and the direction retried.

    Returns up to `want` distinct candidates as (part, pop), closest to `aim`
    first. More than one matters because a cut that is legal here can still
    leave a child that cannot be cut at all, and the only way back out is to
    have another direction to try.
    """
    import heapq
    everything = set(range(sub.n))
    found = {}
    for t in range(tries):
        if deadline and time.time() > deadline:
            break
        # Sweep evenly over half the compass, then jitter the rest, so a
        # region whose natural cut runs diagonally is not forced N-S or E-W.
        theta = math.pi * t / tries
        if t >= tries // 2:
            theta += rng.random() * math.pi / tries
        ux, uy = math.cos(theta), math.sin(theta)
        # Sort by the county's position first and the precinct's own position
        # only to break ties inside a county. The sweep then takes counties
        # whole and reaches for precincts only where the population target
        # happens to land mid-county. §42.4(3) asks for whole counties as far
        # as equal population allows, and cutting purely on precinct geometry
        # splits far more of them than it needs to.
        def group_projection(keys):
            acc = {}
            for c in range(sub.n):
                if keys[c] is None:
                    continue
                a = acc.setdefault(keys[c], [0.0, 0.0, 0])
                a[0] += sub.x[c]
                a[1] += sub.y[c]
                a[2] += 1
            return {k: (a[0] / a[2]) * ux + (a[1] / a[2]) * uy
                    for k, a in acc.items()}

        counties = [sub.county[c] for c in range(sub.n)]
        cproj = group_projection(counties)
        # The city projection iterates over every node and builds a string per
        # city node. On 175k blocks that is the single most expensive line in
        # the solver — 316 extra seconds across the full recursion. It only
        # helps where a cut spans multiple cities, which is near the top of
        # the tree. Below ~5000 nodes a city is either all-in or all-out, so
        # skip it there.
        if CITY_AWARE_SWEEP and sub.n > 5000 and any(sub.city):
            cities = [f"{sub.county[c]}|{sub.city[c]}" if sub.city[c] else None
                    for c in range(sub.n)]
            yproj = group_projection(cities)
        else:
            cities = [None] * sub.n
            yproj = {}
        # Sort by county, then by city, then by the unit's own position. The
        # sweep then takes whole counties, and whole cities inside them,
        # reaching for individual units only where the population target lands
        # mid-city. Units outside any city sort on their own position so
        # unincorporated land stays where it is instead of being herded into
        # one artificial block.
        proj = [(cproj[counties[c]],
                 yproj[cities[c]] if cities[c] else sub.x[c] * ux + sub.y[c] * uy,
                 sub.x[c] * ux + sub.y[c] * uy)
                for c in range(sub.n)]

        start = min(range(sub.n), key=lambda c: proj[c])
        order, pop = [], 0
        heap, seen = [(proj[start], start)], {start}
        cut = 0.0
        cut_at = []
        # Track how many counties are split at each prefix. A county is split
        # when some of its blocks are in the part and some are out. This is
        # the most direct way to reduce splits: rank candidates by how many
        # counties they divide, and prefer the ones that divide fewer.
        cy_in = {}
        cy_tot = {}
        for cc in range(sub.n):
            cy_tot.setdefault(sub.county[cc], 0)
            cy_tot[sub.county[cc]] += 1
        split_at = []
        n_partial = 0  # counties with 0 < in_count < total
        while heap:
            _, c = heapq.heappop(heap)
            order.append(c)
            pop += sub.pop[c]
            cy = sub.county[c]
            was = cy_in.get(cy, 0)
            cy_in[cy] = was + 1
            if was == 0 and cy_tot[cy] > 1:
                n_partial += 1
            elif was + 1 == cy_tot[cy] and was > 0:
                n_partial -= 1
            for v in sub.adj[c]:
                if v in seen:
                    cut -= sub.blen.get((c, v), 0.0)
                else:
                    cut += sub.blen.get((c, v), 0.0)
                    seen.add(v)
                    heapq.heappush(heap, (proj[v], v))
            cut_at.append(cut)
            split_at.append(n_partial)

        # Collect candidates: the raw prefix near the target, plus every
        # county-line endpoint near it. County-line endpoints are preferred
        # because a cut that stops where a county stops divides no county.
        running, cuts = 0, []
        for i, c in enumerate(order):
            running += sub.pop[c]
            nxt = order[i + 1] if i + 1 < len(order) else None
            on_line = nxt is None or sub.county[nxt] != sub.county[c]
            if running >= aim * 0.3:
                cuts.append((i + 1, running, cut_at[i], on_line, split_at[i]))
            if running > aim * 1.7:
                break

        # Rank by population closeness, then fewer splits, then cut length.
        for take, ppop, clen, on_line, nsplits in sorted(
                cuts, key=lambda t: (abs(t[1] - aim), t[4], t[2]))[:16]:
            part = set(order[:take])
            rest = everything - part
            if not part or not rest or not sub.connected(rest):
                continue
            found.setdefault(frozenset(part), (ppop, clen))
            if len(found) >= want:
                break
    ranked = sorted(found.items(), key=lambda kv: (abs(kv[1][0] - aim), kv[1][1]))
    return [(set(p), vals) for p, vals in ranked[:want]]


def _subdivision_splits(m, x, free, band, labelled, frozen_side=None):
    """Weighted indicators for each county or city the cut divides.

    A subdivision is divided when it has a unit on each side. Rather than one
    variable per pair of units, each side gets a "present" flag over the
    subdivision's members and the split follows from both being set. Members
    outside the band are already committed, so their side is a constant and
    a subdivision frozen on both sides is skipped: it is split however the
    band is decided, and pricing it again would only distort the objective.

    `labelled` is (label list, cost) pairs; blank labels are ignored, which is
    what keeps unincorporated land from being treated as one giant city.
    """
    terms = []
    for labels, cost in labelled:
        groups = {}
        for c in free:
            if labels[c]:
                groups.setdefault(labels[c], []).append(c)
        for name, members in groups.items():
            frozen = set()
            if frozen_side is not None:
                frozen = {frozen_side(c) for c in range(len(labels))
                          if labels[c] == name and c not in band}
            if len(frozen) == 2:
                continue                      # already divided, nothing to save
            present = []
            for s in (0, 1):
                if s in frozen:
                    present.append(None)      # committed on this side already
                else:
                    p = m.NewBoolVar("")
                    m.AddMaxEquality(p, [x[c, s] for c in members])
                    present.append(p)
            split = m.NewBoolVar("")
            if present[0] is None:
                m.Add(split >= present[1])
            elif present[1] is None:
                m.Add(split >= present[0])
            else:
                m.Add(split >= present[0] + present[1] - 1)
            terms.append(cost * split)
    return terms


def _refine_two_way(sub: Iowa, part, win, radius, seconds, workers):
    """Shift precincts across the seam until both sides land inside `win`.

    The frozen-core idea from repair(), narrowed to two sides: everything more
    than `radius` steps from the seam keeps its side, and CP-SAT re-decides
    only the band. Contiguity uses the same level/parent rule — a reassigned
    precinct needs a same-side neighbour that is either frozen or strictly
    closer to that side's core.

    `win` is ((lo, hi) for side A, (lo, hi) for side B). Returns the new part
    or None.
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return None

    side = [0 if c in part else 1 for c in range(sub.n)]
    mem = [set(part), set(range(sub.n)) - set(part)]

    band = {c for c in range(sub.n) if any(side[v] != side[c] for v in sub.adj[c])}
    for _ in range(radius - 1):
        band |= {v for c in list(band) for v in sub.adj[c]}

    for s in (0, 1):
        core = mem[s] - band
        # Give back the most deeply embedded band members first — they are the
        # ones whose loss disconnects the core.
        interior = sorted(mem[s] & band,
                          key=lambda c: -sum(1 for v in sub.adj[c] if side[v] == s))
        while interior and (not core or not sub.connected(core)):
            band.discard(interior.pop(0))
            core = mem[s] - band
        if not core or not sub.connected(core):
            return None

    free = sorted(band)
    if not free:
        return None
    base = [sum(sub.pop[c] for c in mem[s] - band) for s in (0, 1)]

    m = cp_model.CpModel()
    x = {(c, s): m.NewBoolVar(f"x{c}_{s}") for c in free for s in (0, 1)}
    for c in free:
        m.AddExactlyOne(x[c, s] for s in (0, 1))
    for s in (0, 1):
        tot = base[s] + sum(sub.pop[c] * x[c, s] for c in free)
        m.Add(tot >= win[s][0])
        m.Add(tot <= win[s][1])

    lvl = {c: m.NewIntVar(1, len(free), f"l{c}") for c in free}
    for c in free:
        for s in (0, 1):
            support = []
            for v in sub.adj[c]:
                if v not in band:
                    if side[v] == s:
                        support.append(None)   # frozen neighbour already here
                else:
                    b = m.NewBoolVar(f"s{c}_{v}_{s}")
                    m.AddImplication(b, x[v, s])
                    m.Add(lvl[v] + 1 <= lvl[c]).OnlyEnforceIf(b)
                    support.append(b)
            if any(t is None for t in support):
                continue                        # trivially supportable
            if not support:
                m.Add(x[c, s] == 0)
            else:
                m.AddBoolOr(support).OnlyEnforceIf(x[c, s])

    # §42.4(3) counts subdivisions divided, not miles of boundary inside them,
    # and the two come apart: a seam can clip three counties briefly or cut one
    # deeply, and the edge price prefers the first while the statute prefers
    # the second. So the count itself is the objective here, with the swept
    # shape preserved only as a tie-break.
    split_terms = _subdivision_splits(
        m, x, free, band,
        [(sub.county, COUNTY_SPLIT_COST), (sub.city, CITY_SPLIT_COST)],
        frozen_side=lambda c: side[c])
    m.Minimize(sum(split_terms) + sum(1 - x[c, side[c]] for c in free))
    for c in free:
        m.AddHint(x[c, side[c]], 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    if solver.Solve(m) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    out = {c for c in range(sub.n) if side[c] == 0} - set(free)
    out |= {c for c in free if solver.Value(x[c, 0])}
    rest = set(range(sub.n)) - out
    if not out or not rest or not sub.connected(out) or not sub.connected(rest):
        return None
    return out


def _exact_two_way(sub: Iowa, win, seconds, workers, hint=None):
    """Cut a whole region in two, exactly, with CP-SAT.

    This is the base of the recursion. Near the bottom the region is small
    enough to model outright, which matters because that is also where the
    window is tightest — one district either side, a window barely wider than
    a single precinct — and where the band refinement runs out of room: the
    seam reaches every node, so no frozen core survives to anchor it.

    Contiguity is single-commodity flow, the encoding exact_feasible uses.
    Each side has one root, every other member of it absorbs one unit, and
    flow may not cross an edge whose endpoints sit on different sides.
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return None

    n = sub.n
    m = cp_model.CpModel()
    x = {(c, s): m.NewBoolVar(f"x{c}_{s}") for c in range(n) for s in (0, 1)}
    for c in range(n):
        m.AddExactlyOne(x[c, s] for s in (0, 1))
    for s in (0, 1):
        tot = sum(sub.pop[c] * x[c, s] for c in range(n))
        m.Add(tot >= win[s][0])
        m.Add(tot <= win[s][1])

    root = {(c, s): m.NewBoolVar(f"r{c}_{s}") for c in range(n) for s in (0, 1)}
    arcs = [(u, v) for u in range(n) for v in sub.adj[u]]
    f = {(u, v, s): m.NewIntVar(0, n, f"f{u}_{v}_{s}") for u, v in arcs for s in (0, 1)}
    for s in (0, 1):
        m.AddExactlyOne(root[c, s] for c in range(n))
        for u, v in arcs:
            m.Add(f[u, v, s] == 0).OnlyEnforceIf(x[u, s].Not())
            m.Add(f[u, v, s] == 0).OnlyEnforceIf(x[v, s].Not())
        for c in range(n):
            m.AddImplication(root[c, s], x[c, s])
            inflow = sum(f[v, c, s] for v in sub.adj[c])
            outflow = sum(f[c, v, s] for v in sub.adj[c])
            m.Add(inflow - outflow == x[c, s]).OnlyEnforceIf(root[c, s].Not())

    # Shortest seam, so the two halves come out compact rather than merely
    # legal. §42.4(4) judges districts one at a time, and a ragged cut here is
    # a ragged district that no later pass can undo.
    cut_terms = []
    for u in range(n):
        for v in sub.adj[u]:
            if v <= u:
                continue
            b = m.NewBoolVar(f"cut{u}_{v}")
            m.Add(b >= x[u, 0] - x[v, 0])
            m.Add(b >= x[v, 0] - x[u, 0])
            w = sub.blen.get((u, v), 1.0) * 100
            # An edge inside a county costs more to cut than one between
            # counties, so the same objective that shortens the seam also
            # steers it onto county lines wherever it has the choice. Inside a
            # city it costs more again: §42.4(3) counts both, and a city is
            # small enough that avoiding it is usually free.
            if sub.county[u] == sub.county[v]:
                w *= COUNTY_SPLIT_PENALTY
            if sub.city[u] and sub.city[u] == sub.city[v]:
                w *= CITY_SPLIT_PENALTY
            cut_terms.append(int(round(w)) * b)
    # Seam length keeps the halves compact; the split counts keep the seam on
    # political boundaries. Both matter and they are not the same thing, so
    # both are in the objective — the counts scaled to dominate, because a
    # county divided is a statutory fact and a slightly longer seam is not.
    split_terms = _subdivision_splits(
        m, x, range(n), set(range(n)),
        [(sub.county, COUNTY_SPLIT_COST * 100), (sub.city, CITY_SPLIT_COST * 100)])
    if cut_terms or split_terms:
        m.Minimize(sum(cut_terms) + sum(split_terms))

    if hint is not None:
        for c in range(n):
            m.AddHint(x[c, 0], 1 if c in hint else 0)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    if solver.Solve(m) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    out = {c for c in range(n) if solver.Value(x[c, 0])}
    rest = set(range(n)) - out
    if not out or not rest or not sub.connected(out) or not sub.connected(rest):
        return None
    return out


def split_in_two(sub: Iowa, aim, win_a, win_b, rng, radius, deadline, workers,
                 exact_max=600, want=4):
    """Candidate cuts of `sub` into two parts, cheapest method first.

    A swept cut that already lands in the window; failing that a swept cut
    nudged into it by CP-SAT across a frozen seam; failing that an exact model
    of the whole region. Cost climbs steeply along that path, so each stage
    only runs when the one before it came up short. Returns a list, because a
    cut can be legal here and still strand a child that cannot be cut at all.
    """
    cands = []
    swept = _grow_part(sub, aim, rng, want=want, deadline=deadline)
    for part, (ppop, _clen) in swept:
        if win_a[0] <= ppop <= win_a[1]:
            cands.append((part, ppop))
    remaining = deadline - time.time()
    if len(cands) < 2 and remaining > 5:
        budget = min(30.0, remaining)
        for part, _val in swept[:2]:
            fixed = _refine_two_way(sub, part, (win_a, win_b), radius, budget, workers)
            if fixed is not None:
                cands.append((fixed, sum(sub.pop[c] for c in fixed)))
    remaining = deadline - time.time()
    if not cands and sub.n <= exact_max and remaining > 10:
        budget = min(120.0, remaining)
        fixed = _exact_two_way(sub, (win_a, win_b), budget, workers,
                               hint=swept[0][0] if swept else None)
        if fixed is not None:
            cands.append((fixed, sum(sub.pop[c] for c in fixed)))
    return cands


def _grow_blocks(ia, candidates, need, rng):
    """Pick a connected set of blocks from `candidates` totaling ~need people."""
    import heapq
    start = candidates[0]
    part, pop = [], 0
    heap = [(rng.random(), start)]
    seen = {start}
    cand_set = set(candidates)
    while heap and pop < need:
        _, c = heapq.heappop(heap)
        if c not in cand_set:
            continue
        part.append(c)
        pop += ia.pop[c]
        for v in ia.adj[c]:
            if v in cand_set and v not in seen:
                seen.add(v)
                heapq.heappush(heap, (rng.random(), v))
    return part


def _grow_from_boundary(ia, boundary, target_county, need, assigned, rng):
    """Grow from boundary blocks into target_county's assigned blocks."""
    import heapq
    part, pop = [], 0
    heap = []
    seen = set()
    for c in boundary:
        for v in ia.adj[c]:
            if ia.county[v] == target_county and v not in seen:
                seen.add(v)
                heapq.heappush(heap, (rng.random(), v))
    while heap and pop < need:
        _, c = heapq.heappop(heap)
        part.append(c)
        pop += ia.pop[c]
        # Mark as taken so other districts don't grab it
        for v in ia.adj[c]:
            if ia.county[v] == target_county and v not in seen:
                seen.add(v)
                heapq.heappush(heap, (rng.random(), v))
    return part


def build_upward(ia: Iowa, k, target, mode, seed, seconds, workers=1,
                 radius=2, verbose=True):
    """Build districts from whole counties up, not from the state down.

    Iowa's LSA draws this way: group whole counties into districts, splitting
    only when the population can't be balanced any other way. Recursive
    bisection does the opposite — split the whole state, then halves, six
    levels deep — cutting through counties at every level.

    Phase 1: Build N internal districts inside each large county via
    block-level bisection within the county. These split the large county
    (unavoidable) but nothing outside it.

    Phase 2: Build rural districts by greedily grouping whole unassigned
    small counties toward the ideal population. Each district is 2-4 whole
    counties with no splits.

    Phase 3: Fine-tune: rural districts slightly under target absorb blocks
    from adjacent large-county boundaries (already split, so no new split).
    Leftover blocks are swept into the nearest district.

    Result: only the 22 large counties are split. Small counties stay whole
    by construction, not by luck.
    """
    ideal = ia.total / k
    if mode == "range":
        lo, hi = int(ideal - target / 2), int(ideal + target / 2)
    else:
        lo, hi = int(ideal - target), int(ideal + target)
    rng = random.Random(seed)
    deadline = time.time() + seconds

    # County data
    county_blocks = {}
    county_pop = {}
    for c in range(ia.n):
        county_blocks.setdefault(ia.county[c], []).append(c)
        county_pop.setdefault(ia.county[c], 0)
        county_pop[ia.county[c]] += ia.pop[c]

    # County adjacency
    county_nbrs = {}
    for (u, v) in ia.blen:
        if ia.county[u] != ia.county[v]:
            ca, cb = ia.county[u], ia.county[v]
            county_nbrs.setdefault(ca, set()).add(cb)
            county_nbrs.setdefault(cb, set()).add(ca)

    assigned = [-1] * ia.n
    next_d = 0

    # ---- Phase 1: internal districts inside large counties ----
    # Carve floor(pop / ideal) districts of EXACTLY ideal out of each large
    # county, and leave the remainder unassigned as a border region.
    #
    # Using round() instead of floor() is what made every earlier attempt
    # fail. round() forces the county's whole population into its own
    # districts, so Polk's 492,401 becomes 15 districts of 32,827 — each
    # 900 people over the legal ceiling — while the rural districts starve.
    # floor() leaves Polk 13,846 people over, and those spill outward to
    # join an adjacent rural group. Statewide the leftovers total 209,661,
    # which is exactly what the remaining districts are short: the pool for
    # the non-internal districts comes to 31,903.7 per district against an
    # ideal of 31,903.7.
    #
    # The remainder region is the outer ring of the county, so a district
    # built from it plus a neighbouring county splits only the large county,
    # which is split regardless.
    large = {cy for cy, p in county_pop.items() if p > hi}
    remainder_blocks = {}   # county -> blocks left over after internal carve
    for cy in sorted(large, key=lambda c: -county_pop[c]):
        n = int(county_pop[cy] // ideal)
        blocks = county_blocks[cy]
        if n < 1:
            remainder_blocks[cy] = list(blocks)
            continue
        # Carve n districts of EXACTLY ideal, one at a time, and let whatever
        # is left be the remainder. Asking bisection for n+1 equal parts does
        # not work: a county holding n*ideal + leftover splits into n+1 parts
        # of (n*ideal + leftover)/(n+1), so Polk came out as 16 districts of
        # 30,775 -- every one illegal -- instead of 15 of 31,904 plus a spill.
        pool = set(blocks)
        made = 0
        for _ in range(n):
            if not pool:
                break
            psub = ia.subgraph(sorted(pool))
            if psub.total < ideal:
                break
            # Peel one ideal-sized piece off the edge of what is left.
            got = _grow_part(psub, int(round(ideal)), rng, want=1)
            if not got:
                break
            part_local, (ppop, _clen) = got[0]
            piece = {psub.parent_index[c] for c in part_local}
            rest = pool - piece
            if rest and not ia.connected(rest):
                break
            for c in piece:
                assigned[c] = next_d + made
            pool = rest
            made += 1
        next_d += made
        spill = sorted(pool)
        if spill:
            remainder_blocks[cy] = spill
        if verbose:
            spill_pop = sum(ia.pop[c] for c in spill)
            print(f"  {cy}: {made} internal districts"
                  + (f", {spill_pop:,} people spill outward" if spill else "")
                  + f" [{time.time() - (deadline - seconds):.0f}s]")

    # ---- Phase 2: rural districts via population-aware unit matching ----
    # The units being grouped are whole small counties AND the leftover rings
    # of large counties. Including the leftovers is what closes the population
    # gap: they hold 209,661 people, which is exactly what the rural districts
    # are short. A group of one leftover plus one small county splits only the
    # large county, which was split anyway.
    #
    # From here on "unit" means either a small county name or the string
    # "<county> (rest)" standing for that county's leftover ring.
    unit_pop = {}
    unit_blocks = {}
    for cy in county_blocks:
        if cy not in large:
            unit_pop[cy] = county_pop[cy]
            unit_blocks[cy] = county_blocks[cy]
    for cy, blocks in remainder_blocks.items():
        if not blocks:
            continue
        name = f"{cy} (rest)"
        unit_pop[name] = sum(ia.pop[c] for c in blocks)
        unit_blocks[name] = blocks

    # Adjacency between units, from block borders.
    unit_of = {}
    for name, blocks in unit_blocks.items():
        for c in blocks:
            unit_of[c] = name
    unit_nbrs = {}
    for (u, v) in ia.blen:
        a, b = unit_of.get(u), unit_of.get(v)
        if a and b and a != b:
            unit_nbrs.setdefault(a, set()).add(b)
            unit_nbrs.setdefault(b, set()).add(a)

    # Grow groups toward ideal instead of matching fixed-size pairs. The
    # units now vary from a 400-person leftover ring to a 52,000-person
    # county, so a pair-matcher cannot balance them; a group takes whatever
    # number of neighbours it needs to reach the window and then stops.
    #
    # Seeding from the most constrained unit (fewest free neighbours) first
    # keeps isolated corners of the state from being stranded at the end.
    n_groups = k - next_d
    groups = []
    matched = set()
    for _ in range(max(1, n_groups)):
        free = set(unit_pop) - matched
        if not free:
            break

        def free_degree(u):
            return sum(1 for nb in unit_nbrs.get(u, ()) if nb in free)

        seed = min(free, key=lambda u: (free_degree(u), -unit_pop[u]))
        g = {seed}
        pop = unit_pop[seed]
        while pop < lo:
            cands = {nb for u in g for nb in unit_nbrs.get(u, ())
                     if nb in free and nb not in g}
            if not cands:
                break
            # Prefer the neighbour that lands the group closest to ideal,
            # without overshooting the ceiling when we are already legal.
            best = min(cands, key=lambda u: abs(pop + unit_pop[u] - ideal))
            if pop >= lo and pop + unit_pop[best] > hi:
                break
            g.add(best)
            pop += unit_pop[best]
        groups.append(g)
        matched |= g

    # Anything still unmatched joins an adjacent group.
    for u in sorted(set(unit_pop) - matched, key=lambda u: -unit_pop[u]):
        placed = False
        for g in sorted(groups, key=lambda g: sum(unit_pop[x] for x in g)):
            if any(nb in g for nb in unit_nbrs.get(u, ())):
                g.add(u)
                placed = True
                break
        if not placed and groups:
            min(groups, key=lambda g: sum(unit_pop[x] for x in g)).add(u)

    # Assign each group to a district
    for g in groups:
        for cy in g:
            for c in unit_blocks[cy]:
                if assigned[c] == -1:
                    assigned[c] = next_d
        pop = sum(unit_pop[cy] for cy in g)
        if verbose:
            print(f"  district {next_d + 1}: {', '.join(sorted(g))} ({pop:,})")
        next_d += 1

    # ---- Phase 3: sweep up leftover blocks ----
    for c in range(ia.n):
        if assigned[c] != -1:
            continue
        # Find the nearest assigned neighbour
        for v in ia.adj[c]:
            if assigned[v] != -1:
                assigned[c] = assigned[v]
                break
        if assigned[c] == -1:
            # No assigned neighbour — assign to district 0
            assigned[c] = 0

    # ---- Phase 4: auto-fill from large counties ----
    # For each under-populated district, grow into the nearest LARGE county
    # (already split, so zero new county splits). Track populations
    # incrementally so each block transfer is O(1). Only districts with no
    # reachable large county are left for human input.
    import heapq as _hq4
    must_split = {cy for cy, p in county_pop.items() if p > hi}

    # Precompute: for each district, which large counties border it
    d_large = {}  # district -> set of adjacent large counties
    for c in range(ia.n):
        cy = ia.county[c]
        if cy not in must_split:
            continue
        d = assigned[c]
        for v in ia.adj[c]:
            d2 = assigned[v]
            if d2 != d:
                d_large.setdefault(d2, set()).add(cy)

    # Iterate until nothing moves. Filling one district frees population for
    # the next, and shedding an over-full one gives its neighbour room, so the
    # two passes feed each other and a fixed number of rounds stops early.
    # Only a couple of rounds here. These greedy fills were the whole fix
    # before the flow existed; now they run just far enough to take the
    # obvious free moves, and the flow below settles the rest globally.
    # Letting them run to convergence lets them make grabby local choices
    # that the flow then has to work around.
    for pass_num in range(2):
        dp = [0] * k
        for c in range(ia.n):
            dp[assigned[c]] += ia.pop[c]
        fixed = False
        for d_u in range(k):
            if dp[d_u] >= lo:
                continue
            need = int(ideal - dp[d_u])
            # Which large counties border this district?
            adj_large = d_large.get(d_u, set())
            if not adj_large:
                # Check block-level adjacency directly
                for c in range(ia.n):
                    if assigned[c] == d_u:
                        for v in ia.adj[c]:
                            if ia.county[v] in must_split and assigned[v] != d_u:
                                adj_large.add(ia.county[v])
                d_large[d_u] = adj_large
            if not adj_large:
                continue  # no large county — will be flagged as stuck

            # Pick the large county with the most excess blocks
            best_cy = None
            best_excess = 0
            for cy in adj_large:
                # Total pop of this county's blocks NOT in d_u
                cy_pop = sum(ia.pop[c] for c in range(ia.n)
                             if ia.county[c] == cy and assigned[c] != d_u)
                if cy_pop > best_excess:
                    best_excess = cy_pop
                    best_cy = cy
            if best_cy is None:
                continue

            # Grow from d_u's boundary into best_cy's blocks
            frontier = []
            for c in range(ia.n):
                if assigned[c] == d_u:
                    for v in ia.adj[c]:
                        if ia.county[v] == best_cy and assigned[v] != d_u:
                            frontier.append(v)
            if not frontier:
                continue

            heap = [(rng.random(), v) for v in frontier]
            _hq4.heapify(heap)
            seen = set(frontier)
            moved = 0
            while heap and moved < need:
                _, c = _hq4.heappop(heap)
                d_from = assigned[c]
                if dp[d_from] - ia.pop[c] < lo:
                    continue
                assigned[c] = d_u
                dp[d_from] -= ia.pop[c]
                dp[d_u] += ia.pop[c]
                moved += ia.pop[c]
                for v in ia.adj[c]:
                    if ia.county[v] == best_cy and v not in seen and assigned[v] != d_u:
                        seen.add(v)
                        _hq4.heappush(heap, (rng.random(), v))
            if moved > 0:
                fixed = True

        # Shed overshoot the same way. A group that grew past the ceiling
        # gives blocks back to a neighbouring district inside a large county
        # — the county is split regardless, so this costs no new split. This
        # is the mirror of the fill above and is what lets Phase 2 grow
        # greedily without having to land the window exactly.
        for d_o in range(k):
            if dp[d_o] <= hi:
                continue
            excess = int(dp[d_o] - ideal)
            frontier = []
            for c in range(ia.n):
                if assigned[c] != d_o or ia.county[c] not in must_split:
                    continue
                if any(assigned[v] != d_o for v in ia.adj[c]):
                    frontier.append(c)
            if not frontier:
                continue
            heap = [(rng.random(), c) for c in frontier]
            _hq4.heapify(heap)
            seen = set(frontier)
            shed = 0
            while heap and shed < excess:
                _, c = _hq4.heappop(heap)
                # Give it to the neediest neighbouring district
                takers = sorted({assigned[v] for v in ia.adj[c]
                                 if assigned[v] != d_o}, key=lambda d: dp[d])
                if not takers:
                    continue
                d_t = takers[0]
                if dp[d_t] + ia.pop[c] > hi or dp[d_o] - ia.pop[c] < lo:
                    continue
                assigned[c] = d_t
                dp[d_o] -= ia.pop[c]
                dp[d_t] += ia.pop[c]
                shed += ia.pop[c]
                for v in ia.adj[c]:
                    if (assigned[v] == d_o and ia.county[v] in must_split
                            and v not in seen):
                        seen.add(v)
                        _hq4.heappush(heap, (rng.random(), v))
            if shed > 0:
                fixed = True

        if not fixed:
            break

    # Ensure exactly k non-empty districts
    non_empty = len(set(assigned[c] for c in range(ia.n) if assigned[c] != -1))
    while non_empty < k:
        # Find the largest district and split it
        dp = [0] * (max(assigned) + 1)
        for c in range(ia.n):
            if assigned[c] >= 0:
                dp[assigned[c]] += ia.pop[c]
        biggest = max(range(len(dp)), key=lambda d: dp[d] if dp[d] > 0 else 0)
        members = [c for c in range(ia.n) if assigned[c] == biggest]
        sub = ia.subgraph(members)
        half = _grow_blocks(ia, list(range(sub.n)),
                               sub.total // 2, rng)
        new_label = max(assigned) + 1
        for c in half:
            assigned[sub.parent_index[c]] = new_label
        non_empty += 1
        if verbose:
            print(f"  split district {biggest+1} to create district {new_label+1}")

    # Consolidate labels to 0..k-1
    label_map = {}
    next_label = 0
    for d in range(max(assigned) + 1):
        if any(assigned[c] == d for c in range(ia.n)):
            label_map[d] = next_label
            next_label += 1
    for c in range(ia.n):
        assigned[c] = label_map.get(assigned[c], 0)

    # Ensure exactly k non-empty districts: if the builder produced fewer
    # groups than k, some district numbers are unused. Consolidate labels.
    label_map = {}
    next_label = 0
    for d in range(k):
        if any(assigned[c] == d for c in range(ia.n)):
            label_map[d] = next_label
            next_label += 1
    for c in range(ia.n):
        assigned[c] = label_map.get(assigned[c], 0)

    # ---- Phase 5: route the surplus by min-cost flow ----
    #
    # What is left is a transport problem, and solving it one district at a
    # time is why every greedy attempt overshot on splits. Some districts hold
    # more than ideal, others less, and the two sets are rarely adjacent — the
    # surplus has to travel across the state. A greedy fix takes from whoever
    # is nearest and splits a county to do it; it cannot see that routing the
    # same people one district further along would have cost nothing.
    #
    # So state it globally. One node per district, supply = pop - ideal, and an
    # arc wherever two districts touch. The cost of an arc is what pushing
    # people along it does to the split count:
    #
    #   0   the districts already share a county that is already split
    #   1   they share a county that is whole (moving here splits it)
    #   4   they share no county at all, so the receiving district would have
    #       to reach into a county it has no presence in
    #
    # Min-cost flow then answers, in one solve, which districts should send how
    # much to which neighbours so that everyone lands in the window and the
    # fewest counties get cut. Only then are blocks moved, in the amounts the
    # flow prescribes.
    try:
        from ortools.graph.python import min_cost_flow as _mcf
    except ImportError:
        _mcf = None

    if _mcf is not None:
        dp = [0] * k
        for c in range(ia.n):
            dp[assigned[c]] += ia.pop[c]

        # Which counties each district holds, and which are already split.
        d_counties = [set() for _ in range(k)]
        cy_districts = {}
        for c in range(ia.n):
            d_counties[assigned[c]].add(ia.county[c])
            cy_districts.setdefault(ia.county[c], set()).add(assigned[c])
        split_now = {cy for cy, ds in cy_districts.items() if len(ds) > 1}

        # District adjacency, and the counties along each shared border.
        border_counties = {}
        for (u, v) in ia.blen:
            du, dv = assigned[u], assigned[v]
            if du == dv:
                continue
            key = (du, dv) if du < dv else (dv, du)
            border_counties.setdefault(key, set()).update(
                (ia.county[u], ia.county[v]))

        def arc_cost(da, db):
            shared = d_counties[da] & d_counties[db]
            if not shared:
                return 4
            return 0 if any(cy in split_now for cy in shared) else 1

        solver = _mcf.SimpleMinCostFlow()
        arc_of = {}
        for (da, db), _cys in border_counties.items():
            cost = arc_cost(da, db)
            cap = int(ia.total)          # effectively uncapped
            arc_of[(da, db)] = solver.add_arc_with_capacity_and_unit_cost(
                da, db, cap, cost)
            arc_of[(db, da)] = solver.add_arc_with_capacity_and_unit_cost(
                db, da, cap, cost)

        # Supplies must sum to zero, so the rounding slack goes on one node.
        supply = [int(dp[d] - round(ideal)) for d in range(k)]
        drift = sum(supply)
        supply[max(range(k), key=lambda d: supply[d])] -= drift
        for d in range(k):
            solver.set_node_supply(d, supply[d])

        if solver.solve() == solver.OPTIMAL:
            # Realise the flow: for each arc carrying people, move that many
            # from the giver to the taker along their shared border.
            shipments = []
            for (da, db), arc in arc_of.items():
                amt = solver.flow(arc)
                if amt > 0:
                    shipments.append((arc_cost(da, db), -amt, da, db))
            shipments.sort()          # free arcs first, largest first

            for _cost, negamt, d_from, d_to in shipments:
                amt = -negamt
                # Prefer blocks in counties both districts already hold, and
                # among those the ones already split — that is the free path
                # the flow was routed along.
                shared = d_counties[d_from] & d_counties[d_to]
                frontier = [c for c in range(ia.n)
                            if assigned[c] == d_from
                            and any(assigned[v] == d_to for v in ia.adj[c])]
                if not frontier:
                    continue
                # Only draw from counties this shipment can cross for free —
                # ones already split, or ones both districts already hold.
                # Without this the realisation wanders into whole counties and
                # undoes the very splits the flow was routed to avoid.
                # Hard rule, not a preference: a shipment may only cross a
                # county that is already split, or one both districts already
                # hold. Measured, the difference is stark — allowing anything
                # else took the map from 22 splits to 62 while fixing only
                # eleven districts' population. Splits are the thing this
                # whole approach exists to protect.
                frontier = [c for c in frontier
                            if ia.county[c] in split_now or ia.county[c] in shared]
                if not frontier:
                    continue
                frontier.sort(key=lambda c: (
                    0 if ia.county[c] in split_now else 1,
                    0 if ia.county[c] in shared else 1))
                # Take the biggest blocks first so the shipment closes in few
                # moves, then fall back to smaller ones to land on the number.
                # Skipping a block that would overshoot, rather than stopping,
                # matters: one oversized block near the front used to abandon
                # the rest of a shipment the flow had already committed to.
                heap = [(-ia.pop[c], rng.random(), c) for c in frontier]
                _hq4.heapify(heap)
                seen = set(frontier)
                sent = 0
                while heap and sent < amt:
                    _, _, c = _hq4.heappop(heap)
                    if assigned[c] != d_from:
                        continue
                    if dp[d_from] - ia.pop[c] < lo:
                        continue
                    if dp[d_to] + ia.pop[c] > hi:
                        continue
                    if sent + ia.pop[c] > amt + 200:
                        continue
                    assigned[c] = d_to
                    dp[d_from] -= ia.pop[c]
                    dp[d_to] += ia.pop[c]
                    sent += ia.pop[c]
                    cy = ia.county[c]
                    if cy in cy_districts:
                        cy_districts[cy].add(d_to)
                        if len(cy_districts[cy]) > 1:
                            split_now.add(cy)
                    d_counties[d_to].add(cy)
                    for v in ia.adj[c]:
                        if assigned[v] == d_from and v not in seen:
                            seen.add(v)
                            _hq4.heappush(heap, (-ia.pop[v], rng.random(), v))
            if verbose:
                dp2 = [0] * k
                for c in range(ia.n):
                    dp2[assigned[c]] += ia.pop[c]
                out = sum(1 for d in dp2 if d < lo or d > hi)
                print(f"  flow: {len(shipments)} shipments, "
                      f"{out} district(s) still outside the window")

    # ---- Report ----
    stuck = []
    dp = [0] * k
    for c in range(ia.n):
        dp[assigned[c]] += ia.pop[c]
    for d in range(k):
        if dp[d] < lo:
            stuck.append(d)

    actual_k = len(set(assigned))
    if verbose:
        seen = {}
        for c in range(ia.n):
            seen.setdefault(ia.county[c], set()).add(assigned[c])
        ns = sum(1 for s in seen.values() if len(s) > 1)
        plan = Plan(ia, assigned, actual_k)
        dp_sorted = sorted(dp)
        print(f"  build_upward: {actual_k} districts, range {dp_sorted[-1]-dp_sorted[0]:,}, "
              f"{ns} county splits, contiguous {plan.all_ok()}")
        if stuck:
            print(f"  {len(stuck)} district(s) need human input: "
                  + ", ".join(f"d{d+1} ({dp[d]:,})" for d in stuck[:8])
                  + ("..." if len(stuck) > 8 else ""))

    return assigned, {"failure": None,
                      "method": "build_upward",
                      "stuck": stuck}


def solve_county_first(ia: Iowa, k, target, mode, seed, seconds, workers=1,
                       radius=2, city_protect=False, verbose=True):
    """County-first legislative solver.

    Most county splits come from bisection cutting through small counties.
    This solver avoids them by solving the senate map on a hybrid graph
    where small counties are atomic nodes and large counties are pre-split
    into chunks. The senate solver never sees individual blocks of small
    counties, so it cannot split them.

    Flow:
    1. Pre-split each large county into ~ideal chunks via block bisection
    2. Contract small counties and chunks into a hybrid graph
    3. Solve senate (k/2) on the hybrid graph with seed+anneal+polish
    4. Expand to blocks, halve each senate district

    Only large counties are split (unavoidably). Small counties stay whole
    through the senate pass. Halving may split a few, but the county-aware
    sweep keeps that minimal.
    """
    if k % 2:
        return None, {"failure": f"nested maps need an even district count, not {k}"}
    k_sen = k // 2
    ideal = ia.total / k
    sen_ideal = ia.total / k_sen
    if mode == "range":
        lo = int(math.floor(ideal - target / 2))
        hi = int(math.ceil(ideal + target / 2))
    else:
        lo, hi = pop_window(ia, k, target, mode)

    t0 = time.time()
    groups = county_clusters(ia, sen_ideal, verbose=verbose)
    hybrid = ia.contract(groups)

    # Solve senate on the hybrid graph using bisection. With only ~118 nodes,
    # bisection is fast and the population window is easy to hit. Small
    # counties are atomic nodes so they cannot be split.
    sen_target = target * 2
    sen_budget = seconds * 0.4
    sen_plan, sen_tries = generate(
        hybrid, k_sen, sen_target, mode, sen_budget, seed, radius,
        verbose=False, workers=workers, patience=3)

    if sen_plan is None or sen_plan.violation(mode, sen_ideal) > sen_target:
        if verbose:
            v = sen_plan.violation(mode, sen_ideal) if sen_plan else "?"
            # This is the optional fast route, not the solve. It missing is
            # ordinary and the fallback below is the one that matters, so the
            # wording should not read like the run has gone wrong.
            print(f"  county-first senate attempt missed by {v:,} people "
                  f"(optional fast route)")
        return None, {"failure": f"no balanced senate map on hybrid graph"}

    sen_asg_h = sen_plan.asg

    # Expand senate assignment to blocks
    sen_asg = [0] * ia.n
    for g in range(hybrid.n):
        for c in hybrid.parent_index[g]:
            sen_asg[c] = sen_asg_h[g]

    if verbose:
        dp = sorted(sum(ia.pop[c] for c in range(ia.n) if sen_asg[c] == d)
                    for d in range(k_sen))
        print(f"  senate: {k_sen} districts, range {dp[-1]-dp[0]:,} "
              f"from {hybrid.n} hybrid nodes [{time.time()-t0:.0f}s]")

    # Halve each senate district into two house districts
    halve_deadline = time.time() + seconds * 0.4
    asg = [0] * ia.n
    senate_of = [0] * ia.n
    label = 0
    for d in range(k_sen):
        if time.time() > halve_deadline:
            return None, {"failure": f"ran out of time while halving district {d+1}"}
        members = [c for c in range(ia.n) if sen_asg[c] == d]
        sub = ia.subgraph(members)
        pop = sub.total
        win_a = (max(lo, pop - hi), min(hi, pop - lo))
        win_b = (pop - win_a[1], pop - win_a[0])
        if win_a[0] > win_a[1]:
            return None, {"failure":
                f"senate district {d+1} ({pop:,}) cannot be halved"}
        cands = split_in_two(sub, int(round(pop / 2)), win_a, win_b,
                             random.Random(seed + d), radius,
                             halve_deadline, workers)
        if not cands:
            return None, {"failure":
                f"could not halve senate district {d+1} ({pop:,}, {sub.n} units)"}
        part, _ = cands[0]
        for c in range(sub.n):
            asg[sub.parent_index[c]] = label + (0 if c in part else 1)
            senate_of[sub.parent_index[c]] = d
        label += 2

    # Post-pass refinement
    remaining = halve_deadline + seconds * 0.4 - time.time()
    if remaining > 10:
        asg = consolidate_counties(ia, asg, k, target, mode, verbose=verbose)
        asg = refine_plan(ia, asg, k, target, mode,
                          min(remaining * 0.6, 120), verbose=verbose)

    return asg, {"senate": sen_asg, "senate_of": senate_of,
                 "k_senate": k_sen, "failure": None}


def solve_nested(ia: Iowa, k, target, mode, seed, seconds, workers=1, radius=2,
                 verbose=True, city_protect=False):
    """House districts two to a senate district, as art. III §35 requires.

    Iowa does not draw its two legislative maps independently: the
    constitution says each senatorial district is composed of two
    representative districts, so the senate map is drawn first and each of its
    districts is halved.

    Plain bisection does not produce that by accident. Splitting kk into kk//2
    and the rest sends odd regions down a 1+2 branch, which leaves a district
    with no partner — at k=100 that happens 28 times. Nesting has to be built.

    The senate pass runs against twice the house tolerance, which is exactly
    the condition for a senate district to be halvable: population within
    [2*lo, 2*hi] means both halves can land inside the house window.
    """
    if k % 2:
        return None, {"failure": f"nested maps need an even district count, not {k}"}
    k_sen = k // 2
    ideal = ia.total / k
    if mode == "range":
        lo = int(math.floor(ideal - target / 2))
        hi = int(math.ceil(ideal + target / 2))
    else:
        lo, hi = pop_window(ia, k, target, mode)

    if verbose:
        print(f"  senate pass: {k_sen} districts, population "
              f"{2 * lo:,}-{2 * hi:,} each (twice the house window)")

    def halve_all(sen_asg, deadline, rng):
        """Cut every senate district in two. Returns (asg, senate_of) or the
        reason the first one that would not cut refused."""
        asg, senate_of, label = [0] * ia.n, [0] * ia.n, 0
        for d in range(k_sen):
            if time.time() > deadline:
                return None, f"ran out of time while halving senate district {d + 1}"
            members = [c for c in range(ia.n) if sen_asg[c] == d]
            sub = ia.subgraph(members)
            pop = sub.total
            win_a = (max(lo, pop - hi), min(hi, pop - lo))
            win_b = (pop - win_a[1], pop - win_a[0])
            if win_a[0] > win_a[1]:
                return None, (f"senate district {d + 1} holds {pop:,} people, "
                              f"which cannot be halved into two house "
                              f"districts of {lo:,}-{hi:,}")
            cands = split_in_two(sub, int(round(pop / 2)), win_a, win_b, rng,
                                 radius, deadline, workers)
            if not cands:
                return None, (f"could not halve senate district {d + 1} "
                              f"({pop:,} people, {sub.n} units)")
            part, _ = cands[0]
            for c in range(sub.n):
                asg[sub.parent_index[c]] = label + (0 if c in part else 1)
                senate_of[sub.parent_index[c]] = d
            label += 2
        return (asg, senate_of), None

    # Whether a senate district can be halved is decided by the senate map,
    # not by the halving: 21 lumpy precincts holding two districts' worth of
    # people may have no contiguous half near the window at all. That is a
    # property of where the senate lines fell, so a refusal sends the senate
    # pass back for a different map rather than ending the run.
    #
    # Senate gets nearly all of each attempt's budget — it is the hard part
    # (175k nodes at k=50) and takes 190-240s depending on the seed. Halving
    # is cheap by comparison: each district is a small subgraph and the sweep
    # almost always lands, so 10% is plenty.
    #
    # This was 80%, which put the senate pass right at the edge of a 300s
    # budget: seeds that happened to take 190s finished and seeds that took
    # 250s reported "out of time at depth 1", so the same command succeeded or
    # failed run to run. A margin that thin is a coin flip dressed as a
    # deadline.
    # City protection for the senate pass. Locking cities at house level
    # (k=100) does not converge — the contracted graph is still 124k nodes.
    # At senate level (k=50) it finishes in ~30 seconds and cuts city splits
    # roughly in half. Halving preserves the protection: a city inside one
    # senate district stays inside one of its two house halves.
    sen_sub = ia
    sen_groups = None
    if city_protect and any(ia.city):
        sen_ideal = ia.total / k_sen
        sen_hi = sen_ideal + target
        sen_groups, _ = city_groups(ia, sen_hi,
                                    cap=CITY_LOCK_SHARE * sen_ideal,
                                    verbose=verbose)
        sen_sub = ia.contract(sen_groups)
        if verbose:
            print(f"  senate city lock: {ia.n:,} -> {sen_sub.n:,} nodes")

    deadline = time.time() + seconds
    why = None
    for attempt in range(NEST_SENATE_TRIES):
        left = deadline - time.time()
        if left <= 10:
            break
        sen_asg_sub, sen_info = solve_by_bisection(
            sen_sub, k_sen, target * 2, mode, seed + attempt * 7919,
            left * 0.9, workers, radius, verbose=False, _refine=False)
        if sen_asg_sub is None:
            why = f"no senate map: {sen_info['failure']}"
            continue
        # Expand contracted senate assignment back to the full graph
        if sen_groups:
            sen_asg = [0] * ia.n
            for g in range(sen_sub.n):
                for c in sen_sub.parent_index[g]:
                    sen_asg[c] = sen_asg_sub[g]
        else:
            sen_asg = sen_asg_sub
        got, why = halve_all(sen_asg, deadline, random.Random(seed + attempt))
        if got is not None:
            asg, senate_of = got
            # Post-bisection refinement on the final house plan
            remaining = deadline - time.time()
            if remaining > 10:
                asg = refine_plan(ia, asg, k, target, mode,
                                  min(remaining * 0.6, 120), verbose=verbose)
            return asg, {"senate": sen_asg, "senate_of": senate_of,
                         "k_senate": k_sen, "senate_attempts": attempt + 1,
                         "levels": sen_info.get("levels", []), "failure": None}
        if verbose:
            print(f"  senate map {attempt + 1} could not be halved "
                  f"({why}); redrawing it")

    return None, {"failure": why or "no senate map within the budget",
                  "stage": "house"}


def solve_protecting_cities(ia: Iowa, k, target, mode, seed, seconds,
                            workers=1, radius=2, nested=False, verbose=True):
    """Draw the map with cities held whole, releasing as few as will work.

    For nested runs the city lock is applied at senate level (k//2) rather
    than house level (k). At k=100 the contracted graph is too large for the
    lock to converge, but at k=50 it finishes in about 30 seconds and cuts
    city splits roughly in half. Halving each senate district then preserves
    that protection because a city that fits inside one senate district is
    already whole - the halving just decides which half of the senate
    district it sits in.

    Each protected city becomes one node, so no cut can divide it. That is a
    real constraint and it can be too strong: a locked city can be most of a
    district, and a region built from a few such nodes may have no split that
    lands in the population window at all. Measured at k=50 with every city
    locked, the search fails.

    So the ban is enforced, and relaxed only as far as it must be. Cities are
    released largest first - the biggest are the ones that make a region
    unsplittable - doubling the number released on each failure. Iowa Code
    42.4(3) asks for the number of divided cities to be as small as possible,
    not zero, and this reports exactly which ones it had to give up and why.
    """
    ideal = ia.total / k
    hi = (int(math.ceil(ideal + target / 2)) if mode == "range"
          else pop_window(ia, k, target, mode)[1])
    # Only lock cities up to this share of a district. Above it the node is
    # too coarse to land the population window on; below it there is always
    # unincorporated land or a smaller town nearby to absorb the remainder.
    # A whole district: the ladder below releases what turns out to be too
    # much, so there is nothing to gain by pre-releasing here.
    groups, oversized = city_groups(ia, hi, cap=hi, verbose=verbose)
    groups.sort(key=lambda g: -sum(ia.pop[c] for c in g))

    solver = solve_nested if nested else solve_by_bisection
    # For nested runs, lock cities at senate level inside solve_nested
    # rather than house level here. The senate-level lock converges; the
    # house-level one does not.
    if nested and ia.n > 50_000:
        if verbose:
            print("  county-first solver (senate on hybrid county graph)")
        asg, info = solve_county_first(
            ia, k, target, mode, seed, min(seconds * 0.3, 60),
            workers, radius, city_protect=True, verbose=verbose)
        if asg is not None:
            return asg, info
        if verbose:
            print("  county-first did not converge (it is the fast path, and "
                  "it often does not) — using the senate city lock instead")
        asg, info = solve_nested(
            ia, k, target, mode, seed, seconds - 65, workers, radius,
            verbose=False, city_protect=True)
        if asg is not None:
            info = dict(info or {})
            info["cities_locked"] = "senate-level"
            info["cities_released"] = []
            info["cities_oversized"] = oversized
            return asg, info
        if verbose:
            print("  nested solve failed; trying non-nested with city sweep")
        if asg is not None:
            info = dict(info or {})
            info["cities_locked"] = "senate-level"
            info["cities_released"] = []
            info["cities_oversized"] = oversized
            return asg, info
        # If nested fails entirely, fall through to non-nested below
        if verbose:
            print("  nested solve failed; trying non-nested with city sweep")

    # Non-nested path: lock cities at the target k directly.
    #
    # The ladder used to hand every rung the same remaining slice, so at
    # precinct resolution -- where the baseline solve takes 2 seconds and the
    # slice allowed 15 -- it exhausted the whole lock budget on a few wide
    # rungs, gave up, and unlocked every city at once. The map then shredded
    # whatever it fell on, which is what a user sees as the option "not
    # working". Each rung gets the smaller of its fair share of what is left
    # and a multiple of the fastest observed solve, so narrow rungs stay cheap
    # and the ladder can actually climb.
    deadline = time.time() + seconds
    released = 0
    attempts = 0
    fastest = None
    rungs = [0, 1, 2, 4, 8, 16, 32, 64, 128, 256]
    while True:
        remaining_lock = deadline - time.time()
        if remaining_lock <= 1 or released >= len(groups):
            if verbose:
                print("  holding every city whole did not converge; falling "
                      "back to minimising splits")
            # Try nested first. If it fails for time reasons on a large graph,
            # fall back to plain bisection so the run produces a map rather
            # than nothing — a legal k=100 map with city-aware sweeps but
            # without nesting is more useful than no map at all.
            asg, info = solver(ia, k, target, mode, seed,
                               deadline - time.time(), workers, radius,
                               verbose=False)
            if asg is None and nested:
                if verbose:
                    print("  nested solve failed; retrying without nesting")
                asg, info = solve_by_bisection(
                    ia, k, target, mode, seed,
                    deadline - time.time(), workers, radius, verbose=False)
            info = dict(info or {})
            info["cities_locked"] = 0
            info["cities_lock_failed"] = True
            info["cities_released"] = []
            info["cities_oversized"] = oversized
            return asg, info
        active = groups[released:]
        # Always contract, even with nothing to merge: an empty group list
        # gives every unit its own group, which is the identity and keeps
        # parent_index available for the expansion below.
        sub = ia.contract(active)
        rungs_left = max(1, len(rungs) - rungs.index(released) if released in rungs else 1)
        slice_s = remaining_lock / rungs_left
        if fastest is not None:
            slice_s = min(slice_s, max(fastest * 3, 5.0))
        if verbose:
            print(f"  {len(active):,} cities locked"
                  + (f", {released} released" if released else "")
                  + f" -> {sub.n:,} nodes"
                  + (f" ({slice_s:.0f}s)" if released else ""))
        # One rung, several seeds. A rung that fails does so in about a
        # second -- the bisection provably cannot cut the region it reached,
        # which is a property of that seed's first split, not of the lock --
        # while a rung that succeeds takes ~30s. So failing seeds are nearly
        # free and trying them is what lets a hard-but-possible lock like
        # Des Moines at k=7 be held: 2 of 12 seeds find it, and stopping at
        # the first failure would release it forever.
        asg_sub = None
        t0 = time.time()
        # Full lock is where the hard-but-possible cases live, and a failing
        # attempt costs a second. The top rung gets the most tries.
        for attempt in range(6 if released == 0 else 3):
            if time.time() + 2 > deadline:
                break
            asg_sub, info = solver(sub, k, target, mode, seed + attempt,
                                   slice_s, workers, radius, verbose=False)
            attempts += 1
            if asg_sub is not None:
                break
        took = time.time() - t0
        if asg_sub is not None:
            fastest = took if fastest is None else min(fastest, took)
        elif fastest is None or took < fastest:
            fastest = took
        if asg_sub is not None:
            asg = [0] * ia.n
            for g in range(sub.n):
                for c in sub.parent_index[g]:
                    asg[c] = asg_sub[g]
            info = dict(info or {})
            if "senate_of" in info:
                sen = [0] * ia.n
                for g in range(sub.n):
                    for c in sub.parent_index[g]:
                        sen[c] = info["senate_of"][g]
                info["senate_of"] = sen
            info["cities_released"] = [_group_city(ia, g) for g in groups[:released]]
            info["cities_locked"] = len(active)
            info["cities_oversized"] = oversized
            return asg, info
        nxt = [r for r in rungs if r > released]
        released = nxt[0] if nxt else len(groups)
        if verbose:
            print(f"  no legal map; releasing the {released} largest "
                  f"cit{'y' if released == 1 else 'ies'} and retrying")


def _group_city(ia: Iowa, group):
    return ia.city[group[0]] or ia.county[group[0]]


def solve_by_bisection(ia: Iowa, k, target, mode, seed, seconds, workers=1,
                       radius=2, verbose=True, exact_max=600, _refine=True):
    """Draw k districts by splitting the state in half, then halving again.

    Returns (asg, info). asg is None when some region could not be cut inside
    the population window; info carries the reason and the level it failed at,
    because that is what tells you whether to loosen the tolerance or raise k.
    """
    # Bisection needs every district inside one shared band, not merely inside
    # its own tolerance. pop_window bounds each district against ideal, which
    # under a range rule lets two districts sit at opposite edges and blow the
    # range at twice the slack — a k=50 run comes out at 1,017 against a 638
    # target that way. A band exactly `target` wide, centred on ideal, makes
    # the range constraint hold by construction. It is sufficient rather than
    # necessary, so it gives up a little reach in exchange for never having to
    # check the halves against each other across the recursion.
    ideal = ia.total / k
    if mode == "range":
        lo = int(math.floor(ideal - target / 2))
        hi = int(math.ceil(ideal + target / 2))
    else:
        lo, hi = pop_window(ia, k, target, mode)
    # How far a whole region may sit from its ideal. A leaf gets the full
    # band, because that is the legal requirement and nothing below it needs
    # room. Every region above a leaf is held to a fraction of it, which is
    # what reserves slack for the cuts still to come: a region allowed to
    # drift to the edge of its band hands its children a window narrower than
    # a single precinct, and the recursion dies at the bottom with nowhere to
    # put the error. Holding interior regions to half their band guarantees
    # each leaf split still has half the band to work with.
    half = (hi - lo) / 2.0

    def region_window(kk):
        if kk == 1:
            return lo, hi
        return (int(math.floor(kk * ideal - kk * half * BISECT_DRIFT)),
                int(math.ceil(kk * ideal + kk * half * BISECT_DRIFT)))

    rng = random.Random(seed)
    asg = [0] * ia.n
    label = [0]
    deadline = time.time() + seconds
    info = {"levels": [], "failure": None}

    def rec(members, kk, depth):
        if kk == 1:
            d = label[0]
            label[0] += 1
            for c in members:
                asg[c] = d
            return True
        if time.time() > deadline:
            info["failure"] = f"out of time at depth {depth} (region of {kk} districts)"
            return False

        sub = ia.subgraph(members)
        ka, kb = kk // 2, kk - kk // 2
        pop = sub.total
        a_lo, a_hi = region_window(ka)
        b_lo, b_hi = region_window(kb)
        win_a = (max(a_lo, pop - b_hi), min(a_hi, pop - b_lo))
        win_b = (pop - win_a[1], pop - win_a[0])
        # Aim at the half's own ideal, not at a proportional share of whatever
        # this region happens to hold. Proportional aiming carries a region's
        # error all the way down and spends the leaf's entire window on it.
        aim = min(max(int(round(ka * ideal)), win_a[0]), win_a[1])
        if win_a[0] > win_a[1]:
            info["failure"] = (
                f"no legal split of a {pop:,}-person region into {ka}+{kb} "
                f"districts at depth {depth}: the halves cannot both stay "
                f"inside {lo:,}-{hi:,} per district")
            return False

        cands = split_in_two(sub, aim, win_a, win_b, rng, radius, deadline,
                             workers, exact_max)
        if not cands:
            info["failure"] = (
                f"could not cut a {pop:,}-person region into {ka}+{kb} "
                f"districts at depth {depth}")
            return False

        # A cut can be legal here and still strand a child that cannot be cut
        # at all — 21 lumpy precincts with no contiguous subset near half their
        # population. Nothing downstream can recover from that, so on failure
        # the labels are rolled back and the next candidate tried.
        saved_label = label[0]
        for part, ppop in cands:
            left = [sub.parent_index[c] for c in sorted(part)]
            right = [sub.parent_index[c] for c in range(sub.n) if c not in part]
            if rec(left, ka, depth + 1) and rec(right, kb, depth + 1):
                if verbose and depth <= 2:
                    print(f"    depth {depth}: {pop:,} -> {ppop:,} ({ka}d) + "
                          f"{pop - ppop:,} ({kb}d)")
                info["levels"].append({"depth": depth, "ka": ka, "kb": kb,
                                       "pop_a": ppop, "pop_b": pop - ppop})
                return True
            label[0] = saved_label
            if time.time() > deadline:
                break
        return False

    ok = rec(list(range(ia.n)), k, 0)
    if not ok:
        return None, info
    # Post-bisection refinement: reduce perimeter and county splits. Reserves
    # a third of the remaining time, capped at 120s — enough for several
    # rounds of single transfers on the boundary.
    remaining = deadline - time.time()
    if _refine and remaining > 10 and ia.unit != "counties":
        asg = refine_plan(ia, asg, k, target, mode,
                          min(remaining * 0.5, 60), verbose=verbose)
    return asg, info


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
    ap.add_argument("--build-upward", action="store_true",
                    help="build districts from whole counties up (like Iowa's "
                         "LSA does), instead of splitting the state down. "
                         "Produces far fewer county splits but some districts "
                         "may be under-populated and need manual adjustment. "
                         "Only for --unit blocks")
    ap.add_argument("--bisect", action="store_true",
                    help="draw the map by recursive bisection instead of "
                         "anneal+repair. Splits the state in half, then halves "
                         "again, down to single districts. This is the only "
                         "method that works at legislative k: the flat search "
                         "stalls with a repair band it cannot close. Implied "
                         "by --unit precincts unless --flat is given")
    ap.add_argument("--keep-cities-whole", action="store_true",
                    help="do not divide a city that fits inside one district. "
                         "§42.4(3) asks for as few divided cities as possible; "
                         "this enforces it, releasing the largest cities only "
                         "where no legal map exists otherwise")
    ap.add_argument("--nested", action="store_true",
                    help="draw the senate map first and halve each of its "
                         "districts, as Iowa Const. art. III §35 requires of "
                         "state legislative maps. Needs an even k")
    ap.add_argument("--flat", action="store_true",
                    help="force the anneal+repair search even at precinct "
                         "scale, where it is not expected to find a legal map")
    ap.add_argument("--unit", choices=["counties", "precincts", "blocks"],
                    default="counties",
                    help="atomic unit for districting: counties (congressional, "
                         "k <= 6), precincts (state legislature, k > 6), or "
                         "blocks (175,199 census blocks, for tolerances too "
                         "tight for precincts to reach). Anything but counties "
                         "allows splitting counties")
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
    # Precinct scale is legislative scale, and the flat search does not reach a
    # legal map there, so bisection is the default rather than something the
    # caller has to know to ask for.
    if args.unit != "counties" and not args.flat:
        args.bisect = True
    # Build-upward is opt-in only. It was the default for blocks whenever
    # --nested was absent, which meant any block run without nesting -- k=15,
    # say -- silently got the experimental builder and came back 213,312
    # people out of balance with contiguity failing. It cannot reach a legal
    # map on its own, so it should never be reached without being asked for.
    # There is no block GeoJSON — 175,199 outlines is tens of megabytes that
    # nothing would draw — so Reock and the PNG are unavailable at that unit.
    # Every other metric is computed from the unit table and is unaffected.
    if args.unit == "blocks":
        args.no_map = True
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

    ia = Iowa(args.datadir, queen=args.queen, unit=args.unit)
    k = args.districts
    ideal = ia.total / k
    print(f"Iowa 2020 population {ia.total:,} across {ia.n} {ia.unit}")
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
    # A banked plan is a list of assignments positional in the unit table, so
    # a k=50 county plan and a k=50 precinct plan are different objects that
    # must not share a filename.
    bank_tag = f"k{k}" if ia.unit == "counties" else f"k{k}_{ia.unit}"
    bank_file = os.path.join(bank_dir, f"{bank_tag}.csv")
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

    # City boundaries are known wherever this can run: blocks carry them
    # directly, and at precincts they are derived from the block table by
    # majority vote. Only an absent block table stops this, which for the
    # precinct data that ships never happens.
    if args.keep_cities_whole and not any(ia.city):
        print("\nwarning: --keep-cities-whole needs city boundaries, which "
              f"were not available at {ia.unit} precision. Ignoring it.\n")
        args.keep_cities_whole = False

    if args.bisect:
        how = "recursive bisection"
        if args.nested:
            how += ", senate first (art. III §35)"
        if args.keep_cities_whole:
            how += ", cities held whole"
        print(f"\n{how} ({ia.n:,} {ia.unit} -> {k} districts)\n")
        if args.build_upward:
            print("  (using bottom-up county builder for fewer splits)\n")
            asg, bis_info = build_upward(
                ia, k, args.max_deviation, args.deviation_mode,
                args.seed, args.time_limit, workers=args.workers,
                radius=max(2, args.band_radius), verbose=True)
            if asg is not None and bis_info.get("stuck"):
                stuck = bis_info["stuck"]
                dp = [0] * k
                for c in range(ia.n):
                    dp[asg[c]] += ia.pop[c]
                print(f"\n  {len(stuck)} district(s) under-populated and need manual adjustment:")
                for d in stuck:
                    print(f"    district {d+1}: {dp[d]:,} people "
                          f"(needs {int(ia.total/k - dp[d]):,} more)")
                print("  Fixing these by hand is not built yet, so this map is "
                      "not usable as it stands.")
            plan, tries = Plan(ia, asg, k), 1
        elif args.keep_cities_whole:
            asg, bis_info = solve_protecting_cities(
                ia, k, args.max_deviation, args.deviation_mode, args.seed,
                args.time_limit, workers=args.workers,
                radius=max(2, args.band_radius), nested=args.nested)
        elif args.nested:
            asg, bis_info = solve_nested(
                ia, k, args.max_deviation, args.deviation_mode, args.seed,
                args.time_limit, workers=args.workers,
                radius=max(2, args.band_radius))
        else:
            asg, bis_info = solve_by_bisection(
                ia, k, args.max_deviation, args.deviation_mode, args.seed,
                args.time_limit, workers=args.workers,
            # Not --band-radius: that tunes the flat search's repair band,
            # where 1 is a sensible default over 99 counties. A seam between
            # two halves of the state needs at least a ring either side to
            # have anything to trade, and starving it here just pushes the
            # work onto the exact solver — 121s instead of 2s at k=50.
            radius=max(2, args.band_radius))
        if asg is None:
            print(f"\nNO LEGAL MAP: {bis_info['failure']}\n")
            if ia.unit == "precincts":
                print("At this k the precinct is the limit, not the search. A "
                      "district holds only a few dozen precincts, so the "
                      "halves have to land in a window narrower than one of "
                      "them. Try --unit blocks, raise --max-deviation, or "
                      "lower k.")
                if args.nested:
                    print("Nesting makes that stricter still: every senate "
                          "district has to halve as well. k=100 nested needs "
                          "--unit blocks.")
            else:
                # "Out of time" is a budget, not a verdict, and the two read
                # identically to someone watching a run fail. Say which it is.
                if "out of time" in str(bis_info.get("failure", "")):
                    print(f"That was the time limit, not a proof of "
                          f"impossibility. At k={k} on {ia.n:,} {ia.unit} the "
                          f"search needs several minutes; try "
                          f"--time-limit {max(900, int(args.time_limit * 3))}.")
                else:
                    print("Raise --max-deviation, or lower k.")
            return 2
        plan, tries = Plan(ia, asg, k), 1
        if bis_info.get("cities_lock_failed"):
            print("cities: could not hold them whole within the budget; "
                  "minimised splits instead")
        elif bis_info.get("cities_locked"):
            locked = bis_info['cities_locked']
            rel = bis_info.get("cities_released") or []
            if isinstance(locked, str):
                print(f"cities: {locked}")
            else:
                print(f"cities: {locked:,} held whole"
                      + (f"; released to reach a legal map: {', '.join(rel)}"
                         if rel else "; none had to be released"))
        if bis_info.get("k_senate"):
            print(f"nested: {bis_info['k_senate']} senate districts, "
                  f"two house districts in each")
    elif args.ratchet:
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
    # Tidy the boundary before measuring. Only unpopulated units move, so this
    # cannot change whether the map is legal -- it runs before the legality
    # check so the numbers reported describe the map that gets written.
    # Whatever is left of the budget goes into shape. Population is already
    # inside its window and staying there, so this cannot make the map
    # illegal; it only makes it shorter.
    if plan is not None:
        left = args.time_limit - (time.time() - t0)
        improve_shape(ia, plan, seconds=max(5.0, min(left, 180.0)), verbose=True)

    viol = plan.violation(args.deviation_mode, ideal)
    legal = viol <= args.max_deviation

    geo = None if args.no_map else Geo(ia, args.datadir)
    st = measure(ia, plan, geo)
    st["shape_power"] = args.shape_power if args.ratchet else None
    st["shape_cost"] = plan.shape_cost(args.shape_power)
    st["moment"] = [plan.moment(d) for d in range(k)]
    st["moment_mean"] = sum(st["moment"]) / k if k else 0.0
    st["compactness_floor"] = compactness_floor(k)
    st["meets_floor"] = legal and min(st["polsby_popper"]) >= st["compactness_floor"]
    if ratchet_info is not None:
        st["ratchet"] = ratchet_info

    print(f"\n{'LEGAL MAP FOUND' if legal else 'NO LEGAL MAP WITHIN BUDGET'}"
          f"   ({tries} attempt(s), {time.time() - t0:.1f}s)\n")
    hdr = (f"{'dist':>4} {'population':>12} {'dev from ideal':>15} {ia.unit:>9} "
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
    if ia.unit == "counties":
        print(f"county splits      0 (whole counties by construction)")
    else:
        print(f"county splits      {st['county_splits']} of "
              f"{st['counties_total']} [42.4(3) prefers whole counties]")
        if "city_splits" in st:
            floor = st["city_pieces_floor"]
            print(f"city splits        {st['city_splits']} of "
                  f"{st['cities_total']} [42.4(3) counts cities too]")
            wide = st.get("city_splits_statewide")
            if wide is not None and wide != st["city_splits"]:
                print(f"                   ({wide} cities reach two districts "
                      f"counting a county-line city as one)")
            print(f"city cuts          {st['city_pieces']} "
                  f"(arithmetic floor {floor}; a city bigger than a district "
                  f"cannot be whole)")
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

    # Everything above is measurable. The part of §42.4(3) that is not — "as
    # few as possible" — is where these maps are weakest, and a run that ends
    # on a row of PASSes should not leave the impression that it is done.
    if ia.unit != "counties":
        print("\nnote: these tests are the measurable parts of Iowa Code 42.4.")
        print("      42.4(3) also asks for as few divided counties and cities")
        print("      'as possible', which no program can check. Iowa's")
        print("      Legislative Services Agency builds districts up from whole")
        print("      counties by hand, splitting one only when nothing else")
        print("      balances, and their plans divide far fewer than this one.")
        print("      Treat this as a study of what the arithmetic allows, not")
        print("      as a plan anyone would adopt.")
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
    # A block plan is exact but undrawable: 175,199 outlines is not something
    # a browser renders. Roll it up to precincts, which the map can draw, by
    # giving each precinct the district holding most of its people. Where a
    # precinct is genuinely split that colour is an approximation, so the
    # count of split precincts rides along and the UI says so rather than
    # letting the map imply a precision it does not have. The block CSV above
    # remains the authoritative plan.
    if ia.unit == "blocks" and ia.parent:
        tally = {}
        for c in range(ia.n):
            d = plan.asg[c] + 1
            per = tally.setdefault(ia.parent[c], {})
            per[d] = per.get(d, 0) + ia.pop[c]
        split = sum(1 for v in tally.values() if len(v) > 1)
        st["split_precincts"] = split
        st["precincts_total"] = len(tally)
        # Written in the precinct file's own order so the row positions line
        # up with the outline file the map is drawn from.
        pia = Iowa(args.datadir, unit="precincts")
        roll = rollup_to_precincts(pia, tally)
        roll_path = os.path.join(args.outdir, f"plan_{tag}_precincts.csv")
        with open(roll_path, "w") as fh:
            fh.write("precinct,district,population\n")
            for i, name in enumerate(pia.names):
                v = tally.get(name, {})
                fh.write(f"{name},{roll[i]},{sum(v.values())}\n")
        print(f"wrote {roll_path} "
              f"({split} of {len(tally)} precincts split across districts)")

    json.dump(st, open(os.path.join(args.outdir, f"plan_{tag}.json"), "w"), indent=2)
    print(f"\nwrote {args.outdir}/plan_{tag}.csv")

    # Seed bank: if this plan is legal, save it as the warm-start hint for
    # next time and update the co-occurrence memory for block derivation.
    if legal:
        bank_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bank")
        os.makedirs(bank_dir, exist_ok=True)
        # Update co-occurrence memory for block derivation. Only counties:
        # the memory feeds seed_plan's pre-merging, and bisection never calls
        # it, so at precinct scale this would accumulate tens of thousands of
        # pairs per run that nothing ever reads.
        if ia.unit == "counties":
            update_cooccurrence(k, plan.asg, ia)
        bank_metrics = os.path.join(bank_dir, f"{bank_tag}.json")
        bank_csv = os.path.join(bank_dir, f"{bank_tag}.csv")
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
