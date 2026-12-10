# banshee-v backlog

What's still **pending** in banshee-v.

Sizes: **S** ≈ 1–2 points, **M** ≈ 3–5, **L** ≈ 8, **XL** ≈ 13, **?** = unsized (needs scoping or a decision).
Sorted by size, then item number. Item numbers are permanent; never reuse one. They are not GitHub issue or PR numbers.

**When**: **Next** is ready to start; **Waiting**, **Parked** and **Undecided** need the owner.

Last reconciled: 2026-12-10 - items 5 and 12 done; items 13 (High Charity's reminder), 14 and 15 added (owner); 2026-12-09 - item 12 added (owner); items 6 and 7 built (owner's go); item 11 added (owner); item 4 done (owner's go); items 5 to 10 moved here from High Charity's backlog (its items 79, 82, 63, 64 and 78) and issue 25 added, so no banshee-v work lives there; items 1 and 2 built (AC16, AC17; owner's go); items 1 to 4 moved here from High Charity's backlog (its items 42, 80, 81 and 83), with the owner's agreement.

## Open

| #   | What it is                                                                                                       | Size | When    | Notes                                                                                                                                                                                                                         |
| --- | ---------------------------------------------------------------------------------------------------------------- | ---- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3   | Room server 24-hour reading (AC15): its memory, disk writes and airtime against the cost line                    | S    | Next    | Was High Charity 81. Due 2026-12-10, after 24 hours live (live since 2026-12-09 10:44 UTC; first figures 52 MB memory, 939 MB disk free). Read only; report the figures.                                                     |
| 13 | Tell High Charity when PR 42 is live, so its banshee-v page can add Repeat Mode (accepted, but the shared radio is not retuned to 869.495 MHz and a companion never repeats) and path hash (a preset sets 1 to 3 bytes per hop on every companion, no restart) | S | Waiting | From High Charity 2026-12-10 (its item 89 closed; banshee-v owns the reminder). Waits for PR 42 to be merged and deployed. Nothing in High Charity changes until then. |
| 14 | Console shows a companion's connections: refused addresses with an Allow button, and two apps pushing each other off | M | Next | Owner 2026-12-10, after the phone could not connect (its address had changed; hc-radio holds the one connection). Needs a requirement. |
| 15 | Name bot: people opt in to put their first name to their node; others ask `who is <node name>` | L | Next | Owner 2026-12-10. Requirement agreed (`docs/requirements/name-bot.md`, PR 51). Replying needs the sender as a contact. |
| 8 | The MeshCore hypervisor: the radio is a raw modem and MeshCore roles run as software on the host, each with its own keys | XL | Next | Was High Charity 63 (its ADR 0007). Companion, room server and repeater live on the Pi; the bot role is left. |
| 9 | banshee-v kit: a Heltec V4 pre-flashed as a Wi-Fi modem in a case; the buyer runs banshee-v on their own machine and it finds the radio on the home network | ? | Parked | Was High Charity 64. Before any sale: the modem link's security, UKCA/CE radio paperwork, the real transmit power, and Heltec's OK to use their name. |
| 10 | Phone access: the MeshCore app on a phone uses a companion as easily as pairing a MeshCore radio, with a password for every companion | ? | Parked | Was High Charity 78. Simple connection (no IP addresses; a Bluetooth PIN like a MeshCore radio, Wi-Fi phones approved on the admin screen); only the household's phones get in; nothing else using the companion is knocked off. Companion password (owner 2026-12-09): the PIN, set and changed on the admin screen; the app has no password over a network connection. Room servers and repeaters already have passwords. Requirement before any build. |
| 11 | Setup on Windows, Linux and macOS: install banshee-v on any of the three, reach the radio over USB, and set it up in a browser wizard (find the radio, choose roles, a short step per role) | ? | Waiting | Owner 2026-12-09. Today setup is Linux only (`deploy/install.sh`: systemd, udev) and the wizard is only the first-run password plus the admin screen's controls. The slice 4 plan (`docs/requirements/banshee-v.md`) puts a container first, but Docker on Windows and macOS cannot reach a USB radio, and the radio's Wi-Fi is off (ADR 0003). To check: port names, systemd health, `/run` paths, private files without Linux file modes on Windows, the room-server program on Windows. Requirement before any build. |

## Done

| #   | What it is | Done | Notes |
| --- | ---------- | ---- | ----- |
| 5 | Room servers and repeaters on any host: the installer sets up their program and templates | 2026-12-10 | PR 47 (`b8f08e7`), live on the Pi 08:08 UTC: `/opt/banshee-v/guest-venv` (renamed from `room-venv`) from `deploy/guest.lock`; released in 0.2.0. |
| 12 | banshee-v advert marker: every role's advert carries feature 2 = `0x5642`, signed | 2026-12-10 | PR 45 (`0c4c895`), live on the Pi. openHop forks until upstream releases openhop_core#192 and openhop_repeater#627; then pin upstream and drop the forks. |
| 6   | Echo tracking: which repeaters pass on each role's packets (issue 25) | 2026-12-09 | PR 44, live on the Pi 2026-12-09 21:26 UTC (`05ead5c`): counts and repeaters on each role card; history in `service.echo_log` when set (not set on the Pi) |
| 7   | Radio backup, verify and restore in banshee-v (`banshee-v-radio-backup`) | 2026-12-09 | Branch `radio-backup` (`ae06d03`): High Charity's tool ported to Python, same file format. Not merged; not tried on a real radio |
| 4   | Delete the Pi's copy of the room template made before the password move | 2026-12-09 | Was High Charity 83. Deleted 20:29 UTC on the owner's go, before item 3's 24-hour check (owner's choice); banshee-v still running. High Charity RUNBOOK's R.5 rollback is gone with it |
| 1   | Repeat Mode from the MeshCore app never moves a companion off the mesh (AC16) | 2026-12-09 | Was High Charity 42. The app's save is acknowledged and changes nothing; the companion never repeats. Not yet on the Pi |
| 2   | Saving a preset sets its path hash size (1 to 3 bytes per hop) on every companion (AC17) | 2026-12-09 | Was High Charity 80. Running companions change in place, no restart; the role card shows the size. EU/UK (Narrow) sets no size, so the Pi's preset changes nothing. Not yet on the Pi |
