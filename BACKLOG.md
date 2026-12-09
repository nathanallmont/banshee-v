# banshee-v backlog

What's still **pending** in banshee-v.

Sizes: **S** ≈ 1–2 points, **M** ≈ 3–5, **L** ≈ 8, **XL** ≈ 13, **?** = unsized (needs scoping or a decision).
Sorted by size, then item number. Item numbers are permanent; never reuse one. They are not GitHub issue or PR numbers.

**When**: **Next** is ready to start; **Waiting**, **Parked** and **Undecided** need the owner.

Last reconciled: 2026-12-09 - items 1 to 4 moved here from High Charity's backlog (its items 42, 80, 81 and 83), with the owner's agreement.

## Open

| #   | What it is                                                                                                       | Size | When    | Notes                                                                                                                                                                                                                         |
| --- | ---------------------------------------------------------------------------------------------------------------- | ---- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | Warn before Repeat Mode is turned on for a companion: it moves the radio to 869.495 MHz, off the local mesh      | S    | Waiting | Was High Charity 42. On banshee-v the app's Repeat Mode is already a no-op on the shared modem (openHop acks it). Requirement drafted as AC16 in PR 42 (draft); build only on the owner's go.                                  |
| 2   | A preset's path hash size (1 to 3 bytes per hop) is applied to every companion when the preset is saved          | S    | Waiting | Was High Charity 80. openHop 1.1.4 supports it (companion path hash mode); 15 of MeshCore's presets set it. Requirement drafted as AC17 in PR 42 (draft); build only on the owner's go.                                        |
| 3   | Room server 24-hour reading (AC15): its memory, disk writes and airtime against the cost line                    | S    | Next    | Was High Charity 81. Due 2026-12-10, after 24 hours live (live since 2026-12-09 10:44 UTC; first figures 52 MB memory, 939 MB disk free). Read only; report the figures.                                                     |
| 4   | Delete the Pi's copy of the room template made before the password move, once item 3 passes                      | S    | Waiting | Was High Charity 83. The file `/etc/banshee-v/room-server.yaml.template.before-passwords` holds the passwords and is the R.5 rollback in High Charity's RUNBOOK. Only after item 3 passes, and only on the owner's go for that delete. |

## Done

| #   | What it is | Done | Notes |
| --- | ---------- | ---- | ----- |
