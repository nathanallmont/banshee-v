# banshee-v

A hypervisor for MeshCore: run several MeshCore nodes (a companion, a room server and a repeater) as software on one LoRa radio, each with its own identity and keys, managed like virtual machines on a host.

Product page: https://high-charity.vercel.app/banshee-v

| Layer        | What                                                                                                                                  |
| ------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| Radio        | A LoRa board flashed as a raw modem ([openhop_modem](https://github.com/openhop-dev/openhop_modem) or MeshCore's KISS modem)          |
| Radio switch | [openHop Core](https://github.com/openhop-dev/openhop_core): one owner of the radio, every packet to every role, one transmit queue   |
| Roles        | openHop identities, one key pair each                                                                                                 |
| banshee-v    | Role lifecycle (start, stop, restart), one shared airtime budget with a share per role, loopback between local roles, health per role |

## What it does today

| Feature      | What                                                                                                             |
| ------------ | ---------------------------------------------------------------------------------------------------------------- |
| Nodes        | Companion (for the MeshCore app), room server and repeater, each with its own keys and name                      |
| Airtime      | One legal budget (e.g. 10% of a rolling hour) shared out per node; a packet over budget waits, never goes out    |
| Repeater     | Relays other nodes' packets once each; never repeats anything banshee-v's own nodes sent                         |
| Admin screen | Sign in from a browser on the home network: live tiles per node, add or remove nodes, shares, presets, passwords |
| App settings | Settings changed from the MeshCore app on a room server or repeater are kept across restarts                     |
| Phone access | A companion can accept the MeshCore app from listed phone addresses on the home network                          |

Status: live on one home radio, a Heltec V4 on a Raspberry Pi. Packaging for other people is planned. Design: `docs/design/admin-screen.md`; requirements: `docs/requirements/`.

## Why

MeshCore runs one role per board today ([its roadmap](https://github.com/meshcore-dev/MeshCore) lists virtual nodes as not started). openHop already hosts several identities on one radio; banshee-v adds the management layer on top and sends fixes upstream rather than forking.

## Requirements

Python 3.11 or later. See `docs/requirements/` and `docs/adr/`.

## Licence

MIT, matching MeshCore and openHop. See `LICENSE`.
