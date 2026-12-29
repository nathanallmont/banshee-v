#!/usr/bin/env bash
# Builds openHop's modem firmware for the Heltec V4 family with Wi-Fi off, from a pinned release (ADR 0003).
set -euo pipefail

OPENHOP_MODEM_TAG=v1.4.2
OPENHOP_MODEM_COMMIT=589f3f495709ba75839f7d13fef545a5b7948b2a
ENVS="${ENVS:-heltec_v4 heltec_v42 heltec_v43}"
PIO="${PIO:-pio}"
WORK="${WORK:-$PWD/build/openhop_modem}"
OUT="${OUT:-$PWD/build/modem-usb-only}"

rm -rf "$WORK" "$OUT"
mkdir -p "$OUT"
git clone --quiet https://github.com/openhop-dev/openhop_modem.git "$WORK"
git -C "$WORK" checkout --quiet "$OPENHOP_MODEM_COMMIT"
if [ "$(git -C "$WORK" rev-parse "$OPENHOP_MODEM_TAG^{commit}")" != "$OPENHOP_MODEM_COMMIT" ]; then
  echo "tag $OPENHOP_MODEM_TAG no longer points at the pinned commit" >&2
  exit 1
fi

for env in $ENVS; do
  header="$WORK/firmware/include/boards/$env.h"
  sed -i -E 's/(\.has_wifi[[:space:]]*=[[:space:]]*)true,/\1false,/' "$header"
  if [ "$(grep -cE '\.has_wifi[[:space:]]*=[[:space:]]*false,' "$header")" != 1 ] \
    || grep -qE '\.has_wifi[[:space:]]*=[[:space:]]*true' "$header"; then
    echo "could not switch Wi-Fi off in $header" >&2
    exit 1
  fi
  (cd "$WORK" && python3 firmware/tools/build_firmware_assets.py --variant "$env" --pio "$PIO")
  mkdir -p "$OUT/$env"
  cp "$WORK/firmware/$env/firmware.factory.bin" \
    "$OUT/$env/openhop-modem-$env-$OPENHOP_MODEM_TAG-usb-only.factory.bin"
done

(cd "$OUT" && sha256sum ./*/*.bin > SHA256SUMS.txt && cat SHA256SUMS.txt)
