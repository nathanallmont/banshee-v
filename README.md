# banshee-v

A hypervisor for MeshCore: run several MeshCore roles (companion, room server, later repeater and bot) as software on one LoRa radio, each with its own identity and keys, managed like virtual machines on a host.

| Layer            | What                                                                                                                     |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------ |
| Radio            | A LoRa board flashed as a raw modem ([openhop_modem](https://github.com/openhop-dev/openhop_modem) or MeshCore's KISS modem) |
| Radio switch     | [openHop Core](https://github.com/openhop-dev/openhop_core): one owner of the radio, every packet to every role, one transmit queue |
| Roles            | openHop identities, one key pair each                                                                                    |
| banshee-v        | Role lifecycle (start, stop, restart), one shared airtime budget with a share per role, loopback between local roles, health per role |

Status: live on one home radio. An optional admin screen (`[admin]` in the settings) runs and changes everything from a browser on the home network; see `docs/design/admin-screen.md`.

## Why

MeshCore runs one role per board today ([its roadmap](https://github.com/meshcore-dev/MeshCore) lists virtual nodes as not started). openHop already hosts several identities on one radio; banshee-v adds the management layer on top and sends fixes upstream rather than forking.

## Requirements

Python 3.11 or later. See `docs/requirements/` and `docs/adr/`.

## Licence

MIT, matching MeshCore and openHop. See `LICENSE`.
