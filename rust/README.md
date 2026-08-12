# iowa_search — parallel plan search

The boundary search, in Rust, run across all cores.

Python remains the reference implementation and always works; this is a pure
accelerator. `files/rust_bridge.py` uses it when the binary is present and
falls back to Python when it is not.

## Why this part

The search considers every boundary unit against every adjacent district. On
175,199 census blocks that is millions of trial moves per pass. In Python one
pass took roughly seventeen minutes, so the search could never run to
convergence, let alone from many different starting points. Here a pass is
about a tenth of a second, and eight cores run different attempts at once.

## Build

    cd rust && cargo build --release

Rust installs the same way the launchers already install Python and Node —
`brew install rust` on macOS, `winget install Rustlang.Rust.MSVC` on Windows.

## Design notes

Adjacency is CSR (one offsets array, one targets array) rather than a list of
lists, so walking a unit's neighbours is a contiguous slice.

`Plan` keeps population per district and the divided-county count
incrementally: moving one unit updates them in O(degree) instead of rescanning
every block.

The objective leads with the count of districts outside the population window,
because that is the thing being asked for. Two smoother objectives were tried
first and both misbehave: plain summed deviation is indifferent between one
district far outside and thirty barely outside, and squared deviation actively
prefers the latter — it took a plan from 33 districts outside to 99 while its
own score improved. Squared deviation survives as the tie-break, ranking plans
that have the same number outside by how close the stragglers are.
