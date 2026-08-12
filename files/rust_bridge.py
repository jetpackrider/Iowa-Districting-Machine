"""Hand the search off to the Rust binary, if one has been built.

The Python solver stays the reference implementation and always works. This
module is a pure accelerator: it exports the graph and a starting plan as
JSON, runs `iowa_search`, and reads the answer back. If Rust is not installed
or the binary is missing, `available()` returns False and the caller carries
on in Python.

Why Rust for this and not the rest: the boundary search considers every
boundary unit against every adjacent district, which on 175,199 blocks is
millions of trial moves per pass. In Python one pass took about seventeen
minutes, so the search could never run to convergence, let alone from many
starting points. In Rust a pass is well under a second and all eight cores
run different attempts at once.
"""

import json
import os
import shutil
import subprocess
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_RUST_DIR = os.path.join(os.path.dirname(_HERE), "rust")
_BINARY = os.path.join(_RUST_DIR, "target", "release", "iowa_search")


def binary_path():
    """The built searcher, or None."""
    if os.path.exists(_BINARY) and os.access(_BINARY, os.X_OK):
        return _BINARY
    return None


def available():
    return binary_path() is not None


def can_build():
    """Is a Rust toolchain present, so we could build the searcher?"""
    return shutil.which("cargo") is not None


def build(verbose=True):
    """Compile the searcher. Returns True on success."""
    if not can_build():
        return False
    if verbose:
        print("building the Rust searcher (first run only)...")
    try:
        subprocess.run(
            ["cargo", "build", "--release"],
            cwd=_RUST_DIR, check=True,
            stdout=subprocess.DEVNULL if not verbose else None,
        )
    except (subprocess.CalledProcessError, OSError):
        return False
    return available()


def export_graph(ia, path):
    """Write the unit graph in the flat form the Rust side reads.

    Adjacency goes out as CSR — one offsets array and one targets array —
    rather than a list of lists, so the neighbour walk in the hot loop is a
    contiguous slice.
    """
    county_ids, county_names = {}, []
    for cy in ia.county:
        if cy not in county_ids:
            county_ids[cy] = len(county_names)
            county_names.append(cy)

    city_ids = {}
    city_col = []
    for ct in ia.city:
        if not ct:
            city_col.append(-1)
            continue
        if ct not in city_ids:
            city_ids[ct] = len(city_ids)
        city_col.append(city_ids[ct])

    offsets, targets = [0], []
    for u in range(ia.n):
        targets.extend(int(v) for v in ia.adj[u])
        offsets.append(len(targets))

    with open(path, "w") as fh:
        json.dump({
            "pop": [int(p) for p in ia.pop],
            "county": [county_ids[cy] for cy in ia.county],
            "city": city_col,
            "adj_offsets": offsets,
            "adj_targets": targets,
            "county_names": county_names,
            "x": [float(v) for v in ia.x],
            "y": [float(v) for v in ia.y],
        }, fh)


def search(ia, starts, k, lo, hi, attempts=64, split_weight=300,
           anneal_iters=200_000, verbose=True):
    """Run the parallel search. Returns (assignment, info) or (None, reason).

    `starts` is a list of assignments to seed from; the workers perturb and
    descend from them independently and the best result is returned.
    """
    exe = binary_path()
    if exe is None:
        return None, "rust searcher not built"

    tmp = tempfile.mkdtemp(prefix="iowa_rust_")
    try:
        gpath = os.path.join(tmp, "graph.json")
        spath = os.path.join(tmp, "starts.json")
        opath = os.path.join(tmp, "best.json")
        export_graph(ia, gpath)
        with open(spath, "w") as fh:
            json.dump([[int(d) for d in s] for s in starts], fh)

        cmd = [exe, "--graph", gpath, "--start", spath, "--out", opath,
               "--k", str(k), "--lo", str(int(lo)), "--hi", str(int(hi)),
               "--attempts", str(attempts),
               "--split-weight", str(split_weight),
               "--anneal-iters", str(anneal_iters)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if verbose and proc.stderr:
            for line in proc.stderr.strip().splitlines():
                print(f"  {line}")
        if proc.returncode != 0:
            return None, f"searcher failed: {proc.stderr.strip()[:200]}"

        with open(opath) as fh:
            result = json.load(fh)
        return result["assignment"], result
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)
