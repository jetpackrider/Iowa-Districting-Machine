//! The unit graph, loaded once and shared read-only by every worker.
//!
//! Mirrors the `Iowa` class on the Python side: blocks (or precincts, or
//! counties) with population, the county and city each sits in, and rook
//! adjacency. Nothing here knows what a district is.

use serde::Deserialize;

#[derive(Deserialize)]
struct RawGraph {
    pop: Vec<i64>,
    county: Vec<u32>,
    city: Vec<i32>,
    adj_offsets: Vec<u32>,
    adj_targets: Vec<u32>,
    county_names: Vec<String>,
    x: Vec<f64>,
    y: Vec<f64>,
}

pub struct Graph {
    pub n: usize,
    pub pop: Vec<i64>,
    pub total: i64,
    /// County index per unit. Interned to u32 so the hot loops compare ints.
    pub county: Vec<u32>,
    /// City index per unit, -1 outside any incorporated place.
    pub city: Vec<i32>,
    /// CSR adjacency: neighbours of `u` are `adj_targets[adj_offsets[u]..adj_offsets[u+1]]`.
    /// Flat arrays rather than Vec<Vec<_>> so a neighbour walk is one
    /// cache-friendly slice instead of a pointer chase per unit.
    pub adj_offsets: Vec<u32>,
    pub adj_targets: Vec<u32>,
    pub county_names: Vec<String>,
    pub n_counties: usize,
    pub x: Vec<f64>,
    pub y: Vec<f64>,
    /// Population per county, precomputed.
    pub county_pop: Vec<i64>,
}

impl Graph {
    pub fn load(path: &str) -> std::io::Result<Graph> {
        let text = std::fs::read_to_string(path)?;
        let raw: RawGraph = serde_json::from_str(&text)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        let n = raw.pop.len();
        let total = raw.pop.iter().sum();
        let n_counties = raw.county_names.len();
        let mut county_pop = vec![0i64; n_counties];
        for i in 0..n {
            county_pop[raw.county[i] as usize] += raw.pop[i];
        }
        Ok(Graph {
            n,
            pop: raw.pop,
            total,
            county: raw.county,
            city: raw.city,
            adj_offsets: raw.adj_offsets,
            adj_targets: raw.adj_targets,
            county_names: raw.county_names,
            n_counties,
            x: raw.x,
            y: raw.y,
            county_pop,
        })
    }

    #[inline]
    pub fn neighbours(&self, u: usize) -> &[u32] {
        let lo = self.adj_offsets[u] as usize;
        let hi = self.adj_offsets[u + 1] as usize;
        &self.adj_targets[lo..hi]
    }

    /// Is `members` (given as a membership predicate) connected?
    pub fn connected_subset(&self, members: &[bool], count: usize) -> bool {
        if count == 0 {
            return false;
        }
        let start = match members.iter().position(|&m| m) {
            Some(s) => s,
            None => return false,
        };
        let mut seen = vec![false; self.n];
        let mut stack = Vec::with_capacity(count);
        seen[start] = true;
        stack.push(start);
        let mut found = 1usize;
        while let Some(u) = stack.pop() {
            for &v in self.neighbours(u) {
                let v = v as usize;
                if members[v] && !seen[v] {
                    seen[v] = true;
                    found += 1;
                    stack.push(v);
                }
            }
        }
        found == count
    }
}
