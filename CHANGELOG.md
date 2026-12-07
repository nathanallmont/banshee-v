# Changelog

## Unreleased

- Repo standards: ruff, mypy strict, pytest, hashed dev lockfile, pre-commit hook, CI on Python 3.11 and 3.12.
- Time on air for a LoRa packet (Semtech formula).
- Airtime budget: one rolling-window limit for all roles, with a share per role.
- Radio switch: sole owner of the radio, one virtual radio per role (openHop's radio interface), every reception to every role, loopback between local roles, one bounded transmit queue.
- Roles managed like VMs (start, stop, restart, crash kept inside the role), health per role, strict TOML settings, one private key file per role, unique first public-key byte; companion role on openHop's frame server, local only by default.
- Service: `banshee-v --settings PATH` opens the modem (USB or network), runs every role, writes a health file and feeds the systemd watchdog only while healthy; systemd unit, install script and example settings. Frequency and transmit power are required settings.
- Guests (ADR 0002): a virtual openHop modem per guest on 127.0.0.1 with a token; guests cannot retune or repower the shared radio; a send rule decides what a guest may transmit (room server: only its own adverts, replies, posts, paths and ACKs); guest process lifecycle; config rendered from a template with banshee-v's keys and token.
- Runtime and dev lockfiles with hashes.
- openHop Core 1.1.4 pinned in the dev lockfile; tested with two unmodified openHop nodes on one radio.
