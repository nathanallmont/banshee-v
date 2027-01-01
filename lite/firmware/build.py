"""Build banshee-v lite's companion for a board, ready to put on it.

    pip install platformio
    python lite/firmware/build.py

The first run downloads MeshCore's source and the board's build tools into build/lite. Set
PLATFORMIO_CORE_DIR to keep the tools somewhere else. Nothing is sent to a board.
"""

import argparse
import os
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

LITE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(LITE / "sim"))
import run  # noqa: E402

# What to ask the build tool for, and each file it makes with the name we give it.
ESP32 = ("mergebin", {"firmware.bin": "update.bin", "firmware-merged.bin": "first-install.bin"})
NRF52 = ("create_uf2", {"firmware.uf2": "install.uf2"})
BOARDS = {
    "heltec-t114": ("Heltec_t114", NRF52),
    "heltec-v3": ("Heltec_v3", ESP32),
    "heltec-v4": ("heltec_v4", ESP32),
    "heltec-v4-tft": ("heltec_v4_tft", ESP32),
    "rak4631": ("RAK_4631", NRF52),
    "t-echo": ("LilyGo_T-Echo", NRF52),
    "t1000-e": ("t1000e", NRF52),
    "wio-tracker-l1": ("WioTrackerL1", NRF52),
}
VERSION = "v1.19.0-lite"
TAGGED = "_ZN17AdvertDataBuilder8encodeToEPh"  # Every advert is built here: see src/Mark.h.
SCAN = "_ZN15RadioLibWrapper18performChannelScanEv"  # See companion/ChannelScan.h.


def settings(board: str) -> str:
    base = f"env:{BOARDS[board][0]}_companion_radio_ble"
    return f"""[env:lite_companion]
extends = {base}
build_flags =
  ${{{base}.build_flags}}
  -D FIRMWARE_VERSION='"{VERSION}"'
  -Wl,--wrap={TAGGED}
  -Wl,--wrap={SCAN}
build_src_filter = ${{{base}.build_src_filter}}
  -<../examples/companion_radio/main.cpp>
  +<../examples/lite_companion/*.cpp>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", choices=BOARDS, default="heltec-v4")
    args = parser.parse_args()
    if not find_spec("platformio"):
        sys.exit("PlatformIO is not installed. Try: pip install platformio")

    source = run.fetch()
    ours = source / "examples" / "lite_companion"
    shutil.copytree(LITE / "firmware" / "companion", ours, dirs_exist_ok=True)
    shutil.copytree(LITE / "src", ours / "src", dirs_exist_ok=True)
    (source / "platformio.local.ini").write_text(settings(args.board), "utf-8")

    env = {"PLATFORMIO_CORE_DIR": str(run.BUILD / "tools"), **os.environ}
    env["PLATFORMIO_SETTING_ENABLE_TELEMETRY"] = "no"
    target, files = BOARDS[args.board][1]
    command = [sys.executable, "-m", "platformio", "run", "-e", "lite_companion", "-t", target]
    subprocess.run(command, cwd=source, env=env, check=True)  # noqa: S603

    built = source / ".pio" / "build" / "lite_companion"
    out = run.BUILD / "firmware"
    out.mkdir(parents=True, exist_ok=True)
    for made, name in files.items():
        file = out / f"banshee-v-lite-companion-{args.board}-{name}"
        shutil.copyfile(built / made, file)
        print(f"{file} ({file.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
