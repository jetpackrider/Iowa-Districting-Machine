"""Redraw one county's internal district boundary and leave the rest of the map alone.

A finished map sometimes divides a county along a boundary that is legal and
balanced and still looks wrong -- a staircase of blocks reaching across the
county because that is where the population arithmetic landed, not because the
line means anything. Redrawing the whole map to fix one county is not an
option: every other county is fine, and a fresh search would move all of them.

So this fixes the county in place. Everything outside it is frozen, which
makes the problem small enough to attack directly: a county is 1,502 census
blocks at the median against 175,199 statewide, so what is a search over the
whole state is close to an enumeration over one county.

It runs in two passes, because precincts and blocks fail in opposite ways.
A precinct is ~1,258 people, so a precinct pass finds a clean shape but cannot
land the population precisely -- moving one precinct moves fourteen times the
whole map's spread. A block is ~24, so a block pass can hold any population
target but, started cold, spends itself on 1,778 micro-decisions and comes back
worse than the coarse answer sitting inside its own search space. So the coarse
pass is run first and handed to the fine one, which trims the same shape back
into budget a few blocks at a time.

On the county this was written for that is the difference between 42% shorter
at the cost of tripling the map's population spread, and 59% shorter at no cost
to it at all.

Two things make the result trustworthy rather than merely tidier.

Population is conserved. Each district's total is checked against the same
window the map was drawn to, so smoothing the line cannot quietly unbalance
the plan. Where a smoother line does cost population spread, that cost is
reported instead of taken silently.

Contiguity is checked against the whole district, not the piece inside the
county. If a district reaches this county in two separate pieces -- the county
is the bridge between them -- then cutting the wrong block severs the district
somewhere else entirely. Each outside piece becomes its own anchor, and a
district is only accepted if all of its anchors stay joined to it.

    python resplit_county.py --plan plan.csv --county Muscatine --datadir files
"""

import argparse
import csv
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from iowa_redistrict import Iowa, Plan, measure, rollup_to_precincts  # noqa: E402


def load_plan(path, ia):
    """Read a `unit,district,population` plan onto this Iowa's indexing.

    Plans are written at whatever unit drew them. Reading a precinct plan onto
    a block Iowa is the ordinary case here, not an edge case: the map is drawn
    from precincts and the county is redrawn from blocks, so each block starts
    on its precinct's district.
    """
    # Plans name their first column after whatever drew them -- county,
    # precinct, block -- so take the first column rather than guessing from a
    # list that will not keep up.
    by_name = {}
    with open(path, newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        try:
            dcol = header.index("district")
        except ValueError:
            raise SystemExit(f"{path} has no 'district' column: {header}")
        for row in reader:
            if row:
                by_name[row[0]] = int(row[dcol]) - 1

    asg, missing = [0] * ia.n, []
    for u in range(ia.n):
        if ia.names[u] in by_name:
            asg[u] = by_name[ia.names[u]]
        elif ia.parent is not None and ia.parent[u] in by_name:
            asg[u] = by_name[ia.parent[u]]      # block inherits its precinct
        else:
            missing.append(ia.names[u])
    if missing:
        raise SystemExit(
            f"{len(missing)} unit(s) in the {ia.unit} table are not in {path}, "
            f"first few: {missing[:3]}")
    return asg


def outside_anchors(ia, asg, inside, districts):
    """One anchor per connected piece of each district's territory outside the county.

    Contracting a district's whole outside into a single node would assert the
    pieces are joined when the county may be the only thing joining them. That
    is exactly the case where a careless re-split severs a district a hundred
    miles away, so the pieces are kept apart and each has to stay attached.
    """
    inside_set = set(inside)
    anchors = []
    for d in districts:
        territory = [u for u in range(ia.n) if asg[u] == d and u not in inside_set]
        for piece in ia.components(territory):
            anchors.append((d, piece))
    return anchors


def build_local(ia, inside, anchors):
    """Adjacency over the county's units plus one node per anchor.

    Connectivity of a district is then a question about a graph of a few
    thousand nodes rather than 175,199, which is what makes it cheap enough to
    ask after every candidate move.
    """
    index = {u: i for i, u in enumerate(inside)}
    n_local = len(inside) + len(anchors)
    adj = [set() for _ in range(n_local)]

    for u in inside:
        i = index[u]
        for v in ia.adj[u]:
            j = index.get(v)
            if j is not None:
                adj[i].add(j)

    anchor_of = {}
    for a, (d, piece) in enumerate(anchors):
        node = len(inside) + a
        anchor_of[node] = d
        for u in piece:
            for v in ia.adj[u]:
                j = index.get(v)
                if j is not None:
                    adj[node].add(j)
                    adj[j].add(node)
    return index, [frozenset(s) for s in adj], anchor_of


def connected(adj, members):
    """Is this set of local nodes one piece?"""
    if not members:
        return True
    members = set(members)
    start = next(iter(members))
    seen, stack = {start}, [start]
    while stack:
        u = stack.pop()
        for v in adj[u]:
            if v in members and v not in seen:
                seen.add(v)
                stack.append(v)
    return len(seen) == len(members)


def cut_km(ia, asg, edges):
    """Boundary length this county contributes, in km.

    Every edge with the county on at least one side and different districts
    either side. Edges out to the rest of the state count too: a line that is
    smooth inside the county but ragged along its border is not smooth.
    """
    return sum(km for u, v, km in edges if asg[u] != asg[v])


def precincts_cut(ia, asg, inside):
    """How many precincts this county's assignment divides.

    Zero for a precinct-drawn map by construction. Redrawing from blocks can
    introduce cuts, and Iowa redraws precincts to fit districts afterwards
    rather than the reverse, so this is a cost to report and weigh, not a rule
    to enforce. It is still worth minimising: a boundary that follows precinct
    lines is one the precinct-resolution map can draw exactly.
    """
    if ia.parent is None:
        return 0
    seen = {}
    for u in inside:
        seen.setdefault(ia.parent[u], set()).add(asg[u])
    return sum(1 for ds in seen.values() if len(ds) > 1)


def grow_region(ia, inside_set, seeds, target_pop, allowed, jitter=0.0, rng=None):
    """Grow a region from `seeds` up to `target_pop`, hugging what it has.

    Single-unit flips cannot fix a staircase: unpicking one costs boundary
    before it saves any, so a greedy pass sits still while looking converged.
    The way out is to stop editing the old shape and build a new one. At each
    step this absorbs the unit sharing the most border with the region so far,
    which is the cheapest one to take, so the region stays bunched.

    The seed is the whole strip of units touching the district's own territory
    outside the county, never a single one. Growing from one block leaves the
    rest of that strip on the other side, and every edge along it turns into
    boundary -- which is why the first attempt at this scored worse than the
    staircase it was replacing.
    """
    rng = rng or random.Random(0)
    region = set(seeds)
    pop = sum(ia.pop[u] for u in region)
    border = {}
    for u in region:
        for v in ia.adj[u]:
            if v in allowed and v not in region:
                border[v] = border.get(v, 0.0) + ia.blen[(u, v)]

    while pop < target_pop and border:
        # Most shared border first; on a tie the smaller unit, which overshoots
        # the population target by less. Jitter lets repeated runs explore
        # different shapes instead of returning the same one.
        def key(c):
            noise = rng.uniform(0, jitter) if jitter else 0.0
            return (border[c] + noise, -ia.pop[c])
        u = max(border, key=key)
        del border[u]
        region.add(u)
        pop += ia.pop[u]
        for v in ia.adj[u]:
            if v in allowed and v not in region:
                border[v] = border.get(v, 0.0) + ia.blen[(u, v)]
    return region, pop


def grow_multi(ia, inside, seeds_by_district, targets, jitter=0.0, rng=None):
    """Grow every district's share at once, each from its own border.

    Growing one district and leaving the remainder to the other does not work:
    the remainder comes out in pieces, and on this county every such candidate
    was 42% shorter than the staircase and had to be thrown away for
    disconnecting the district it was supposed to help. Growing them together
    keeps each share attached to the territory it belongs to from the first
    step, so both stay in one piece.

    Whichever district is furthest short of its population moves next, so the
    two fronts meet where the people run out rather than at a fixed line.
    """
    rng = rng or random.Random(0)
    claimed, pop, border = {}, {}, {}
    for d, seeds in seeds_by_district.items():
        pop[d] = 0
        border[d] = {}
        for u in seeds:
            if u not in claimed:
                claimed[u] = d
                pop[d] += ia.pop[u]

    inside_set = set(inside)
    for u, d in claimed.items():
        for v in ia.adj[u]:
            if v in inside_set and v not in claimed:
                border[d][v] = border[d].get(v, 0.0) + ia.blen[(u, v)]

    remaining = len(inside) - len(claimed)
    while remaining > 0:
        # The district furthest short of its target, measured as a fraction so
        # a small share and a large one are compared fairly.
        live = [d for d in border if border[d]]
        if not live:
            break
        d = min(live, key=lambda d: pop[d] / targets[d] if targets[d] else 1.0)
        cand = border[d]
        def key(c):
            noise = rng.uniform(0, jitter) if jitter else 0.0
            return (cand[c] + noise, -ia.pop[c])
        u = max(cand, key=key)
        del cand[u]
        if u in claimed:
            continue
        claimed[u] = d
        pop[d] += ia.pop[u]
        remaining -= 1
        for v in ia.adj[u]:
            if v in inside_set and v not in claimed:
                border[d][v] = border[d].get(v, 0.0) + ia.blen[(u, v)]

    # Anything unreachable keeps whatever it had.
    return claimed


def seeded_attempts(ia, asg, inside, districts, totals, max_range, rng, tries=16):
    """Candidate re-splits built by regrowing the county from the districts' own borders."""
    inside_set = set(inside)
    targets = {d: sum(ia.pop[u] for u in inside if asg[u] == d) for d in districts}
    seeds_by_district = {}
    for d in districts:
        strip = [u for u in inside
                 if any(v not in inside_set and asg[v] == d for v in ia.adj[u])]
        if not strip:
            # Wholly inside the county: there is no border with itself to seed
            # from, so start at the most buried unit it currently holds and let
            # it grow outwards from there.
            own = [u for u in inside if asg[u] == d]
            if not own:
                continue
            strip = [max(own, key=lambda u: sum(
                1 for v in ia.adj[u] if v in inside_set and asg[v] == d))]
        seeds_by_district[d] = strip
    if len(seeds_by_district) < 2:
        return []

    out = []
    for attempt in range(tries):
        claimed = grow_multi(ia, inside, seeds_by_district, targets,
                             jitter=0.0 if attempt == 0 else 0.4, rng=rng)
        state = list(asg)
        for u in inside:
            if u in claimed:
                state[u] = claimed[u]
        trial = list(totals)
        for d in districts:
            got = sum(ia.pop[u] for u in inside if state[u] == d)
            trial[d] += got - targets[d]
        if max(trial) - min(trial) > max_range:
            continue
        out.append((state, trial))
    return out


def resplit(ia, asg, k, county, *, max_range, precinct_penalty=0.0,
            seconds=30.0, seed=1, verbose=True, extra_starts=()):
    """Redraw `county`'s internal boundary. Returns (assignment, report)."""
    inside = [u for u in range(ia.n) if ia.county[u] == county]
    if not inside:
        raise SystemExit(f"no {ia.unit} in county {county!r}")

    districts = sorted({asg[u] for u in inside})
    report = {
        "county": county, "unit": ia.unit, "units": len(inside),
        "districts": [d + 1 for d in districts],
        "population": sum(ia.pop[u] for u in inside),
    }
    if len(districts) < 2:
        report["status"] = "not split"
        return list(asg), report

    # Every edge this county touches, counted once.
    inside_set = set(inside)
    edges = []
    for u in inside:
        for v in ia.adj[u]:
            if v not in inside_set or u < v:
                edges.append((u, v, ia.blen[(u, v)]))

    anchors = outside_anchors(ia, asg, inside, districts)
    index, adj, anchor_of = build_local(ia, inside, anchors)
    anchors_by_district = {}
    for node, d in anchor_of.items():
        anchors_by_district.setdefault(d, []).append(node)

    # A district with no anchor lives entirely inside this county, which is
    # ordinary in a big one: at k=100 fifteen of the sixteen districts touching
    # Polk are wholly within it. Such a district has nothing outside to stay
    # attached to, so connectedness is simply a question about its own units,
    # which is what an empty anchor list already means below.
    interior = [d for d in districts if d not in anchors_by_district]
    report["interior_districts"] = [d + 1 for d in interior]

    # District totals across the whole state. Only the county's share can
    # move, so the rest is a constant the window is measured against.
    totals = [0] * k
    for u in range(ia.n):
        totals[asg[u]] += ia.pop[u]
    ideal = ia.total / k

    def range_of(t):
        return max(t) - min(t)

    def contiguous(state, changed):
        for d in changed:
            members = [index[u] for u in inside if state[u] == d]
            members += anchors_by_district.get(d, [])
            if not connected(adj, members):
                return False
        return True

    # Precinct membership per district, kept up to date so the penalty does not
    # need a pass over the county every time a single unit is considered.
    # Rebuilt for each candidate: the counters describe whatever assignment is
    # being polished, not the one the county started with.
    pmix = {}

    def rebuild_pmix(state):
        pmix.clear()
        if ia.parent is None:
            return
        for u in inside:
            m = pmix.setdefault(ia.parent[u], {})
            m[state[u]] = m.get(state[u], 0) + 1

    def cuts_now():
        return sum(1 for m in pmix.values() if len(m) > 1)

    def apply_pmix(u, d_old, d_new):
        if ia.parent is None:
            return
        m = pmix[ia.parent[u]]
        m[d_old] -= 1
        if m[d_old] == 0:
            del m[d_old]
        m[d_new] = m.get(d_new, 0) + 1

    def delta(state, u, d_new):
        """Change in objective from moving `u`, without rescoring the county.

        Polk is 8,475 blocks and 25,000 edges; rescoring per candidate move
        made the search too slow to finish a sweep, so only the edges at `u`
        and the precinct `u` belongs to are touched.
        """
        d_old = state[u]
        change = 0.0
        for v in ia.adj[u]:
            km = ia.blen[(u, v)]
            was = state[v] != d_old
            now = state[v] != d_new
            if v == u:
                continue
            change += (km if now else 0.0) - (km if was else 0.0)
        if precinct_penalty and ia.parent is not None:
            m = pmix[ia.parent[u]]
            before = len(m) > 1
            after_m = dict(m)
            after_m[d_old] -= 1
            if after_m[d_old] == 0:
                del after_m[d_old]
            after_m[d_new] = after_m.get(d_new, 0) + 1
            change += precinct_penalty * ((len(after_m) > 1) - before)
        return change

    def score(state):
        return cut_km(ia, state, edges) + precinct_penalty * precincts_cut(ia, state, inside)

    best = list(asg)
    best_totals = list(totals)
    base_score = score(asg)
    base_cut = cut_km(ia, asg, edges)
    base_cuts = precincts_cut(ia, asg, inside)
    base_range = range_of(totals)
    best_score = base_score

    report.update({
        "before": {"cut_km": round(base_cut, 2), "precincts_cut": base_cuts,
                   "range": base_range},
    })
    if verbose:
        print(f"{county}: {len(inside)} {ia.unit} across districts "
              f"{report['districts']}, boundary {base_cut:,.1f} km")
        if ia.parent is not None:
            print(f"  precincts divided: {base_cuts}")

    rng = random.Random(seed)
    deadline = time.time() + seconds
    sweeps = 0

    def trim(state, cur_totals, stop_at):
        """Move population from the largest district to the smallest.

        This is what the fine pass is for. A precinct is ~1,258 people, so the
        coarse pass cannot land inside a window narrower than that and comes
        back with a good shape and a range it is not allowed to keep. A block
        is ~24, so the same shape can be walked back into budget by moving a
        handful of them along the boundary -- taking the cheapest edge each
        time, so the shape survives the trimming.
        """
        while range_of(cur_totals) > max_range and time.time() < stop_at:
            hi = max(districts, key=lambda d: cur_totals[d])
            lo = min(districts, key=lambda d: cur_totals[d])
            best = None
            for u in inside:
                if state[u] != hi or ia.pop[u] == 0:
                    continue
                if not any(state[v] == lo for v in ia.adj[u]):
                    continue
                trial_totals = list(cur_totals)
                trial_totals[hi] -= ia.pop[u]
                trial_totals[lo] += ia.pop[u]
                if range_of(trial_totals) >= range_of(cur_totals):
                    continue
                cost = delta(state, u, lo)
                if best is not None and cost >= best[0]:
                    continue
                state[u] = lo
                if contiguous(state, (hi, lo)):
                    best = (cost, u, trial_totals)
                state[u] = hi
            if best is None:
                break
            _, u, trial_totals = best
            apply_pmix(u, hi, lo)
            state[u] = lo
            cur_totals[:] = trial_totals
        return range_of(cur_totals) <= max_range

    def polish(state, cur_totals, stop_at):
        """Single-unit moves until nothing improves. Mutates state and totals.

        This cleans up a grown region's edge; it cannot restructure one, which
        is why the growth above exists.
        """
        done = 0
        cur = score(state)
        while time.time() < stop_at:
            frontier = [u for u in inside
                        if any(state[v] != state[u] for v in ia.adj[u])]
            rng.shuffle(frontier)
            improved = False
            for u in frontier:
                if time.time() >= stop_at:
                    break
                here = state[u]
                for d in {state[v] for v in ia.adj[u] if state[v] != here}:
                    if d not in districts:
                        continue
                    trial_totals = list(cur_totals)
                    trial_totals[here] -= ia.pop[u]
                    trial_totals[d] += ia.pop[u]
                    if range_of(trial_totals) > max_range:
                        continue
                    change = delta(state, u, d)
                    if change >= -1e-9:
                        continue
                    state[u] = d
                    if not contiguous(state, (here, d)):
                        state[u] = here
                        continue
                    apply_pmix(u, here, d)
                    cur += change
                    cur_totals[:] = trial_totals
                    improved = True
                    break
            done += 1
            if not improved:
                break
        return done

    # Start from the current split and from a set of freshly grown ones, and
    # polish each. The current split is kept in the running because a grown
    # region is not always better -- if the existing boundary is already the
    # sensible one, this has to be able to say so and leave it alone.
    starts = [(list(asg), list(totals))]
    # Any coarser solution is a legal fine-grained one, since a precinct is a
    # union of blocks. Handing it over means the block pass can only improve on
    # it, rather than rediscovering it among 1,778 micro-decisions -- which it
    # did not: left to itself it cut nine precincts and finished behind a
    # search over twenty-eight.
    for candidate in extra_starts:
        t = list(totals)
        for d in districts:
            was = sum(ia.pop[u] for u in inside if asg[u] == d)
            now = sum(ia.pop[u] for u in inside if candidate[u] == d)
            t[d] += now - was
        starts.append((list(candidate), t))
    starts += seeded_attempts(ia, asg, inside, districts, totals, max_range, rng)
    starts = [(s, t) for s, t in starts if contiguous(s, districts)]
    if verbose and len(starts) > 1:
        print(f"  polishing {len(starts)} candidate split(s)")

    per_start = max(1.0, seconds / max(1, len(starts)))
    for start_state, start_totals in starts:
        if time.time() >= deadline:
            break
        state, cur_totals = list(start_state), list(start_totals)
        rebuild_pmix(state)
        cur_score = score(state)
        if range_of(cur_totals) <= max_range and cur_score < best_score:
            best_score, best, best_totals = cur_score, list(state), list(cur_totals)
        stop_at = min(deadline, time.time() + per_start)
        if range_of(cur_totals) > max_range and not trim(state, cur_totals, stop_at):
            continue                      # could not be brought into budget
        sweeps += polish(state, cur_totals, stop_at)
        final = score(state)
        if range_of(cur_totals) <= max_range and final < best_score:
            best_score, best, best_totals = final, list(state), list(cur_totals)

    after_cut = cut_km(ia, best, edges)
    after_cuts = precincts_cut(ia, best, inside)
    report.update({
        "status": "ok",
        "sweeps": sweeps,
        "after": {"cut_km": round(after_cut, 2), "precincts_cut": after_cuts,
                  "range": range_of(best_totals)},
        "improvement_km": round(base_cut - after_cut, 2),
        "improvement_pct": round(100 * (base_cut - after_cut) / base_cut, 1) if base_cut else 0.0,
        "moved_units": sum(1 for u in inside if best[u] != asg[u]),
        "range_cost": range_of(best_totals) - base_range,
    })
    if verbose:
        print(f"  boundary {base_cut:,.1f} km -> {after_cut:,.1f} km "
              f"({report['improvement_pct']:+.1f}%), "
              f"{report['moved_units']} {ia.unit} moved")
        if ia.parent is not None:
            print(f"  precincts divided: {base_cuts} -> {after_cuts}")
        print(f"  overall range: {base_range:,} -> {range_of(best_totals):,} people")
    return best, report


def coarse_seed(datadir, ia_blocks, asg_blocks, county, k, max_range, seconds, seed):
    """Solve the county at precinct precision, then express it in blocks.

    Two passes rather than one because they fail differently. Precincts are
    ~1,258 people, so the coarse pass finds a clean shape but cannot land the
    population precisely -- moving one precinct moves more people than the
    whole map's spread. Blocks are ~24, so the fine pass can trim the same
    shape back to the tight window. Neither does both alone.

    The starting point is rolled up from the block assignment rather than read
    from the plan file, because a block-drawn plan is keyed by block and has no
    precinct rows to read.
    """
    ia_p = Iowa(datadir, unit="precincts")
    tally = {}
    for u in range(ia_blocks.n):
        tally.setdefault(ia_blocks.parent[u], {})
        m = tally[ia_blocks.parent[u]]
        m[asg_blocks[u]] = m.get(asg_blocks[u], 0) + ia_blocks.pop[u]

    asg_p = []
    for i in range(ia_p.n):
        m = tally.get(ia_p.names[i])
        if not m:
            return None, {"status": f"precinct {ia_p.names[i]!r} has no blocks"}
        asg_p.append(max(m, key=m.get))

    new_p, rep = resplit(ia_p, asg_p, k, county, max_range=max_range,
                         seconds=seconds, seed=seed, verbose=False)
    if rep.get("status") != "ok":
        return None, rep
    district_of = {ia_p.names[u]: new_p[u] for u in range(ia_p.n)}
    seeded = [district_of.get(ia_blocks.parent[u]) for u in range(ia_blocks.n)]
    if any(d is None for d in seeded):
        return None, {"status": "a block has no precinct in the coarse plan"}
    # Only the county is taken from the coarse answer. Elsewhere the rollup
    # would overwrite a block plan with its own majority vote, quietly undoing
    # detail the map already has.
    return [seeded[u] if ia_blocks.county[u] == county else asg_blocks[u]
            for u in range(ia_blocks.n)], rep


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", required=True, help="a finished plan CSV")
    ap.add_argument("--county", required=True, help="which county to redraw")
    ap.add_argument("--datadir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--unit", default="blocks", choices=["blocks", "precincts"],
                    help="what to redraw the county out of (default blocks)")
    ap.add_argument("--max-range", type=int, default=None,
                    help="largest allowed spread between district populations "
                         "(default: the statutory 1%% of ideal)")
    ap.add_argument("--precinct-penalty", type=float, default=0.0,
                    help="km of boundary a divided precinct is worth avoiding; "
                         "raise it to keep the precinct map drawable")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=None, help="where to write the new plan")
    ap.add_argument("--metrics-out", default=None,
                    help="write the re-measured plan metrics here")
    ap.add_argument("--rollup-out", default=None,
                    help="write the precinct rollup of a block plan here, "
                         "which is what the map draws")
    ap.add_argument("--no-coarse-seed", action="store_true",
                    help="do not seed a block run with the precinct answer")
    ap.add_argument("--coarse-range", type=int, default=None,
                    help="range the coarse precinct pass may use; the block "
                         "pass trims back to --max-range afterwards")
    ap.add_argument("--sweep", action="store_true",
                    help="report the trade between a smoother boundary and "
                         "population spread instead of picking one point on it")
    args = ap.parse_args(argv)

    ia = Iowa(args.datadir, unit=args.unit)
    asg = load_plan(args.plan, ia)
    k = max(asg) + 1
    ideal = ia.total / k
    max_range = args.max_range if args.max_range is not None else int(0.01 * ideal)

    print(f"{ia.unit}: {ia.n:,} units, k={k}, ideal {ideal:,.0f}, "
          f"range ceiling {max_range:,}")

    # A block run starts from the precinct answer as well as from scratch. It
    # is free to ignore it, and it is a legal block assignment by construction.
    extra = []
    if ia.unit == "blocks" and not args.no_coarse_seed:
        seeded, rep = coarse_seed(args.datadir, ia, asg, args.county, k,
                                  args.coarse_range or max_range,
                                  max(5.0, args.seconds / 3), args.seed)
        if seeded is not None:
            extra.append(seeded)
            print(f"  coarse pass (precincts): {rep['before']['cut_km']:,.1f} km "
                  f"-> {rep['after']['cut_km']:,.1f} km, handed to the block pass")

    if args.sweep:
        # A smoother line is bought with population spread, and how much of
        # that is worth paying is not the program's call. Show the curve.
        totals = [0] * k
        for u in range(ia.n):
            totals[asg[u]] += ia.pop[u]
        now = max(totals) - min(totals)
        ceiling = int(0.01 * ideal)
        bounds = sorted({now, now * 2, now * 4, max(now * 10, 500), 1000,
                         ceiling // 2, ceiling})
        print(f"\ncurrent range {now:,} people, statutory ceiling {ceiling:,}\n")
        print(f"  {'range allowed':>14}  {'boundary':>10}  {'better':>7}  "
              f"{'range after':>12}  {'precincts cut':>13}")
        for b in bounds:
            if b < now:
                continue
            _, rep = resplit(ia, asg, k, args.county, max_range=b,
                             precinct_penalty=args.precinct_penalty,
                             seconds=args.seconds, seed=args.seed, verbose=False)
            if rep.get("status") != "ok":
                print(f"  {b:>14,}  {rep['status']}")
                continue
            print(f"  {b:>14,}  {rep['after']['cut_km']:>7,.1f} km  "
                  f"{rep['improvement_pct']:>6.1f}%  {rep['after']['range']:>12,}  "
                  f"{rep['after']['precincts_cut']:>13}")
        return 0
    new, report = resplit(ia, asg, k, args.county,
                          extra_starts=extra,
                          max_range=max_range,
                          precinct_penalty=args.precinct_penalty,
                          seconds=args.seconds, seed=args.seed)

    if report.get("status") != "ok":
        print(f"  {report['status']}")
        return 1

    # The plan changed, so everything measured about it has to be measured
    # again. Leaving the old numbers beside a new map is worse than showing
    # none: the panel would report a range the map no longer has.
    if args.metrics_out or args.rollup_out:
        plan_obj = Plan(ia, new, k)
        st = measure(ia, plan_obj)
        st["resplit"] = {kk: report[kk] for kk in
                         ("county", "before", "after", "improvement_km",
                          "improvement_pct", "moved_units")
                         if kk in report}
        if ia.unit == "blocks" and ia.parent:
            tally = {}
            for c in range(ia.n):
                per = tally.setdefault(ia.parent[c], {})
                per[new[c] + 1] = per.get(new[c] + 1, 0) + ia.pop[c]
            st["split_precincts"] = sum(1 for v in tally.values() if len(v) > 1)
            st["precincts_total"] = len(tally)
            if args.rollup_out:
                pia = Iowa(args.datadir, unit="precincts")
                roll = rollup_to_precincts(pia, tally)
                with open(args.rollup_out, "w") as fh:
                    fh.write("precinct,district,population\n")
                    for i, name in enumerate(pia.names):
                        v = tally.get(name, {})
                        fh.write(f"{name},{roll[i]},{sum(v.values())}\n")
                print(f"wrote {args.rollup_out}")
        if args.metrics_out:
            import json as _json
            _json.dump(st, open(args.metrics_out, "w"), indent=2)
            print(f"wrote {args.metrics_out}")

    out = args.out or args.plan.replace(".csv", f"_resplit_{args.county}.csv")
    with open(out, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([ia.unit[:-1] if ia.unit.endswith("s") else ia.unit,
                    "district", "population"])
        for u in range(ia.n):
            w.writerow([ia.names[u], new[u] + 1, ia.pop[u]])
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
