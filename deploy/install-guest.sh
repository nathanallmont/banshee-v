#!/usr/bin/env bash
# Installs the guest program (openhop_repeater) that runs room servers and repeaters, and their
# templates (backlog item 5, docs/requirements/guest-install.md). install.sh runs it as root;
# CI runs it with its own folders to test it.
# Usage: install-guest.sh [--prefix DIR] [--etc DIR] [--owner USER]   (--owner "" for none)
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
prefix=/opt/banshee-v
etc=/etc/banshee-v
owner=banshee-v
while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) prefix="$2"; shift 2 ;;
    --etc) etc="$2"; shift 2 ;;
    --owner) owner="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done

# AC5: check first, so nothing changes on a host that cannot finish.
command -v git >/dev/null || { echo "install git first (sudo apt install git): the guest program comes from GitHub" >&2; exit 1; }
python3 -c "import venv, ensurepip" 2>/dev/null || { echo "install python3-venv first (sudo apt install python3-venv)" >&2; exit 1; }

# AC1, AC2: one folder per lock, guest-venv pointing at the current one, switched only once the
# new one starts. The previous folder stays (guests still running may use it); older ones go.
lock="$repo/deploy/guest.lock"
id=$(sha256sum "$lock" | cut -c1-12)
build="$prefix/guest-venv-$id"
link="$prefix/guest-venv"
if [ "$(readlink "$link" 2>/dev/null)" != "$build" ]; then
  rm -rf "$build"
  python3 -m venv "$build"
  "$build/bin/pip" install --quiet --disable-pip-version-check --no-deps -r "$lock"
  "$build/bin/python" -m repeater.main --help >/dev/null
  previous=$(readlink "$link" 2>/dev/null || true)
  ln -sfn "$build" "$link.new" && mv -T "$link.new" "$link"
  for old in "$prefix"/guest-venv-*; do
    [ "$old" = "$build" ] || [ "$old" = "$previous" ] || rm -rf "$old"
  done
  echo "guest program installed: $link -> $build"
else
  echo "guest program already at $(basename "$build")"
fi

# AC3: templates only when missing; an edited one is never replaced. Written as the owner, so a link
# it left there gains it nothing.
as_owner() { if [ -n "$owner" ]; then runuser -u "$owner" -- "$@"; else "$@"; fi; }
install -d -m 0700 "$etc"
for name in room-server repeater; do
  dest="$etc/$name.yaml.template"
  if [ ! -e "$dest" ]; then
    as_owner sh -c 'umask 077; cat > "$1"' sh "$dest" < "$repo/deploy/$name.example.yaml.template"
    echo "added $dest"
  fi
done
