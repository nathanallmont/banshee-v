# Requirement: the admin screen (slice 4, wizard and console)

Status: draft for the owner's agreement, 2026-12-08.

## Purpose

Anyone who installs banshee-v sets it up and runs it from a browser on their home network, without editing files or using SSH.

## Scope

| In                                                                                                         | Out (later items)                                        |
| ---------------------------------------------------------------------------------------------------------- | -------------------------------------------------------- |
| First-run setup: claim with a one-time code, set the admin password                                        | Container image (slice 4, own item)                      |
| Radio: find the modem, frequency preset, power (capped by region), receive amplifier                       | Repeater and bot roles (not built yet)                   |
| Roles: add, edit, remove a companion or room server; name, airtime share, passwords                        | Access from outside the home network                     |
| Import an existing MeshCore radio from a backup file                                                       | More than one admin account                              |
| Console: per role state, stale, packets, airtime; start, stop, restart; send an advert (zero-hop or flood) | Firmware flashing from the browser                       |
| Airtime: the total and each share, live                                                                    | Editing contacts or channels (the MeshCore apps do that) |

## Acceptance criteria

| #    | Criterion                                                                                                                                                                                                                                                                                                                                       |
| ---- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AC1  | First run: the service prints a one-time setup code to its log; the screen asks for it, then for an admin password (at least 12 characters). The code then stops working, also after restart.                                                                                                                                                   |
| AC2  | Every page and action needs a signed-in session, except the sign-in and first-run pages. Sessions expire after 12 hours idle. Five wrong passwords lock sign-in for 15 minutes.                                                                                                                                                                 |
| AC3  | It answers only on the home network: loopback and private addresses (RFC 1918, IPv6 ULA and link-local). Anything else gets 403 and is logged.                                                                                                                                                                                                  |
| AC4  | Every change is checked by the same rules as the settings file; a refused change names the field and leaves the running setup untouched.                                                                                                                                                                                                        |
| AC5  | Power can never be set above the region's limit (UK and EU 868: the chip's setting 10 on a Heltec V4); frequency only from the region's presets.                                                                                                                                                                                                |
| AC6  | Private keys, tokens and passwords are never shown, logged or sent to the browser; a new role's key is made on the server.                                                                                                                                                                                                                      |
| AC7  | Import: a MeshCore backup file uploaded once fills a new companion (identity, contacts, channels, name); the upload is not kept.                                                                                                                                                                                                                |
| AC8  | Console figures arrive pushed (server-sent events) when they change, at most once a second; the page never polls.                                                                                                                                                                                                                               |
| AC9  | Start, stop and restart act on one role and leave the others and the modem running. Each role's card has Start and Stop buttons; Stop asks to confirm.                                                                                                                                                                                          |
| AC10 | A saved change is written atomically to the settings file (mode 600) with the previous version kept, and applied by restarting only the roles it touches.                                                                                                                                                                                       |
| AC11 | Edge cases: no modem found, modem unplugged, settings file damaged, disk full on save, two browsers editing at once (the second save is refused with a reload prompt), empty and over-long names.                                                                                                                                               |
| AC12 | Renders on desktop and a 375 px phone, in the house style shared with Amber Clad; keyboard usable; no third-party scripts or fonts from the internet.                                                                                                                                                                                           |
| AC13 | Each running role that adverts has Send advert, with a choice of zero-hop (neighbours only) or flood (repeated across the mesh), and a confirmation. It goes through the airtime budget like any send: refused with a clear reason if the role's share is used up, and at most one advert per role a minute. The screen shows when it went out. |

## Engineering review

| Check           | Answer                                                                                                                                                                             |
| --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Best approach   | Served by the banshee-v service itself (it owns the roles), with aiohttp as the one new dependency: asyncio-native, mature, with server-sent events. Plain HTML, CSS and JS.       |
| Security        | Home network only, sign-in, CSRF tokens, secure cookies, rate-limited sign-in, strict content-security policy; fails closed. Reaches the radio only through banshee-v's own rules. |
| Cost            | No cloud, no free-tier use. One more pinned dependency.                                                                                                                            |
| Infrastructure  | One extra port on the host (default 8080, configurable). Nothing else on the Pi changes; High Charity unaffected.                                                                  |
| Load            | Idle except while a page is open; SD writes only when a change is saved. Not measured.                                                                                             |
| Performance     | Pages are static files; live figures pushed at most once a second.                                                                                                                 |
| Reliability     | A crash in the web part must not stop the radio or roles; health file and watchdog unchanged.                                                                                      |
| Maintainability | Web routes thin, one input schema each, logic in the settings and roles modules already there.                                                                                     |
| Portability     | Same on the Pi, the mini PC and in the container.                                                                                                                                  |
| Reversibility   | Off by a setting; the settings file stays the source of truth, so a broken screen never blocks a hand edit.                                                                        |
