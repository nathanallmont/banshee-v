# Requirement: echo tracking

Status: agreed (owner, 2026-12-09). Backlog item 6, GitHub issue 25. Marking banshee-v nodes for the whole mesh is item 12.

## Purpose

See which repeaters pass on each role's packets, as a measure of real coverage, from packets the radio already hears. No extra airtime.

## Acceptance criteria

| #   | Criterion                                                                                                                                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| AC1 | Every packet a role sends is noted; a copy heard back within 2 minutes is an echo for that role. Trace packets are never counted          |
| AC2 | For a flood packet, the repeater heard is the last hash on its path; its count, last and best SNR and time last seen are kept            |
| AC3 | Each role's card shows "Heard repeated: X of Y sent" and its repeaters, most frequent first (up to 8)                                     |
| AC4 | Counts are kept in memory and reset when the service restarts                                                                              |
| AC5 | With `service.echo_log` set, each echo is appended to that file at most once a minute; past 1 MB it moves to `.1`, replacing an older one |
| AC6 | A failure to record or write never stops sending, receiving or the service                                                                 |

## Limits

Only repeats in range of the home radio are heard (the first hop or two). A direct packet's echo is counted but names no repeater.

## Edge cases the tests must cover

| Case                                  | Expected                    |
| ------------------------------------- | --------------------------- |
| Another node's packet                 | Not an echo                 |
| A copy heard after 2 minutes          | Not an echo                 |
| The same packet heard repeated twice  | One echo, two repeater hits |
| An unreadable packet                  | Ignored                     |
| A trace packet                        | Not counted                 |
| The log over 1 MB                     | Moved to `.1`, new file     |
| The log cannot be written             | Logged; service runs on     |

## Engineering review

| Check           | Answer                                                                                     |
| --------------- | ------------------------------------------------------------------------------------------ |
| Best approach   | MeshCore's own path-independent packet hash, as the repeater rule uses; no new dependency  |
| Security        | Nothing new exposed; the screen shows repeater hashes only                                 |
| Cost            | None                                                                                       |
| Load            | Small: one hash per packet; at most one SD write a minute, only when echoes were heard     |
| Reliability     | Hooks are wrapped, so a fault is logged and skipped                                        |
| Reversibility   | Remove `echo_log` or roll back the release; nothing else stored                            |

Cost line: no cloud use; home server CPU and memory not measured; SD writes at most one a minute.
