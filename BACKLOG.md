# banshee-v backlog

What's still **pending** in banshee-v.

Sizes: **S** ≈ 1–2 points, **M** ≈ 3–5, **L** ≈ 8, **XL** ≈ 13, **?** = unsized (needs scoping or a decision).
Sorted by size, then item number. Item numbers are permanent; never reuse one. They are not GitHub issue or PR numbers.

**When**: **Next** is ready to start; **Waiting**, **Parked** and **Undecided** need the owner.

Last reconciled: 2026-12-09 - item 12 added (owner); items 6 and 7 built (owner's go); item 11 added (owner); item 4 done (owner's go); items 5 to 10 moved here from High Charity's backlog (its items 79, 82, 63, 64 and 78) and issue 25 added, so no banshee-v work lives there; items 1 and 2 built (AC16, AC17; owner's go); items 1 to 4 moved here from High Charity's backlog (its items 42, 80, 81 and 83), with the owner's agreement.

## Open

| #   | What it is                                                                                                       | Size | When    | Notes                                                                                                                                                                                                                         |
| --- | ---------------------------------------------------------------------------------------------------------------- | ---- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3   | Room server 24-hour reading (AC15): its memory, disk writes and airtime against the cost line                    | S    | Next    | Was High Charity 81. Due 2026-12-10, after 24 hours live (live since 2026-12-09 10:44 UTC; first figures 52 MB memory, 939 MB disk free). Read only; report the figures.                                                     |
| 5 | Room servers and repeaters on any host: the installer adds the room-server program (pinned, `deploy/room-server.lock`) and the room and repeater templates when missing, never replacing one already there | M | Next | Was High Charity 79. Creating a room server and its passwords on the admin screen is live (2026-12-09, `0a9e3bc`); only the installer part is left. The Pi was set up by hand (High Charity RUNBOOK R.1, R.2). Rename `/opt/banshee-v/room-venv` to `guest-venv`: the repeater uses it too (owner, 2026-12-10). |
| 12 | Banshee-v marker: every banshee-v role's advert carries a discreet marker, so anyone on the mesh can tell its packets come from a banshee-v virtual device | M | Waiting | Owner 2026-12-09. MeshCore's spare advert feature 2 field (flag plus 2 bytes). Must be added before the advert is signed, in each role's program. Also the repeater rule's hook for other banshee-v nodes. Requirement to agree first |
| 8 | The MeshCore hypervisor: the radio is a raw modem and MeshCore roles run as software on the host, each with its own keys | XL | Next | Was High Charity 63 (its ADR 0007). Companion, room server and repeater live on the Pi; the bot role is left. |
| 9 | banshee-v kit: a Heltec V4 pre-flashed as a Wi-Fi modem in a case; the buyer runs banshee-v on their own machine and it finds the radio on the home network | ? | Parked | Was High Charity 64. Before any sale: the modem link's security, UKCA/CE radio paperwork, the real transmit power, and Heltec's OK to use their name. |
| 10 | Phone access: the MeshCore app on a phone uses a companion as easily as pairing a MeshCore radio, with a password for every companion | ? | Parked | Was High Charity 78. Simple connection (no IP addresses; a Bluetooth PIN like a MeshCore radio, Wi-Fi phones approved on the admin screen); only the household's phones get in; nothing else using the companion is knocked off. Companion password (owner 2026-12-09): the PIN, set and changed on the admin screen; the app has no password over a network connection. Room servers and repeaters already have passwords. Requirement before any build. |
| 11 | Setup on Windows, Linux and macOS: install banshee-v on any of the three, reach the radio over USB, and set it up in a browser wizard (find the radio, choose roles, a short step per role) | ? | Waiting | Owner 2026-12-09. Today setup is Linux only (`deploy/install.sh`: systemd, udev) and the wizard is only the first-run password plus the admin screen's controls. The slice 4 plan (`docs/requirements/banshee-v.md`) puts a container first, but Docker on Windows and macOS cannot reach a USB radio, and the radio's Wi-Fi is off (ADR 0003). To check: port names, systemd health, `/run` paths, private files without Linux file modes on Windows, the room-server program on Windows. Requirement before any build. |

## Done

| #   | What it is | Done | Notes |
| --- | ---------- | ---- | ----- |
| 6   | Echo tracking: which repeaters pass on each role's packets (issue 25) | 2026-12-09 | PR 44, live on the Pi 2026-12-09 21:26 UTC (`05ead5c`): counts and repeaters on each role card; history in `service.echo_log` when set (not set on the Pi) |
| 7   | Radio backup, verify and restore in banshee-v (`banshee-v-radio-backup`) | 2026-12-09 | Branch `radio-backup` (`ae06d03`): High Charity's tool ported to Python, same file format. Not merged; not tried on a real radio |
| 4   | Delete the Pi's copy of the room template made before the password move | 2026-12-09 | Was High Charity 83. Deleted 20:29 UTC on the owner's go, before item 3's 24-hour check (owner's choice); banshee-v still running. High Charity RUNBOOK's R.5 rollback is gone with it |
| 1   | Repeat Mode from the MeshCore app never moves a companion off the mesh (AC16) | 2026-12-09 | Was High Charity 42. The app's save is acknowledged and changes nothing; the companion never repeats. Not yet on the Pi |
| 2   | Saving a preset sets its path hash size (1 to 3 bytes per hop) on every companion (AC17) | 2026-12-09 | Was High Charity 80. Running companions change in place, no restart; the role card shows the size. EU/UK (Narrow) sets no size, so the Pi's preset changes nothing. Not yet on the Pi |
