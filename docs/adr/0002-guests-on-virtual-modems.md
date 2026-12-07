# ADR 0002: Run openHop applications as guests on virtual modems

|        |            |
| ------ | ---------- |
| Status | Accepted   |
| Date   | 2026-12-07 |

## Context

The room server is not in openHop Core. It lives in openhop_repeater (not on PyPI), spread across its room-server, login, text, ACL and storage modules (about 3,400 lines) that change often. openhop_repeater can run in `monitor` mode (no repeating; its room servers still send) and can use a network modem (`modem_tcp`) as its radio.

## Options considered

| Option                                                                                       | Why not chosen                                                    |
| -------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| A. Import openhop_repeater's room-server modules into banshee-v                              | Couples us to its internals; breaks with its frequent changes      |
| B. Write our own room server on openHop Core                                                 | Duplicates about 3,400 lines (ADR 0001)                           |
| C. Wait for the room server to move into openHop Core                                        | No date; proposed upstream instead                                |
| **D. banshee-v serves a virtual modem per guest; openhop_repeater runs unmodified on it**    | **Chosen**                                                        |

## Decision

| Part          | Rule                                                                                                                                         |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Two role kinds | **In-process** roles (e.g. the companion) run on a virtual radio inside banshee-v. **Guest** roles are separate openHop processes on a virtual modem |
| Virtual modem | banshee-v speaks openHop's modem protocol on `127.0.0.1`, one port and token per guest; every guest packet goes through the switch, budget and queue |
| Room server   | openhop_repeater, pinned to an exact release, in `monitor` mode with its own repeater adverts off; only the room identity sends              |
| Lifecycle     | banshee-v starts, stops and restarts each guest process and reads its health like any role                                                  |
| Upstream      | Moving the room server into openHop Core is proposed to openHop; if it lands, it can become an in-process role                              |

## Consequences

| Effect   | Detail                                                                                   |
| -------- | ---------------------------------------------------------------------------------------- |
| Good     | Any openHop application can be a guest, unchanged, exactly like a VM on a virtual NIC     |
| Cost     | One extra process per guest (memory not measured); the modem protocol server to maintain |
| Risk     | The modem protocol changes; pinned versions and contract tests against openHop's client  |
