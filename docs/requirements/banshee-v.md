# Requirement: banshee-v

Status: agreed (first user's approval, 2026-12-07). Architecture: ADR 0001.

## Purpose

Run several MeshCore roles as software on one LoRa radio, each with its own identity and keys, and manage them like virtual machines: list, start, stop, restart, with one shared airtime budget and health per role.

## Acceptance criteria

| #    | Criterion                                                                                                                                         | Slice |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------- | ----- |
| AC1  | One service owns the radio; no role opens it                                                                                                      | 2     |
| AC2  | Every received packet reaches every running role once, with its RSSI and SNR                                                                     | 2     |
| AC3  | A packet sent by one local role reaches every other local role, marked local, without a second transmission; never back to its sender           | 2     |
| AC4  | One transmit queue; one packet on the air at a time; listen-before-talk on                                                                        | 2     |
| AC5  | **Airtime budget:** all roles together stay under a configured fraction of any rolling window (e.g. 10% of an hour), each role under its own share; a packet over budget is refused with when it may go, never sent | **1** |
| AC6  | Time on air worked out from the LoRa settings and packet length by the Semtech formula, not guessed                                               | **1** |
| AC7  | Each role has its own key pair, kept in the deployment's settings directory (mode 600), never in the repo or logs; first public-key byte unique   | 3     |
| AC8  | Companion ports listen on `127.0.0.1` unless the settings say otherwise                                                                           | 3     |
| AC9  | Roles listed, started, stopped and restarted one at a time; a role's crash does not stop the radio switch                                         | 3     |
| AC10 | Health per role: up, last packet in and out, airtime used; a role silent past its limit is flagged stale                                         | 3     |
| AC11 | No site data in the repo (locations, keys, node names, people)                                                                                    | all   |

## Edge cases the tests must cover (slice 1)

| Case                                                     | Expected                                                    |
| -------------------------------------------------------- | ----------------------------------------------------------- |
| Shares adding up to more than the total                  | Refused at start                                            |
| Share or total zero, negative, NaN or infinite           | Refused at start                                            |
| Unknown role                                             | Refused                                                     |
| Airtime zero, negative, NaN or infinite                  | Refused                                                     |
| A packet longer than the role's whole share              | Refused as never possible, not "wait"                       |
| Budget used up                                           | Refused with the seconds until enough expires               |
| Window passes                                            | Old use expires and the budget returns                      |
| Clock goes backwards                                     | Monotonic clock only; a backwards step never frees budget   |
| LoRa settings out of range (SF, bandwidth, coding rate)  | Refused                                                     |
| Payload empty or over 255 bytes                          | Refused                                                     |
