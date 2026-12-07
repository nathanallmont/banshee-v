# ADR 0001: Build on openHop, in Python, as a thin management layer

|        |            |
| ------ | ---------- |
| Status | Accepted   |
| Date   | 2026-12-07 |

## Context

MeshCore runs one role per board. Its roadmap lists "multiple virtual nodes on one physical device" as not started. openHop (MIT, Python, very active) already hosts a repeater plus room-server and companion identities on one radio, driven through a raw modem over USB, TCP or KISS serial. What is missing is the management layer: per-role lifecycle, one shared airtime budget, local-only access for companions and health per role.

## Options considered

| Option                                                         | Why not chosen                                                       |
| -------------------------------------------------------------- | -------------------------------------------------------------------- |
| A. A MeshCore stack written from scratch                       | Duplicates openHop's crypto, routing and room-server work            |
| B. Fork openHop                                                | Drifts from upstream; fixes stop flowing both ways                   |
| C. Wait for MeshCore's own virtual-node framework              | Not started; no date                                                 |
| **D. Thin layer on a pinned openHop Core, fixes sent upstream** | **Chosen**                                                           |

## Decision

| Part         | Rule                                                                                         |
| ------------ | -------------------------------------------------------------------------------------------- |
| Language     | Python 3.11 or later, matching openHop Core (3.10+) and Raspberry Pi OS (3.11)              |
| Engine       | openHop Core, pinned to an exact version, added when the radio switch is built               |
| Our code     | Role lifecycle, airtime budget, loopback, health and settings only                           |
| Upstream     | Anything that belongs in openHop goes there as a pull request, not into a fork               |
| Site data    | None in this repo: no locations, keys, node names or people; each deployment keeps its own settings file outside the repo |
| Quality      | ruff (format and lint), mypy strict, pytest, hashed lockfile, CI on every pull request       |
| Licence      | MIT, matching MeshCore and openHop                                                           |
