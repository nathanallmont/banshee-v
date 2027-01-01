"""banshee-v lite: the C++ that decides when to stay quiet, and how far to trust a known path."""

import re
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

import pytest

from banshee_v.marker import MARK

ROOT = Path(__file__).resolve().parent.parent


def compiler() -> list[str]:
    found = shutil.which("c++")
    if found:
        return [found]
    if find_spec("ziglang"):
        return [sys.executable, "-m", "ziglang", "c++"]
    pytest.skip("no C++ compiler")


NAMES = ["coverage", "path_trust", "switches", "double_flash", "menu", "heard"]


@pytest.mark.parametrize("name", NAMES)
def test_lite(name: str, tmp_path: Path) -> None:
    program = tmp_path / f"{name}.exe"
    source = ROOT / "tests" / f"test_lite_{name}.cpp"
    flags = ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-I", str(ROOT / "lite" / "src")]
    build = [*compiler(), *flags, str(source), "-o", str(program)]
    subprocess.run(build, check=True)  # noqa: S603
    done = subprocess.run([str(program)], capture_output=True, text=True)  # noqa: S603
    assert done.returncode == 0, done.stdout


def test_the_board_and_the_pi_use_the_same_tag() -> None:
    text = (ROOT / "lite" / "src" / "Mark.h").read_text("utf-8")
    found = re.search(r"kMark = (0x[0-9A-Fa-f]+);", text)
    assert found and int(found[1], 16) == MARK
