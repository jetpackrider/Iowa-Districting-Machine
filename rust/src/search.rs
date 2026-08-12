//! Boundary search: repeatedly move a boundary unit to a neighbouring
//! district when that improves the objective.
//!
//! This is the piece that could not be done in Python. Each pass considers
//! every boundary unit against every adjacent district — on 175,199 blocks
//! that is millions of trial moves, and Python managed roughly one pass per
//! seventeen minutes. Here a pass is well under a second, so the search can
//! run to convergence from many different starts and keep the best.

use crate::graph::Graph;
use crate::plan::Plan;

/// Cheap deterministic PRNG. Threads must not share state, and this is
/// small enough to keep per-worker.
pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Rng {
        Rng(seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407) | 1)
    }
    #[inline]
    pub fn next_u64(&mut self) -> u64 {
        let mut x = self.0;
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        self.0 = x;
        x
    }
    #[inline]
    pub fn below(&mut self, n: usize) -> usize {
        (self.next_u64() % n as u64) as usize
    }
}

/// Units with a neighbour in another district.
fn boundary_units(g: &Graph, plan: &Plan) -> Vec<u32> {
    let mut out = Vec::new();
    for u in 0..g.n {
        let d = plan.asg[u];
        if g.neighbours(u).iter().any(|&v| plan.asg[v as usize] != d) {
            out.push(u as u32);
        }
    }
    out
}

/// Hill-climb on the boundary until no single move improves the score.
///
/// Returns the number of moves applied. `split_weight` sets what a divided
/// county is worth against a person of population deviation.
pub fn refine(
    g: &Graph,
    plan: &mut Plan,
    lo: i64,
    hi: i64,
    split_weight: i64,
    max_passes: usize,
    rng: &mut Rng,
) -> usize {
    let mut applied = 0usize;
    // Recomputing the boundary means touching all 175,199 units, so it is
    // done once and then maintained: a move can only add units next to the
    // one that moved, and stale entries are skipped when they come up.
    let mut boundary = boundary_units(g, plan);
    let mut newly: Vec<u32> = Vec::new();
    for _ in 0..max_passes {
        // Shuffle so repeated runs from the same plan explore different
        // orders; the objective has plateaus and the order decides which
        // side of one you come down on.
        for i in (1..boundary.len()).rev() {
            let j = rng.below(i + 1);
            boundary.swap(i, j);
        }

        let mut moved_this_pass = 0usize;
        for &ub in &boundary {
            let u = ub as usize;
            let from = plan.asg[u];
            if plan.dp[from as usize] - g.pop[u] <= 0 {
                continue;
            }
            let before = plan.score(lo, hi, split_weight);

            let mut best_to = from;
            let mut best_score = before;
            let mut seen_targets = [u16::MAX; 8];
            let mut n_seen = 0usize;

            for &vb in g.neighbours(u) {
                let to = plan.asg[vb as usize];
                if to == from {
                    continue;
                }
                if seen_targets[..n_seen].contains(&to) {
                    continue;
                }
                if n_seen < seen_targets.len() {
                    seen_targets[n_seen] = to;
                    n_seen += 1;
                }
                plan.move_unit(g, u, to);
                let s = plan.score(lo, hi, split_weight);
                plan.move_unit(g, u, from);
                if s < best_score {
                    best_score = s;
                    best_to = to;
                }
            }

            if best_to != from && plan.move_keeps_connected(g, u) {
                plan.move_unit(g, u, best_to);
                applied += 1;
                moved_this_pass += 1;
                // Neighbours of a moved unit may have just become boundary.
                for &vb in g.neighbours(u) {
                    if !newly.contains(&vb) {
                        newly.push(vb);
                    }
                }
            }
        }
        if moved_this_pass == 0 {
            break;
        }
        for vb in newly.drain(..) {
            let v = vb as usize;
            let d = plan.asg[v];
            if g.neighbours(v).iter().any(|&w| plan.asg[w as usize] != d)
                && !boundary.contains(&vb)
            {
                boundary.push(vb);
            }
        }
    }
    applied
}

/// Move a whole chunk of population from one district to a neighbour.
///
/// Single-unit moves cannot fix a district ten thousand people short: a census
/// block averages eighteen people, so closing that gap needs hundreds of
/// coordinated moves, and every intermediate state is worse than the last.
/// A hill-climber will not walk that path and an annealer will not stumble
/// down it either. This makes the whole transfer one move, so it is judged on
/// where it lands rather than on its first step.
///
/// Returns true if a transfer was made and kept.
pub fn transfer_chunk(
    g: &Graph,
    plan: &mut Plan,
    lo: i64,
    hi: i64,
    split_weight: i64,
    rng: &mut Rng,
) -> bool {
    let k = plan.k;
    // The neediest district, and how many people it wants.
    let mut worst = 0usize;
    let mut worst_gap = 0i64;
    for d in 0..k {
        let gap = lo - plan.dp[d];
        if gap > worst_gap {
            worst_gap = gap;
            worst = d;
        }
    }
    if worst_gap <= 0 {
        return false;
    }
    let want = worst_gap + (hi - lo) / 2;

    // Donors: neighbouring districts with people to spare.
    let mut donors: Vec<u16> = Vec::new();
    for u in 0..g.n {
        if plan.asg[u] as usize != worst {
            continue;
        }
        for &vb in g.neighbours(u) {
            let d = plan.asg[vb as usize];
            if d as usize != worst && plan.dp[d as usize] - lo > 0 && !donors.contains(&d) {
                donors.push(d);
            }
        }
    }
    if donors.is_empty() {
        return false;
    }
    let donor = donors[rng.below(donors.len())];
    let spare = plan.dp[donor as usize] - lo;
    let take = want.min(spare);
    if take <= 0 {
        return false;
    }

    let before = plan.score_parts(lo, hi, split_weight);
    let saved: Vec<u16> = plan.asg.clone();

    // Grow into the donor from the shared border, preferring units whose
    // county is already divided so the transfer costs no new split.
    let mut frontier: Vec<u32> = Vec::new();
    for u in 0..g.n {
        if plan.asg[u] as usize == worst {
            for &vb in g.neighbours(u) {
                if plan.asg[vb as usize] == donor {
                    frontier.push(vb);
                }
            }
        }
    }
    if frontier.is_empty() {
        return false;
    }

    // Grow through counties that are already divided before reaching into
    // whole ones. Taking whatever is nearest instead cost eleven extra
    // county splits to close the same population gap — the chunk wanders
    // across county lines that a slightly longer path would have respected.
    let mut split_now = vec![false; g.n_counties];
    {
        let mut seen_d: Vec<Vec<u16>> = vec![Vec::new(); g.n_counties];
        for u in 0..g.n {
            let cy = g.county[u] as usize;
            let d = plan.asg[u];
            if !seen_d[cy].contains(&d) {
                seen_d[cy].push(d);
            }
        }
        for cy in 0..g.n_counties {
            split_now[cy] = seen_d[cy].len() > 1;
        }
    }
    let cheap = |u: usize| split_now[g.county[u] as usize];

    let mut seen: Vec<bool> = vec![false; g.n];
    for &f in &frontier {
        seen[f as usize] = true;
    }
    // Two queues: already-split counties first, whole counties only once the
    // cheap ones are exhausted.
    let mut cheap_q: Vec<u32> = frontier.iter().copied().filter(|&f| cheap(f as usize)).collect();
    let mut dear_q: Vec<u32> = frontier.iter().copied().filter(|&f| !cheap(f as usize)).collect();
    let mut moved = 0i64;
    let mut ci = 0usize;
    let mut di = 0usize;
    while moved < take {
        let ub = if ci < cheap_q.len() {
            let x = cheap_q[ci];
            ci += 1;
            x
        } else if di < dear_q.len() {
            let x = dear_q[di];
            di += 1;
            x
        } else {
            break;
        };
        let u = ub as usize;
        if plan.asg[u] != donor {
            continue;
        }
        if plan.dp[donor as usize] - g.pop[u] < lo {
            break;
        }
        plan.move_unit(g, u, worst as u16);
        moved += g.pop[u];
        for &vb in g.neighbours(u) {
            let v = vb as usize;
            if plan.asg[v] == donor && !seen[v] {
                seen[v] = true;
                if cheap(v) {
                    cheap_q.push(vb);
                } else {
                    dear_q.push(vb);
                }
            }
        }
    }

    if moved == 0 {
        return false;
    }
    let after = plan.score_parts(lo, hi, split_weight);
    if after <= before {
        true
    } else {
        *plan = Plan::new(g, saved, k);
        false
    }
}

/// Accept a worsening move now and then, so the search can leave a local
/// optimum. Population legality is never traded away: a move that makes the
/// deviation worse is only ever accepted while the map is already illegal.
pub fn anneal(
    g: &Graph,
    plan: &mut Plan,
    lo: i64,
    hi: i64,
    split_weight: i64,
    iters: usize,
    rng: &mut Rng,
) {
    let mut boundary = boundary_units(g, plan);
    if boundary.is_empty() {
        return;
    }
    let mut best_asg = plan.asg.clone();
    let mut best = plan.score_parts(lo, hi, split_weight);
    let mut cur = best;

    for it in 0..iters {
        // Temperature falls to zero, so late moves are pure descent. It is
        // in the units of the secondary term, which is what it governs.
        let temp = ((iters - it) as i64 * 30_000) / iters.max(1) as i64;
        let u = boundary[rng.below(boundary.len())] as usize;
        let from = plan.asg[u];
        if plan.dp[from as usize] - g.pop[u] <= 0 {
            continue;
        }
        let nbrs = g.neighbours(u);
        let pick = nbrs[rng.below(nbrs.len())] as usize;
        let to = plan.asg[pick];
        if to == from || !plan.move_keeps_connected(g, u) {
            continue;
        }

        plan.move_unit(g, u, to);
        let cand = plan.score_parts(lo, hi, split_weight);

        // Never let the map get less legal; wander freely at equal legality.
        let accept = if cand.0 < cur.0 {
            true
        } else if cand.0 > cur.0 {
            false
        } else {
            let delta = cand.1 - cur.1;
            delta <= 0 || (temp > 0 && (rng.below(temp as usize + 1) as i64) > delta)
        };

        if accept {
            cur = cand;
            if cand < best {
                best = cand;
                best_asg.copy_from_slice(&plan.asg);
            }
            // Moving a unit can make its neighbours boundary units.
            for &vb in g.neighbours(u) {
                let v = vb as usize;
                let d = plan.asg[v];
                if g.neighbours(v).iter().any(|&w| plan.asg[w as usize] != d)
                    && !boundary.contains(&vb)
                {
                    boundary.push(vb);
                }
            }
        } else {
            plan.move_unit(g, u, from);
        }
    }

    if plan.score_parts(lo, hi, split_weight) > best {
        *plan = Plan::new(g, best_asg, plan.k);
    }
}
