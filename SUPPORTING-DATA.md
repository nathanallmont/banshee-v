# banshee-v supporting data

Measurements and findings that back the backlog and requirements. Newest first.

## Room server reading on the Pi (AC15), 2026-12-11

Backlog item 3. High Charity's `meshcore-hypervisor.md` AC15 asked for 24 hours of figures against its cost line ("tens of MB of memory"; posts on SD, capped; one 10% airtime budget).

Read 05:54 UTC. Deploys on 2026-12-10 restarted the roles, so the window is 8.7 hours (room server and repeater since 21:12 UTC), not 24.

| Figure | Room server | Repeater | banshee-v (companion) | Against the cost line |
| --- | --- | --- | --- | --- |
| Memory (RSS) | 53 MB | 53 MB | 48 MB | 155 MB in all, of 3.8 GB: over "tens of MB", fine for the Pi |
| SD writes in the window | 127 MB | 124 MB | 34 MB | Not counted. About 350 MB a day each for the room server and repeater, into their SQLite `repeater.db` |
| Airtime | 0 s | 1.2 s | 0 s | 1.2 s of the 360 s budget |

Disk: 1.3 GB free, 91% used. `/var/lib/banshee-v` 15 MB. No warnings in the journal in the past 24 hours.

How it was read: `ps` RSS, `/proc/<pid>/io` `write_bytes`, `df`, `/run/banshee-v/health.json`, `journalctl -p warning`.
