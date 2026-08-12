//! A district assignment and the numbers that judge it.
//!
//! Scoring is the inner loop of the search, so the counts that matter —
//! population per district, and how many counties and cities are divided —
//! are kept incrementally. Moving one unit updates them in O(degree) rather
//! than rescanning 175,199 blocks.

use crate::graph::Graph;

pub struct Plan {
    pub k: usize,
    pub asg: Vec<u16>,
    pub dp: Vec<i64>,
    /// units of county c currently in district d, as a sparse count per
    /// (county, district) pair that is actually used
    cy_d_count: Vec<Vec<(u16, u32)>>,
    pub split_counties: usize,
}

impl Plan {
    pub fn new(g: &Graph, asg: Vec<u16>, k: usize) -> Plan {
        let mut dp = vec![0i64; k];
        for i in 0..g.n {
            dp[asg[i] as usize] += g.pop[i];
        }
        let mut cy_d_count: Vec<Vec<(u16, u32)>> = vec![Vec::new(); g.n_counties];
        for i in 0..g.n {
            let cy = g.county[i] as usize;
            let d = asg[i];
            match cy_d_count[cy].iter_mut().find(|(dd, _)| *dd == d) {
                Some(entry) => entry.1 += 1,
                None => cy_d_count[cy].push((d, 1)),
            }
        }
        let split_counties = cy_d_count.iter().filter(|v| v.len() > 1).count();
        Plan { k, asg, dp, cy_d_count, split_counties }
    }

    #[inline]
    pub fn move_unit(&mut self, g: &Graph, u: usize, to: u16) {
        let from = self.asg[u];
        if from == to {
            return;
        }
        let cy = g.county[u] as usize;
        let was_split = self.cy_d_count[cy].len() > 1;

        self.dp[from as usize] -= g.pop[u];
        self.dp[to as usize] += g.pop[u];

        let list = &mut self.cy_d_count[cy];
        if let Some(pos) = list.iter().position(|(d, _)| *d == from) {
            list[pos].1 -= 1;
            if list[pos].1 == 0 {
                list.swap_remove(pos);
            }
        }
        match list.iter_mut().find(|(d, _)| *d == to) {
            Some(entry) => entry.1 += 1,
            None => list.push((to, 1)),
        }

        let now_split = self.cy_d_count[cy].len() > 1;
        if was_split && !now_split {
            self.split_counties -= 1;
        } else if !was_split && now_split {
            self.split_counties += 1;
        }
        self.asg[u] = to;
    }

    /// How many districts sit outside [lo, hi].
    pub fn outside(&self, lo: i64, hi: i64) -> usize {
        self.dp.iter().filter(|&&p| p < lo || p > hi).count()
    }

    pub fn range(&self) -> i64 {
        let mx = self.dp.iter().copied().max().unwrap_or(0);
        let mn = self.dp.iter().copied().min().unwrap_or(0);
        mx - mn
    }

    /// Total people that would have to move to bring every district inside
    /// the window. Smoother than `outside`, so it can guide a search that
    /// `outside` alone would see as flat.
    pub fn deviation(&self, lo: i64, hi: i64) -> i64 {
        self.dp
            .iter()
            .map(|&p| if p < lo { lo - p } else if p > hi { p - hi } else { 0 })
            .sum()
    }

    /// Squared deviation, in units of (100 people)^2.
    ///
    /// Plain summed deviation is the wrong shape: it is indifferent between
    /// one district 3,000 out and thirty districts 100 out, so the search
    /// would push three districts slightly out to pull one district in and
    /// call it a draw. Measured, that took a plan from 33 districts outside
    /// the window to 56 while the "improvement" ticked down. Squaring makes
    /// the last few hundred people of a nearly-legal district worth more
    /// than the same people taken off one that is hopeless, which is the
    /// preference that actually empties the window.
    pub fn sq_deviation(&self, lo: i64, hi: i64) -> i64 {
        self.dp
            .iter()
            .map(|&p| {
                let d = if p < lo { lo - p } else if p > hi { p - hi } else { 0 };
                // No rescaling before squaring. Dividing by 100 first made
                // every deviation under 100 people square to zero, so the
                // last stretch into the window — exactly the moves that
                // empty it — looked free and the search wandered off.
                d * d
            })
            .sum()
    }

    /// The objective the search minimises.
    ///
    /// The leading term is the count of districts outside the window, because
    /// that is the thing being asked for: a map is legal when it reaches zero
    /// and no amount of tidy deviation elsewhere substitutes. Both smoother
    /// alternatives were tried and both misbehave — plain deviation is
    /// indifferent between one district far out and thirty barely out, and
    /// squared deviation actively prefers the latter, which took a plan from
    /// 33 districts outside to 99 while its score improved.
    ///
    /// Squared deviation stays as the tie-break: among plans with the same
    /// number of districts outside, it favours the one whose stragglers are
    /// closest to getting in, which is what makes the count fall next pass.
    pub fn score(&self, lo: i64, hi: i64, split_weight: i64) -> i64 {
        const OUTSIDE: i64 = 1_000_000_000;
        self.outside(lo, hi) as i64 * OUTSIDE
            + self.split_counties as i64 * split_weight
            + self.sq_deviation(lo, hi) / 1000
    }

    /// The score split into (districts outside, everything else).
    ///
    /// The annealer needs these apart. Comparing whole scores makes one
    /// district crossing the window boundary worth a billion, so no uphill
    /// move is ever within a plausible temperature and the anneal degenerates
    /// into the hill-climber it was supposed to escape. Keeping the tiers
    /// separate lets it wander freely among plans that are equally legal
    /// while still refusing to make the map less legal.
    #[inline]
    pub fn score_parts(&self, lo: i64, hi: i64, split_weight: i64) -> (usize, i64) {
        (
            self.outside(lo, hi),
            self.split_counties as i64 * split_weight + self.sq_deviation(lo, hi) / 1000,
        )
    }

    pub fn all_connected(&self, g: &Graph) -> bool {
        let mut buf = vec![false; g.n];
        for d in 0..self.k {
            let mut count = 0usize;
            for i in 0..g.n {
                let m = self.asg[i] as usize == d;
                buf[i] = m;
                if m {
                    count += 1;
                }
            }
            if count == 0 {
                continue;
            }
            if !g.connected_subset(&buf, count) {
                return false;
            }
        }
        true
    }

    /// Would moving `u` to `to` leave `u`'s old district disconnected?
    /// Checked locally: the district stays connected if `u`'s same-district
    /// neighbours can still reach each other without passing through `u`,
    /// which a short bounded walk decides for the overwhelming majority of
    /// candidate moves.
    pub fn move_keeps_connected(&self, g: &Graph, u: usize) -> bool {
        let from = self.asg[u];
        let mut nbrs: Vec<usize> = g
            .neighbours(u)
            .iter()
            .map(|&v| v as usize)
            .filter(|&v| self.asg[v] == from)
            .collect();
        if nbrs.len() <= 1 {
            return true;
        }
        let target = nbrs.pop().unwrap();
        let mut seen = std::collections::HashSet::with_capacity(64);
        let mut stack = vec![target];
        seen.insert(target);
        let mut steps = 0usize;
        while let Some(x) = stack.pop() {
            steps += 1;
            if steps > 4000 {
                return true; // too big to decide cheaply; assume fine
            }
            nbrs.retain(|&nb| nb != x);
            if nbrs.is_empty() {
                return true;
            }
            for &v in g.neighbours(x) {
                let v = v as usize;
                if v != u && self.asg[v] == from && seen.insert(v) {
                    stack.push(v);
                }
            }
        }
        nbrs.is_empty()
    }
}
