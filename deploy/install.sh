#!/usr/bin/env bash
# Installs banshee-v natively with systemd; run as root from a checkout of the repo.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
command -v git >/dev/null || { echo "install git first (sudo apt install git): room servers and repeaters need it" >&2; exit 1; }
id banshee-v >/dev/null 2>&1 || useradd --system --home /var/lib/banshee-v --shell /usr/sbin/nologin banshee-v
# Other programs may read the health file and echo log as members of this group (README).
getent group banshee-v-read >/dev/null || groupadd --system banshee-v-read
install -d -m 0755 /opt/banshee-v
install -d -m 0700 -o banshee-v -g banshee-v /etc/banshee-v /var/lib/banshee-v
# Inside its own folders banshee-v could leave a link, which root would follow: act as banshee-v there.
runuser -u banshee-v -- install -d -m 0700 /etc/banshee-v/keys
python3 -I -m venv /opt/banshee-v/venv
/opt/banshee-v/venv/bin/pip install --require-hashes --no-deps -r "$repo/requirements.lock"
/opt/banshee-v/venv/bin/pip install --require-hashes --no-deps -r "$repo/deploy/build.lock"
/opt/banshee-v/venv/bin/pip install --no-deps --no-build-isolation "$repo"
install -m 0644 "$repo/deploy/banshee-v.service" /etc/systemd/system/banshee-v.service
# Guest isolation (review finding 11): room servers and repeaters run as banshee-v-guest, each in
# its own unit, which banshee-v may start and stop through polkit and nothing more.
command -v pkcheck >/dev/null || { echo "install polkit first (sudo apt install polkitd): banshee-v starts room servers and repeaters through it" >&2; exit 1; }
id banshee-v-guest >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home /var/lib/banshee-v-guests --shell /usr/sbin/nologin banshee-v-guest
install -d -m 2770 -o banshee-v-guest -g banshee-v-guest /var/lib/banshee-v-guests
install -m 0644 "$repo/deploy/banshee-v-guest@.service" "/etc/systemd/system/banshee-v-guest@.service"
install -d -m 0755 /etc/polkit-1/rules.d
install -m 0644 "$repo/deploy/banshee-v.polkit.rules" /etc/polkit-1/rules.d/50-banshee-v.rules
if [ ! -f /etc/banshee-v/banshee-v.toml ]; then
  runuser -u banshee-v -- sh -c 'umask 077; cat > /etc/banshee-v/banshee-v.toml' < "$repo/deploy/banshee-v.example.toml"
  echo "Edit /etc/banshee-v/banshee-v.toml (frequency, transmit power, modem, roles), then: systemctl enable --now banshee-v"
fi
systemctl daemon-reload

# Room servers and repeaters (item 5): their program and templates, then any settings still
# pointing at the hand-made room-venv move to guest-venv. room-venv goes once nothing runs from it.
bash "$repo/deploy/install-guest.sh"
runuser -u banshee-v -- /opt/banshee-v/venv/bin/python -I -m banshee_v.guest_install /etc/banshee-v/banshee-v.toml
# Guest isolation AC4: each guest's database moves to /var/lib/banshee-v-guests, with banshee-v
# (and so its guests) stopped while it moves.
if /opt/banshee-v/venv/bin/python -I -m banshee_v.guest_move --needed /etc/banshee-v/banshee-v.toml; then
  systemctl stop banshee-v 2>/dev/null || true
  /opt/banshee-v/venv/bin/python -I -m banshee_v.guest_move /etc/banshee-v/banshee-v.toml
  echo "banshee-v was stopped to move the guests' databases; start it again: systemctl start banshee-v"
fi
if [ -d /opt/banshee-v/room-venv ]; then
  if pgrep -f /opt/banshee-v/room-venv/ >/dev/null; then
    echo "room-venv is still in use; restart banshee-v, then run this again to remove it"
  else
    rm -rf /opt/banshee-v/room-venv
    echo "removed /opt/banshee-v/room-venv"
  fi
fi

# A USB modem belongs to banshee-v only (matched by serial number, or by the USB port it is in when
# it has none), and ModemManager keeps off it.
# Named to sort early, so a later rule for the same port (another program's) wins when it exists.
device=$(runuser -u banshee-v -- python3 -I -c 'import sys, tomllib
m = tomllib.load(open(sys.argv[1], "rb"))["modem"]
print(m.get("device", ""))' /etc/banshee-v/banshee-v.toml)
if [ -n "$device" ] && [ -e "$device" ]; then
  dev=$(readlink -f "$device")
  prop() { udevadm info -q property -n "$dev" | sed -n "s/^$1=//p"; }
  vendor=$(prop ID_VENDOR_ID); model=$(prop ID_MODEL_ID); serial=$(prop ID_SERIAL_SHORT)
  which="ENV{ID_SERIAL_SHORT}==\"$serial\""
  if [ -z "$serial" ]; then
    serial=$(prop ID_PATH)
    which="ENV{ID_PATH}==\"$serial\""
    echo "the modem has no serial number: keep it in this USB port, or run this again if it moves" >&2
  fi
  if [ -z "$vendor" ] || [ -z "$model" ] || [ -z "$serial" ]; then
    echo "cannot identify the modem at $device" >&2
    exit 1
  fi
  cat > /etc/udev/rules.d/99-banshee-v.rules <<RULE
# Written by banshee-v's deploy/install.sh: the modem belongs to banshee-v only; ModemManager must not probe it.
SUBSYSTEM=="tty", ENV{ID_VENDOR_ID}=="$vendor", ENV{ID_MODEL_ID}=="$model", $which, GROUP="banshee-v", MODE="0660", ENV{ID_MM_DEVICE_IGNORE}="1"
RULE
  udevadm control --reload
  udevadm trigger --action=change "$dev"
  udevadm settle
  group=$(stat -c %G "$dev")
  [ "$group" = "banshee-v" ] || echo "the modem's group is $group: another program's rule still owns it" >&2
fi
