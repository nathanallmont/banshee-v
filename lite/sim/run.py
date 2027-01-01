"""Build the simulated mesh, then compare MeshCore as it is with MeshCore plus banshee-v's savings.

    pip install ziglang            # a C++ compiler, if the computer has none
    python lite/sim/run.py         # about three minutes

The first run downloads MeshCore's source, at the version below, into build/lite.
"""

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path

MESHCORE = "https://github.com/meshcore-dev/MeshCore.git"
COMMIT = "0ec908371c9e3e6c9244edff323990cfcf794a88"
HERE = Path(__file__).resolve().parent
BUILD = HERE.parent.parent / "build" / "lite"
CORE = ["Dispatcher", "Identity", "Mesh", "Packet", "Utils"]
HELPERS = ["BaseChatMesh", "AdvertDataHelpers", "TxtDataHelpers", "StaticPoolPacketManager"]

OURS = "--share 1 --people 1"
SETS = {
    "compare": {
        "MeshCore as it is": "",
        "Our repeaters": "--share 1",
        "Our companions": "--people 1",
        "A quarter ours": "--share 0.25 --people 0.25",
        "All ours": OURS,
    },
    "gains": {
        "MeshCore as it is": "",
        "Quiet repeater": f"{OURS} --gains quiet",
        "Channel check": f"{OURS} --gains channel",
        "Known path": f"{OURS} --gains path",
        "All three": OURS,
    },
}


def compiler(language: str) -> list[str]:
    if find_spec("ziglang"):
        return [sys.executable, "-m", "ziglang", "c++" if language == "c++" else "cc"]
    found = shutil.which("c++" if language == "c++" else "cc")
    if not found:
        sys.exit("No C++ compiler found. Try: pip install ziglang")
    return [found]


def fetch() -> Path:
    given = os.environ.get("LITE_MESHCORE")
    if given:
        return Path(given)
    source = BUILD / "MeshCore"
    if not (source / "src" / "Mesh.cpp").exists():
        source.mkdir(parents=True, exist_ok=True)
        for args in (
            ["init", "-q"],
            ["fetch", "-q", "--depth", "1", MESHCORE, COMMIT],
            ["checkout", "-q", "FETCH_HEAD"],
        ):
            subprocess.run(["git", *args], cwd=source, check=True)  # noqa: S603, S607
    return source


def build() -> Path:
    source = fetch()
    BUILD.mkdir(parents=True, exist_ok=True)
    keys = source / "lib" / "ed25519"
    includes = ["-I", HERE / "shim", "-I", HERE.parent / "src", "-I", source / "src", "-I", keys]
    defines = ["-DMAX_GROUP_CHANNELS=1", "-DMAX_CONTACTS=64"]
    jobs: list[tuple[Path, str, list[str]]] = [
        (f, "cc", []) for f in sorted(keys.glob("*.c")) if f.stem != "seed"
    ]
    jobs += [(source / "src" / f"{n}.cpp", "c++", ["-std=c++17"]) for n in CORE]
    jobs += [(source / "src" / "helpers" / f"{n}.cpp", "c++", ["-std=c++17"]) for n in HELPERS]
    jobs += [(HERE / "sim.cpp", "c++", ["-std=c++17"])]

    def compile_one(job: tuple[Path, str, list[str]]) -> Path:
        file, language, extra = job
        out = BUILD / f"{file.stem}.o"
        command = [*compiler(language), *extra, "-O2", "-w", *defines, *includes, "-c", file]
        subprocess.run([*map(str, command), "-o", str(out)], check=True)  # noqa: S603
        return out

    with ThreadPoolExecutor(workers()) as pool:
        objects = list(pool.map(compile_one, jobs))
    program = BUILD / ("sim.exe" if os.name == "nt" else "sim")
    link = [*compiler("c++"), *map(str, objects), "-o", str(program)]
    subprocess.run(link, check=True)  # noqa: S603
    return program


def workers() -> int:
    return max(1, (os.cpu_count() or 2) - 2)


def spread(values: list[float]) -> float:
    """Half the width of the range the true average is 95% likely to be in."""
    if len(values) < 2:
        return math.inf
    return 2 * statistics.stdev(values) / math.sqrt(len(values))


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare MeshCore with MeshCore plus our savings.")
    parser.add_argument("--set", choices=SETS, default="compare")
    parser.add_argument("--first", type=int, default=101, help="first random layout")
    parser.add_argument("--count", type=int, default=30, help="random layouts of each kind")
    parser.add_argument("--layouts", default="town,chain,mix")
    parser.add_argument("--extra", default="--rate 60 --minutes 90", help="for the simulation")
    args = parser.parse_args()
    program = build()
    variants = SETS[args.set]
    seeds = range(args.first, args.first + args.count)
    layouts = args.layouts.split(",")
    jobs = [(where, name, seed) for where in layouts for name in variants for seed in seeds]

    def run(job: tuple[str, str, int]) -> dict[str, float]:
        where, name, seed = job
        options = f"--layout {where} --seed {seed} {args.extra} {variants[name]}".split()
        command = [str(program), *options]
        done = subprocess.run(command, capture_output=True, text=True, check=True)  # noqa: S603
        result: dict[str, float] = json.loads(done.stdout)
        return result

    with ThreadPoolExecutor(workers()) as pool:
        results = dict(zip(jobs, pool.map(run, jobs), strict=True))

    def share(r: dict[str, float]) -> float:
        wanted = r["channel_wanted"] + r["direct_sent"]
        return 100 * (r["channel_got"] + r["direct_got"]) / wanted if wanted else 100.0

    print("| Layout | Nodes | Airtime | Change | Delivered | Change | Confirmed |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for where in layouts:
        stock = [results[where, next(iter(variants)), s] for s in seeds]
        for name in variants:
            ours = [results[where, name, s] for s in seeds]
            pairs = list(zip(ours, stock, strict=True))
            air = [100 * o["airtime_s"] / s["airtime_s"] - 100 for o, s in pairs]
            got = [share(o) - share(s) for o, s in pairs]
            confirmed = 100 * sum(o["direct_confirmed"] for o in ours)
            print(
                f"| {where} | {name} | {statistics.mean(o['airtime_s'] for o in ours):.0f} s "
                f"| {statistics.mean(air):+.0f}% +/- {spread(air):.0f} "
                f"| {statistics.mean(map(share, ours)):.1f}% "
                f"| {statistics.mean(got):+.1f} +/- {spread(got):.1f} "
                f"| {confirmed / sum(o['direct_sent'] for o in ours):.0f}% |"
            )


if __name__ == "__main__":
    main()
