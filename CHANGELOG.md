# Changelog

## Unreleased

- Role cards: the bar shows airtime used this hour against the node's own allowance (it overstated tenfold), with the figures under it. The logo's mouth is amber and flashes white-teal on receive and red on transmit, for 1.2 s.
- Room passwords: a room server's admin and guest passwords are set when it is added and changed on its tile (a blank one is kept). They live in `<key dir>/<role>.passwords.json` (600) and fill `{{admin_password}}` and `{{guest_password}}` at every start; a room with none saved refuses to start.

- Guest programs start in Python's UTF-8 mode, so a room server named with an emoji reads its config whatever the host's locale. `deploy/room-server.lock` records the room-server program's installed versions.
- Admin screen (`[admin]`, ADR 0004): first visitor sets the password, sign-in, home network only. Console with live figures per role, start, stop and Send advert (zero-hop or flood, through the budget, one a minute). Edits saved to the settings file by the same checks as a start, atomically with the previous copy kept, refused if the file changed meanwhile; a role change restarts that role only, a radio change restarts the radio in place. Rename, airtime share, flood advert interval (room servers, 0 or 3 to 168 hours), location (companions), add and remove roles, MeshCore's radio presets (a bundled copy of the app's list) or custom settings, with power capped at 10 (`radio.preset`; the older `radio.region` still reads), receive amplifier, restart radio, change password, sign out everywhere. Each role's private key can be shown, downloaded or imported (the old key file is kept); a companion's backup (version 2) can be downloaded, or imported as a new companion. Phone access per companion (`bind` with an `allow` list of home addresses). New banshee-v brand: mask mark, lockup and favicons.
- Guests may set `node_name` (filled into `{{node_name}}`; lets the screen send the room's advert) and `advert_interval_hours` (`{{advert_interval_hours}}`).
- `radio.receive_amplifier`: banshee-v sets a Heltec V4.3's front-end receive amplifier at every start and reads it back, or refuses to start. The importer reads its backup as UTF-8 whatever the locale. The install script makes the state and key folders and gives the USB modem to banshee-v by a udev rule.
- Companion keeps its contacts, channels, name and settings in a private state file across restarts (written at most once a minute); companions need `state_file`. Key files may hold MeshCore's 64-byte key. `banshee-v-import-meshcore` moves a MeshCore radio's identity and state into a companion once, from High Charity's backup on standard input.
- Repo standards: ruff, mypy strict, pytest, hashed dev lockfile, pre-commit hook, CI on Python 3.11 and 3.12.
- Time on air for a LoRa packet (Semtech formula).
- Airtime budget: one rolling-window limit for all roles, with a share per role.
- Radio switch: sole owner of the radio, one virtual radio per role (openHop's radio interface), every reception to every role, loopback between local roles, one bounded transmit queue.
- Roles managed like VMs (start, stop, restart, crash kept inside the role), health per role, strict TOML settings, one private key file per role, unique first public-key byte; companion role on openHop's frame server, local only by default.
- Service: `banshee-v --settings PATH` opens the modem (USB or network), runs every role, writes a health file and feeds the systemd watchdog only while healthy; systemd unit, install script and example settings. Frequency and transmit power are required settings.
- Guests (ADR 0002): a virtual openHop modem per guest on 127.0.0.1 with a token; guests cannot retune or repower the shared radio; a send rule decides what a guest may transmit (room server: only its own adverts, replies, posts, paths and ACKs); guest process lifecycle; config rendered from a template with banshee-v's keys and token.
- Runtime and dev lockfiles with hashes.
- openHop Core 1.1.4 pinned in the dev lockfile; tested with two unmodified openHop nodes on one radio.
