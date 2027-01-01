"""banshee-v lite: the C++ that decides when a repeater may stay quiet."""

import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def compiler() -> list[str]:
    found = shutil.which("c++")
    if found:
        return [found]
    if find_spec("ziglang"):
        return [sys.executable, "-m", "ziglang", "c++"]
    pytest.skip("no C++ compiler")


def test_coverage(tmp_path: Path) -> None:
    program = tmp_path / "coverage.exe"
    source = ROOT / "tests" / "test_lite_coverage.cpp"
    flags = ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "lite" / "src")]
    build = [*compiler(), *flags, str(source), "-o", str(program)]
    subprocess.run(build, check=True)  # noqa: S603
    done = subprocess.run([str(program)], capture_output=True, text=True)  # noqa: S603
    assert done.returncode == 0, done.stdout
