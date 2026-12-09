# Design: the admin screen

For `docs/requirements/admin-screen.md` (agreed 2026-12-08, AC1 to AC15).

## Layers

| Layer | Where | Owns |
| --- | --- | --- |
| Web | `src/banshee_v/web/` (aiohttp, ADR 0004), started by `run_service` when `[admin]` is in the settings | Routes only: one input schema each, no logic |
| Auth | `web/auth.py`, `network.py` | First-run password (AC1), password hash (scrypt, stdlib), password change, sessions, sign out everywhere, CSRF, lockout (AC2), home-network check (AC3, AC14) |
| Settings | `settings.py` (rules for file and screen alike), `presets.py` with `presets.json`, `settings_file.py` (the one writer) | Validation (AC4, AC5); atomic write, `.previous` copy, version check against a second browser (AC10, AC11) |
| Changes | `edits.py` (what changes), `control.py` (save and apply), `identity.py` (keys and backups) | A role change restarts that role only; a radio change restarts the radio and roles in place, the screen stays up (AC10, AC15); key and backup export and import (AC6, AC7) |
| Roles | `roles.py` RoleManager, `build.py` | Start, stop, restart, replace, remove (AC9); adverts through the switch and budget, one a minute (AC13); companion phone access with an allow list, checked before openHop evicts a client (AC14) |
| Live | `web/events.py` | Server-sent events from the health snapshot, on change, at most 1 a second (AC8) |
| Static | `src/banshee_v/web/static/` | HTML, CSS, JS; fonts and logo bundled, nothing from the internet (AC12) |

## Where data lives

| Data | File | Owner |
| --- | --- | --- |
| Settings | `/etc/banshee-v/banshee-v.toml` (600) | Settings writer only |
| Admin password hash | `/var/lib/banshee-v/admin.json` (600) | Auth |
| Sessions | Memory only (a restart signs everyone out) | Auth |
| Keys | Key files (exist); never sent to the browser (AC6) | Keys module |
| Room passwords | `<key dir>/<role>.passwords.json` (600), filled into `{{admin_password}}` and `{{guest_password}}` at each start; never sent to the browser | `room_passwords.py` |

## Theme and branding

Amber Clad's theme, harbour-ink 0.1.0 (`tokens.css`), copied once into `static/harbour-ink.css` with its version noted; dark hairline panels, corner brackets, Bebas Neue for caps, Manrope for text, JetBrains Mono for every number. The three fonts (SIL Open Font Licence) are bundled as woff2 files with their licences.

banshee-v's own brand, locked 9 Dec 2026 (owner's hand-off): the Mask mark (a hooded face inside an outer rim, the brows forming the V) in `--hi-accent`, beside the BANSHEE-V wordmark as shapes. Sign-in and first-run pages show the lockup (`static/lockup.svg`); the console header shows the mark inline (56 px, 44 px on phones) with the hand-off's lined wordmark (`static/wordmark.svg`, letters 30 px or taller). Logo files are the hand-off's, unchanged except the mouth, which rests amber (owner, 9 Dec 2026). The mark's mouth rests amber `#f2a33a` and flashes for 1.2 s: `#dffbf6` when packets were heard, `#ff5a3c` when a role sent. Favicons: `favicon.svg`, `favicon.ico`, `apple-touch-icon.png`. The hand-off's `tokens.css` loads Google Fonts, so it is not used (AC12); its colours match harbour-ink.

## Failure modes

| Failure | Behaviour |
| --- | --- |
| Web part crashes | Logged; radio, roles, health and watchdog carry on |
| Settings file damaged | Screen shows the error and the line; no writes until fixed by hand |
| Disk full on save | Save refused, old file untouched (atomic write) |
| Two browsers save | Version check: the second is refused with a reload prompt (AC11) |
| Not on the home network | 403, logged (AC3) |

## Reused

Settings validation, RoleManager, RadioSwitch and AirtimeBudget, import_backup (AC7), health snapshot.

## Limits found while building

| Limit | Why |
| --- | --- |
| Presets are a copy of MeshCore's community list (`presets.json`, dated), refreshed by `scripts/refresh_presets.py` before a release; 433 MHz presets are left out | The screen loads nothing from the internet (AC12); the Heltec V4 covers 863 to 928 MHz only |
| Power is capped at 10 in every region; a preset's network settings (path hash size) are not applied | No other region's legal limit has been verified; openHop's support for path hash size has not been checked |
| Full backup is High Charity's version 2 form, not the MeshCore app's own file | The app's backup format could not be confirmed from a source |
| Room servers: location not set here; adverts and rename need `node_name` in the settings and `{{node_name}}` in the template | openhop_repeater's location keys not confirmed; the guest owns its own config |
| No repeater to add | The repeater role is not built yet |
| Plain HTTP on the home network | The password and exported keys cross the home Wi-Fi unencrypted; the screen answers the home network only |
