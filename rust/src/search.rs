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
    let boundary = boundary_units(g, plan);
    if boundary.is_empty() {
        return;
    }
    let mut best_asg = plan.asg.clone();
    let mut best_score = plan.score(lo, hi, split_weight);
    let mut cur = best_score;

    for it in 0..iters {
        // Temperature falls to zero, so late moves are pure descent.
        let temp = ((iters - it) as i64 * 4000) / iters.max(1) as i64;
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
        let s = plan.score(lo, hi, split_weight);
        let delta = s - cur;
        let accept = delta <= 0 || (temp > 0 && (rng.below(temp as usize + 1) as i64) > delta);
        if accept {
            cur = s;
            if s < best_score {
                best_score = s;
                best_asg.copy_from_slice(&plan.asg);
            }
        } else {
            plan.move_unit(g, u, from);
        }
    }

    if plan.score(lo, hi, split_weight) > best_score {
        let restored = Plan::new(g, best_asg, plan.k);
        *plan = restored;
    }
}
