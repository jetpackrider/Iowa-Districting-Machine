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

## The two moves

`refine` moves one unit at a time to whichever adjacent district improves the
objective, and stops when nothing does. Fast, and enough to tidy a seam.

`transfer_chunk` moves a whole run of blocks from one district to a neighbour
in a single judged step. This exists because a census block averages eighteen
people, so a district ten thousand short needs hundreds of coordinated moves
to be fixed and every intermediate state is worse than the last. Neither a
hill-climber nor an annealer will walk that path. Making the transfer one move
means it is judged on where it lands rather than on its first step, which took
a plan from 33 districts outside the window to 25.

The chunk grows through already-divided counties before reaching into whole
ones. Taking whatever was nearest instead cost eleven extra county splits to
close the same gap.

## Tuning

`--split-weight` is the dial, in the same units as the leading term
(1,000,000,000 per district outside the window). So a weight of 500,000,000
says one district brought inside the window is worth two counties divided.
Measured from the same start (25 splits, 33 outside), 16 attempts each:

    weight          splits   outside
    2,000,000,000       25        32
    1,000,000,000       29        28
      500,000,000       29        28
      200,000,000       39        25

Monotonic, which is what makes it usable: pick the point on the curve you want
rather than hoping one setting suits everyone.
