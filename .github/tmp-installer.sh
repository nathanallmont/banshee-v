#!/usr/bin/env bash
# Temporary: a real install on a throwaway machine. Not for main.
set -euo pipefail
command -v pkcheck >/dev/null || { apt-get update -q; apt-get install -yq polkitd python3-venv; }
python3 -c "import ensurepip" || { apt-get update -q; apt-get install -yq python3-venv; }
is() { [ "$2" = "$3" ] && echo "ok: $1" || { echo "FAILED: $1: got '$2', wanted '$3'"; exit 1; }; }
own() { stat -c "%U %a" "$1"; }
bv() { runuser -u banshee-v -- "$@"; }
echo "== fresh install"; bash deploy/install.sh
E=/etc/banshee-v; L=/var/lib/banshee-v; G=/var/lib/banshee-v-guests
for f in banshee-v.toml room-server.yaml.template repeater.yaml.template; do is "$f" "$(own $E/$f)" "banshee-v 600"; done
is keys "$(own $E/keys)" "banshee-v 700"
echo "== an install from before guest isolation"
bv mkdir -p $L/room/sub; bv sh -c "echo messages > $L/room/room.db; echo x > $L/room/sub/f; echo K > $E/keys/c.key"
bv sh -c "printf 'storage:\n  storage_dir: $L/room\n' > $L/room.yaml; printf 'storage:\n  storage_dir: $E/keys\n' > $L/bad.yaml"
bv sh -c "printf '[modem]\nkind = \"usb\"\n[[roles]]\nname = \"room\"\nconfig_file = \"$L/room.yaml\"\ncommand = [\"/opt/banshee-v/room-venv/bin/python\"]\n[[roles]]\nname = \"bad\"\nconfig_file = \"$L/bad.yaml\"\n' > $E/banshee-v.toml"
bash deploy/install.sh
is "database moved" "$(cat $G/room/room.db)" messages
is "database owner" "$(stat -c %U:%G $G/room $G/room/room.db $G/room/sub/f | sort -u)" "banshee-v-guest:banshee-v-guest"
is "keys stay" "$(stat -c %U $E/keys/c.key)" banshee-v
[ ! -e $G/bad ] && [ ! -e $L/room ] && echo "ok: nothing else moved"
grep -q guest-venv/bin $E/banshee-v.toml && echo "ok: settings rewritten"
is "settings owner" "$(own $E/banshee-v.toml)" "banshee-v 600"
is "settings backup owner" "$(own $E/banshee-v.toml.before-guest-venv)" "banshee-v 600"
echo "== again: nothing to do"; bash deploy/install.sh; is "still there" "$(cat $G/room/room.db)" messages
echo "== links left in banshee-v's folders"
mkdir -p /srv/root; echo ORIGINAL > /srv/root/file; chmod 755 /srv/root
rm $E/repeater.yaml.template; bv ln -s /srv/root/new $E/repeater.yaml.template
bash deploy/install.sh && echo "ran on" || echo "stopped"; [ ! -e /srv/root/new ] && echo "ok: template link"
rm $E/repeater.yaml.template
bv sed -i s,guest-venv,room-venv, $E/banshee-v.toml; bv ln -s /srv/root/file $E/.banshee-v.toml.tmp
bash deploy/install.sh && echo "ran on" || echo "stopped"
rm -f $E/.banshee-v.toml.tmp
mv $E/keys $E/keys.old; bv ln -s /srv/root $E/keys
bash deploy/install.sh && echo "ran on" || echo "stopped"
is "root's file" "$(cat /srv/root/file) $(own /srv/root/file)" "ORIGINAL root 644"
is "root's folder" "$(own /srv/root)" "root 755"
echo "ALL GOOD"
