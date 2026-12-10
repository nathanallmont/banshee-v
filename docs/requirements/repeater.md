# Requirement: repeater role

Status: agreed (owner, 2026-12-09). Builds on the guest role (ADR 0002) and the room server.

## Purpose

A third node on the same radio that relays other nodes' packets to extend the mesh, under its own airtime share, without spending airtime on anything banshee-v itself sent.

## Acceptance criteria

| #    | Criterion                                                                                                                                                              |
| ---- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AC1  | Add role on the admin screen offers Repeater: a name, a node name and an airtime share; admin and guest passwords as for the room server                                |
| AC2  | It runs openHop Repeater, unmodified, with repeating on, as a guest on its own virtual modem                                                                             |
| AC3  | It relays other nodes' packets only: never a packet first sent by one of this banshee-v's own roles, and never one from another banshee-v node (once the marker exists) |
| AC4  | No loops: a packet it has already relayed is not sent again within ten minutes; anything outside its send rule is refused and counted                                    |
| AC5  | It sends under its own airtime share; when that is used up it waits, and the other roles still send from their own shares                                               |
| AC6  | It adverts as a repeater, by flood, at the interval set on its tile (12 hours by default), under its own key and name                                                    |
| AC7  | Its tile shows packets relayed and refused and airtime used this hour, and it is flagged when stale                                                                     |
| AC8  | If it crashes, the companion and room server keep running                                                                                                               |
| AC9  | Measured live for 24 hours (memory, disk writes, airtime) before release; rollback written and tried                                                                     |

## How own packets are recognised

The switch keeps a short record (ten minutes) of a fingerprint of every packet's payload that any role except a repeater sends. A relayed copy keeps the same payload and only gains path bytes, so the repeater's send rule refuses any packet whose payload fingerprint is in that record. This covers group messages too, which carry no sender.

Other banshee-v nodes are recognised by the advert marker (item 12, docs/requirements/advert-marker.md): their adverts and anonymous requests are not relayed; packets that name their sender by one byte only cannot be told apart.

## Edge cases the tests must cover

| Case                                                                  | Expected                    |
| --------------------------------------------------------------------- | --------------------------- |
| A relayed copy of the companion's or room's packet, with a longer path | Refused, counted            |
| A relayed copy of another node's message                              | Sent                        |
| The same relay twice within ten minutes                               | The second refused          |
| The same relay after ten minutes                                      | Sent                        |
| An unparsable packet                                                  | Refused                     |
| The repeater's own advert                                             | Sent                        |
| Its share used up                                                     | Refused with a wait; others still send |
| The repeater process exits                                            | Role crashed; others running |
