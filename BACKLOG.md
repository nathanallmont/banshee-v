# banshee-v backlog

What's still **pending** in banshee-v.

Sizes: **S** ≈ 1–2 points, **M** ≈ 3–5, **L** ≈ 8, **XL** ≈ 13, **?** = unsized (needs scoping or a decision).
Sorted by size, then item number. Item numbers are permanent; never reuse one. They are not GitHub issue or PR numbers.

**When**: **Next** is ready to start; **Waiting**, **Parked** and **Undecided** need the owner.

Last reconciled: 2026-12-09 - items 1 and 2 built (AC16, AC17; owner's go); items 1 to 4 moved here from High Charity's backlog (its items 42, 80, 81 and 83), with the owner's agreement.

## Open

| #   | What it is                                                                                                       | Size | When    | Notes                                                                                                                                                                                                                         |
| --- | ---------------------------------------------------------------------------------------------------------------- | ---- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3   | Room server 24-hour reading (AC15): its memory, disk writes and airtime against the cost line                    | S    | Next    | Was High Charity 81. Due 2026-12-10, after 24 hours live (live since 2026-12-09 10:44 UTC; first figures 52 MB memory, 939 MB disk free). Read only; report the figures.                                                     |
| 4   | Delete the Pi's copy of the room template made before the password move, once item 3 passes                      | S    | Waiting | Was High Charity 83. The file `/etc/banshee-v/room-server.yaml.template.before-passwords` holds the passwords and is the R.5 rollback in High Charity's RUNBOOK. Only after item 3 passes, and only on the owner's go for that delete. |

## Done

| #   | What it is | Done | Notes |
| --- | ---------- | ---- | ----- |
| 1   | Repeat Mode from the MeshCore app never moves a companion off the mesh (AC16) | 2026-12-09 | Was High Charity 42. The app's save is acknowledged and changes nothing; the companion never repeats. Not yet on the Pi |
| 2   | Saving a preset sets its path hash size (1 to 3 bytes per hop) on every companion (AC17) | 2026-12-09 | Was High Charity 80. Running companions change in place, no restart; the role card shows the size. EU/UK (Narrow) sets no size, so the Pi's preset changes nothing. Not yet on the Pi |
