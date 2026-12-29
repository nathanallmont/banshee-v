"""Refresh the bundled copy of MeshCore's radio presets; run by hand before a release."""

from __future__ import annotations

import datetime
import json
import sys
import urllib.request
from pathlib import Path

SOURCE = "https://api.meshcore.nz/api/v1/config"
TARGET = Path(__file__).resolve().parent.parent / "src" / "banshee_v" / "presets.json"


def main() -> int:
    request = urllib.request.Request(SOURCE, headers={"User-Agent": "banshee-v preset refresh"})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - fixed https URL
        entries = json.load(response)["config"]["suggested_radio_settings"]["entries"]
    if not isinstance(entries, list) or not entries:
        print("no presets in the response; the bundled copy is unchanged", file=sys.stderr)
        return 1
    fetched = datetime.date.today().isoformat()
    copy = {"source": SOURCE, "fetched": fetched, "entries": entries}
    TARGET.write_text(json.dumps(copy, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="\n")
    print(f"{len(entries)} presets saved to {TARGET.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
