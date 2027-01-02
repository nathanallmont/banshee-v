"""Item 42, AC11: makes the folder High Charity serves as Bot Studio, and proves it first.

    python online/studio_build.py <folder>            the files, with SHA256SUMS.txt
    python online/studio_build.py <folder> --page     and a plain page to try them on

Needs Node. It fetches Pyodide once, at the version and checksum below, and refuses any other
file. Nothing is written unless random bots get the same answers in both Pythons (AC3).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "online")]

import same  # noqa: E402

from banshee_v.bot_templates import TEMPLATES  # noqa: E402
from banshee_v.web.studio_page import studio_body  # noqa: E402

PYODIDE = "314.0.8"
PYODIDE_SHA512 = (
    "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
)
PYODIDE_URL = f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz"
SERVED = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "pyodide-lock.json")
CACHE = ROOT / "build" / "online"
ENGINE = ("__init__", "bot_blocks", "bot_engine", "bot_file", "bot_try", "classes")
STATIC = ("harbour-ink.css", "app.css", "studio.css", "studio.js")
OWN = ("studio-online.css", "studio-online.js", "studio-worker.js", "NOTICES.txt")
BOTS, SEED = 600, 42


def pyodide() -> Path:
    """The pinned Pyodide, fetched once."""
    path = CACHE / f"pyodide-{PYODIDE}.tgz"
    if not path.exists():
        with urllib.request.urlopen(PYODIDE_URL, timeout=60) as answer:
            found = answer.read()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(found)
    check_pyodide(path.read_bytes())
    return path


def check_pyodide(data: bytes) -> None:
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != PYODIDE_SHA512:
        raise SystemExit(f"Pyodide {PYODIDE} does not match its checksum: nothing was made.")


def unpack(archive: Path, to: Path) -> None:
    to.mkdir()
    with tarfile.open(archive) as tar:
        for name in (*SERVED, "python_stdlib.zip"):
            held = tar.extractfile(f"package/{name}")
            assert held is not None  # noqa: S101 - its checksum matched.
            (to / name).write_bytes(held.read())


def source(to: Path) -> None:
    with zipfile.ZipFile(to, "w") as made:
        for name in ENGINE:
            made.write(ROOT / "src" / "banshee_v" / f"{name}.py", f"banshee_v/{name}.py")
        made.write(ROOT / "online" / "studio_host.py", "studio_host.py")


def prove(work: Path) -> None:
    """Compile, then play the same bots here and in Pyodide, on both sides of a clock change."""
    now = time.time()
    starts = [now, now + 182 * 86_400]
    text = same.cases(SEED, BOTS)
    (work / "cases.json").write_text(text, encoding="utf-8")
    (work / "starts.json").write_text(json.dumps(starts), encoding="utf-8")
    node = shutil.which("node")
    if node is None:
        raise SystemExit("Node is needed to make this.")
    subprocess.run([node, str(ROOT / "online" / "compile.mjs"), str(work)], check=True)  # noqa: S603
    here = [json.loads(asyncio.run(same.play(text, start))) for start in starts]
    there = json.loads((work / "browser.json").read_text(encoding="utf-8"))
    compare(here, there)


def compare(here: list[list[str]], there: list[list[str]]) -> None:
    if here != there:
        wrong = [
            n
            for mine, theirs in zip(here, there, strict=True)
            for n, pair in enumerate(zip(mine, theirs, strict=True))
            if pair[0] != pair[1]
        ]
        raise SystemExit(f"{len(wrong)} bots answered differently, first bot {wrong[0]}: stopped.")


def body(version: str) -> str:
    """The studio, and the scripts that run it, to put inside a page."""
    scripts = "".join(
        f'<script src="{name}?v={version}" defer></script>'
        for name in ("page.js", "studio-online.js", "studio.js")
    )
    return studio_body("") + scripts + "\n"


def styles(version: str) -> str:
    names = [name for name in (*STATIC, *OWN) if name.endswith(".css")]
    return "".join(f'<link rel="stylesheet" href="{name}?v={version}">' for name in names)


def write(work: Path, to: Path, page: bool) -> str:
    """The folder, whole; its version is a fingerprint of all that is in it."""
    static = ROOT / "src" / "banshee_v" / "web" / "static"
    files = {name: (static / name).read_bytes() for name in STATIC}
    files |= {name: (ROOT / "online" / name).read_bytes() for name in OWN}
    files |= {f"fonts/{f.name}": f.read_bytes() for f in (static / "fonts").iterdir()}
    files |= {name: (work / name).read_bytes() for name in ("engine.zip", "python.zip")}
    home = f"pyodide-{PYODIDE}"
    files |= {f"{home}/{name}": (work / "pyodide" / name).read_bytes() for name in SERVED}
    made = hashlib.sha256()
    for name in sorted(files):
        made.update(name.encode() + hashlib.sha256(files[name]).digest())
    version = made.hexdigest()[:12]
    about = {"version": version, "pyodide": PYODIDE, "templates": TEMPLATES}
    about |= {"node_name": "", "channels": [], "people": []}
    files["page.js"] = f"window.BOT_STUDIO_PAGE = {json.dumps(about)};\n".encode()
    files["body.html"] = body(version).encode()
    if page:
        files["index.html"] = (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>Bot Studio</title>'
            f'{styles(version)}</head><body><main class="wide">{body(version)}</main></body></html>'
        ).encode()
    sums = [f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in sorted(files.items())]
    files["SHA256SUMS.txt"] = ("\n".join(sums) + "\n").encode()
    for name, data in files.items():
        (to / name).parent.mkdir(parents=True, exist_ok=True)
        (to / name).write_bytes(data)
    return version


def main() -> None:
    asked = argparse.ArgumentParser(description="Make Bot Studio for a website.")
    asked.add_argument("folder", type=Path)
    asked.add_argument("--page", action="store_true", help="add a plain page to try it on")
    args = asked.parse_args()
    if args.folder.exists() and any(args.folder.iterdir()):
        raise SystemExit(f"{args.folder} is not empty: choose a new folder.")
    archive = pyodide()
    with tempfile.TemporaryDirectory() as held:
        work = Path(held)
        unpack(archive, work / "pyodide")
        source(work / "source.zip")
        prove(work)
        version = write(work, args.folder, args.page)
    size = sum(f.stat().st_size for f in args.folder.rglob("*") if f.is_file())
    print(f"Bot Studio {version}: {BOTS} bots the same in both, {size / 1e6:.1f} MB.")


if __name__ == "__main__":
    main()
