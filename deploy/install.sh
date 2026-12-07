#!/usr/bin/env bash
# Installs banshee-v natively with systemd; run as root from a checkout of the repo.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
id banshee-v >/dev/null 2>&1 || useradd --system --home /var/lib/banshee-v --shell /usr/sbin/nologin banshee-v
install -d -m 0755 /opt/banshee-v
install -d -m 0700 -o banshee-v -g banshee-v /etc/banshee-v
python3 -m venv /opt/banshee-v/venv
/opt/banshee-v/venv/bin/pip install --require-hashes --no-deps -r "$repo/requirements.lock"
/opt/banshee-v/venv/bin/pip install --no-deps "$repo"
install -m 0644 "$repo/deploy/banshee-v.service" /etc/systemd/system/banshee-v.service
if [ ! -f /etc/banshee-v/banshee-v.toml ]; then
  install -m 0600 -o banshee-v -g banshee-v "$repo/deploy/banshee-v.example.toml" /etc/banshee-v/banshee-v.toml
  echo "Edit /etc/banshee-v/banshee-v.toml (frequency, transmit power, modem, roles), then: systemctl enable --now banshee-v"
fi
systemctl daemon-reload
