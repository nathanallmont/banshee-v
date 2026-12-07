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

## Slice 2 design: the radio switch

| Part           | Rule                                                                                                                                                                       |
| -------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Real radio     | Any object with openHop's radio interface (`send`, `set_rx_callback`, `get_last_rssi`, `get_last_snr`), e.g. openHop's USB modem radio, which does listen-before-talk itself |
| Virtual radio  | One per role, with the same interface, so an unmodified openHop node runs on it (a virtual NIC). Received packets are passed with their own RSSI and SNR, never read later |
| Transmit       | Checked for size, then charged to the role's airtime budget, then queued; one worker sends one packet at a time in arrival order                                         |
| Budget charge  | Taken when queued and kept even if the send then fails (the air may have been used)                                                                                         |
| Loopback       | After a successful send, the packet goes to every other attached role, marked local, with RSSI 0 and SNR 0                                                                 |
| Queue          | Bounded (32 by default); full means refused, never unbounded memory                                                                                                        |

## Edge cases the tests must cover (slice 2)

| Case                                                     | Expected                                                         |
| -------------------------------------------------------- | ---------------------------------------------------------------- |
| Role sends an empty or over-255-byte packet              | Refused as invalid; not queued; no budget used                   |
| Radio delivers an empty or over-255-byte frame           | Dropped with a log line; no role sees it                         |
| Radio reports NaN or missing RSSI/SNR                    | Delivered with no signal reading, never NaN                      |
| One role's receive callback raises                       | Logged; every other role still gets the packet                   |
| Real radio send fails or raises                          | Result failed; no loopback; next packet still sent               |
| Queue full                                               | Refused as queue full                                            |
| Switch stopped with packets queued                       | Each ends as stopped; none sent after stop                       |
| Two roles send at once                                   | Sent one after the other, in order, never overlapping            |
| Same role attached twice, or a role with no budget share | Refused                                                          |
| Detached role                                            | Gets nothing more; its sends are refused                         |

## Slice 3 design: roles, keys, settings and health

Slice 3 is split: **3a** (this) is the code that manages roles; **3b** is the service on the host (systemd, watchdog, the real modem) and the room-server role.

| Part      | Rule                                                                                                                                                                       |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Settings  | One TOML file per deployment, outside the repo. Unknown keys, missing keys, duplicate role names or ports are refused at start (fail closed)                                |
| Keys      | One 32-byte seed file per role, created on first start with mode 600 and never overwritten; refused if it is the wrong size or readable by group or others; never logged |
| Identity  | First public-key byte unique across roles (MeshCore routes by it); refused at start otherwise                                                                              |
| Roles     | Each role runs as its own task on its own virtual radio; start, stop and restart one role at a time; a role that crashes is marked crashed and the others carry on          |
| Companion | openHop's companion and frame server, bound to `127.0.0.1` unless the settings name another address. The frame server can export the private key, so it must stay local |
| Health    | Per role: state, packets in and out, last in and out, airtime used, stale when running with nothing in or out for the stale limit                                         |

## Edge cases the tests must cover (slice 3a)

| Case                                              | Expected                                   |
| ------------------------------------------------- | ------------------------------------------ |
| Settings: unknown key, missing key, wrong type    | Refused with the key named                 |
| Two roles with the same name or the same port     | Refused                                    |
| Shares adding up to more than the total           | Refused (slice 1 rule)                     |
| Key file missing                                  | Created, mode 600, 32 random bytes         |
| Key file wrong size or open to others             | Refused; never overwritten                 |
| Two roles whose public keys share a first byte    | Refused at start                           |
| Role crashes                                      | Marked crashed; switch and other roles run |
| Start a running role, stop a stopped one          | No change                                  |
| Unknown role name                                 | Refused                                    |
| Role silent past the stale limit                  | Flagged stale in health                    |

## Slice 3b: the service and the room-server guest

| Part          | Rule                                                                                                                                         |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| 3b-1 Service  | `banshee-v --settings PATH`: loads settings, keys and roles, opens the real modem (USB or network), starts the switch and every role         |
| 3b-1 Radio    | Frequency and transmit power are required settings (no defaults), checked for range; the modem's own setting is used as written              |
| 3b-1 Watchdog | systemd `Type=notify`, `WatchdogSec`; the watchdog is fed only while the switch's sender is alive and the modem answers                       |
| 3b-1 Health   | Written atomically to a file in RAM (e.g. `/run/banshee-v/health.json`) at a set interval: roles, airtime, modem state                     |
| 3b-1 Stop     | SIGTERM stops roles, then the switch, then releases the modem                                                                                 |
| 3b-2 Guests   | Virtual modem per guest (ADR 0002); room server as an openhop_repeater guest                                                                   |

## Slice 4: easy setup (agreed with the first user, 2026-12-07)

| Part      | Rule                                                                                                                                                     |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Container | Main install: one image for arm64 and amd64; the radio reached over USB (Linux) or the network (any OS, the modem on Wi-Fi)                              |
| Native    | A scripted install (Python package plus systemd) for hosts that should not run Docker                                                                    |
| Wizard    | In the browser: a one-time setup code printed to the log, home network only, sign-in; find the radio, tick roles, a short wizard per role (name, airtime share capped at the total, passwords), keys made and never shown |
| Console   | Per role: state, stale, packets, airtime; start, stop, restart                                                                                           |
