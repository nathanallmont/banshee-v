# Requirement: banshee-v advert marker

Status: proposed, awaiting the owner. Backlog item 12.

## Purpose

Anyone on the mesh can tell that a node is a banshee-v virtual device, and so that its packets came from one. Only adverts can carry it: other packets are encrypted, but each names its sender, so a marked advert identifies all of that node's packets.

## Acceptance criteria

| #   | Criterion                                                                                                                                  |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| AC1 | Every advert from a banshee-v role (companion, room server, repeater) carries MeshCore's feature 2 flag with the 2-byte value `0x5642`     |
| AC2 | The marker is inside the signed part of the advert, so it cannot be copied onto another node's advert without breaking its signature      |
| AC3 | MeshCore apps and firmware read a marked advert as before: name, type, location and key unchanged (tested with meshcore.js)               |
| AC4 | banshee-v recognises marked adverts it hears and keeps the marked nodes' keys; its repeater never relays a packet from a marked node      |
| AC5 | The marker is documented in the README, so observers and map tools can read it                                                           |

## Edge cases the tests must cover

| Case                                       | Expected                         |
| ------------------------------------------ | -------------------------------- |
| An unmarked advert                         | Not a banshee-v node             |
| Feature 2 set with another value           | Not a banshee-v node             |
| A marked advert with a bad signature       | Ignored                          |
| An advert with location and the marker     | Both read correctly              |
| A packet from a marked node, at the repeater | Not relayed                    |

## Engineering review

| Check           | Answer                                                                                                                            |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Best approach   | MeshCore's own spare advert field; openHop's advert builder already takes a feature 2 value. No new packets, no extra airtime     |
| Security        | Tells the mesh a node runs banshee-v; nothing secret. Signed, so it cannot be forged onto someone else's node                     |
| Cost            | None                                                                                                                              |
| Load            | 2 more bytes per advert                                                                                                           |
| Infrastructure  | Room servers and repeaters run openhop_repeater, a separate program: it needs a way to set feature 2 (setting or upstream change) |
| Reliability     | A role that cannot add it still runs, unmarked                                                                                    |
| Reversibility   | Remove the value; adverts go back to unmarked at the next advert                                                                 |
| Risk            | MeshCore may give feature 2 a meaning later; then the marker moves                                                               |

Cost line: no cloud use; 2 bytes per advert; home server load not measured.
