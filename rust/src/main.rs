//! Parallel search over district plans.
//!
//! Reads a graph and one or more starting assignments, runs many independent
//! anneal+refine attempts across all cores, and writes back the best plan it
//! found. Python does the data preparation and the reporting; this does the
//! part that needed to be fast.
//!
//!   iowa_search --graph g.json --start s.json --out best.json \
//!               --k 100 --lo 31744 --hi 32063 [--attempts 64] [--split-weight 300]

mod graph;
mod plan;
mod search;

use graph::Graph;
use plan::Plan;
use rayon::prelude::*;
use search::{anneal, refine, transfer_chunk, Rng};

fn arg(name: &str) -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1).cloned())
}

fn main() -> std::io::Result<()> {
    let graph_path = arg("--graph").expect("--graph required");
    let start_path = arg("--start").expect("--start required");
    let out_path = arg("--out").expect("--out required");
    let k: usize = arg("--k").expect("--k required").parse().unwrap();
    let lo: i64 = arg("--lo").expect("--lo required").parse().unwrap();
    let hi: i64 = arg("--hi").expect("--hi required").parse().unwrap();
    let attempts: usize = arg("--attempts").unwrap_or_else(|| "64".into()).parse().unwrap();
    let split_weight: i64 = arg("--split-weight").unwrap_or_else(|| "300".into()).parse().unwrap();
    let anneal_iters: usize =
        arg("--anneal-iters").unwrap_or_else(|| "200000".into()).parse().unwrap();

    let g = Graph::load(&graph_path)?;
    let start_text = std::fs::read_to_string(&start_path)?;
    let starts: Vec<Vec<u16>> = serde_json::from_str(&start_text)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;

    eprintln!(
        "graph: {} units, {} counties, total {}",
        g.n, g.n_counties, g.total
    );
    eprintln!(
        "search: {} attempts over {} start(s), window [{}, {}], split weight {}",
        attempts,
        starts.len(),
        lo,
        hi,
        split_weight
    );

    let t0 = std::time::Instant::now();

    let results: Vec<(i64, usize, usize, i64, Vec<u16>)> = (0..attempts)
        .into_par_iter()
        .map(|a| {
            let mut rng = Rng::new(0x9E3779B97F4A7C15 ^ (a as u64 + 1));
            let start = &starts[a % starts.len()];
            let mut p = Plan::new(&g, start.clone(), k);

            // Every attempt after the first perturbs before descending, so
            // the parallelism explores rather than repeating one answer.
            if a > 0 {
                anneal(&g, &mut p, lo, hi, split_weight, anneal_iters, &mut rng);
            }
            // Alternate: shift a whole chunk into the neediest district, then
            // let single moves tidy the seam it left. Chunk transfers close
            // the ten-thousand-person gaps that single moves cannot reach;
            // refine cleans up after each one.
            for _ in 0..60 {
                if !transfer_chunk(&g, &mut p, lo, hi, split_weight, &mut rng) {
                    break;
                }
                refine(&g, &mut p, lo, hi, split_weight, 3, &mut rng);
            }
            refine(&g, &mut p, lo, hi, split_weight, 40, &mut rng);

            let score = p.score(lo, hi, split_weight);
            (score, p.outside(lo, hi), p.split_counties, p.range(), p.asg.clone())
        })
        .collect();

    let best = results
        .iter()
        .min_by_key(|(s, _, _, _, _)| *s)
        .expect("no results");

    let elapsed = t0.elapsed().as_secs_f64();
    eprintln!(
        "best: {} outside window, {} counties split, range {}  [{:.1}s, {:.0} attempts/s]",
        best.1,
        best.2,
        best.3,
        elapsed,
        attempts as f64 / elapsed
    );

    // Report the spread so the caller can see whether more attempts would help.
    let mut outs: Vec<usize> = results.iter().map(|r| r.1).collect();
    outs.sort_unstable();
    eprintln!(
        "spread of 'outside window' across attempts: best {}, median {}, worst {}",
        outs[0],
        outs[outs.len() / 2],
        outs[outs.len() - 1]
    );

    let payload = serde_json::json!({
        "assignment": best.4,
        "outside": best.1,
        "split_counties": best.2,
        "range": best.3,
        "attempts": attempts,
        "seconds": elapsed,
    });
    std::fs::write(&out_path, serde_json::to_string(&payload).unwrap())?;
    Ok(())
}
