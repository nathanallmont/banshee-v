# Design: the admin screen

For `docs/requirements/admin-screen.md` (agreed 2026-12-08, AC1 to AC14).

## Layers

| Layer | Where | Owns |
| --- | --- | --- |
| Web | `src/banshee_v/web/` (aiohttp, ADR 0004), started by `run_service` when `[admin]` is in the settings | Routes only: one input schema each, no logic |
| Auth | `web/auth.py` | Setup code (AC1), password hash (scrypt, stdlib), sessions, CSRF, lockout (AC2), home-network check (AC3) |
| Settings | `settings.py` (exists) plus a writer | Validation (AC4, AC5) and atomic write with the old copy kept (AC10) |
| Roles | `roles.py` RoleManager (exists) | Start, stop, restart (AC9); adverts through the switch and budget (AC13) |
| Live | `web/events.py` | Server-sent events from the health snapshot, on change, at most 1 a second (AC8) |
| Static | `src/banshee_v/web/static/` | HTML, CSS, JS; fonts and logo bundled, nothing from the internet (AC12) |

## Where data lives

| Data | File | Owner |
| --- | --- | --- |
| Settings | `/etc/banshee-v/banshee-v.toml` (600) | Settings writer only |
| Admin password hash, setup-code state | `/var/lib/banshee-v/admin.json` (600) | Auth |
| Sessions | Memory only (a restart signs everyone out) | Auth |
| Keys | Key files (exist); never sent to the browser (AC6) | Keys module |

## Theme and branding

Amber Clad's theme, harbour-ink 0.1.0 (`tokens.css`), copied once into `static/harbour-ink.css` with its version noted; dark hairline panels, corner brackets, Bebas Neue for caps, Manrope for text, JetBrains Mono for every number. The three fonts (SIL Open Font Licence) are bundled as woff2 files with their licences.

banshee-v's own mark: a wordmark "BANSHEE-V" in Bebas Neue, "BANSHEE" in `--hi-text`, "-V" in `--hi-accent-bright`, beside a small mark of three radio arcs that meet in a V (hairline strokes, `--hi-accent`; ember dot at the point when transmitting). SVG, in `static/logo.svg`; also the favicon.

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
