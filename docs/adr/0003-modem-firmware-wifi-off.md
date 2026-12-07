# ADR 0003: The radio's modem firmware is built with Wi-Fi off

|        |            |
| ------ | ---------- |
| Status | Accepted   |
| Date   | 2026-12-07 |

## Context

openhop_modem's released Heltec V4 images always have Wi-Fi on. With no saved network, the board opens an open setup hotspot (`openHop-Modem-XXXX`) with an unauthenticated page that can set its Wi-Fi and network token. A radio that banshee-v drives over USB needs none of that, and anyone nearby could use it to take the radio over.

## Options considered

| Option                                                                     | Why not chosen                                                                                                                                                           |
| -------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| A. Released image, joined to the home Wi-Fi with a token                   | The hotspot reopens whenever the home Wi-Fi is down at boot (after a power cut the router is slower than the board); the modem is then reachable on the home network too |
| B. Released image, left without Wi-Fi                                      | The open hotspot stays up for good                                                                                                                                       |
| **C. Build the released source with `has_wifi = false` for the V4 boards** | **Chosen**                                                                                                                                                               |

## Decision

| Part               | Rule                                                                                                                                                                                         |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Source             | openhop_modem tag `v1.4.2`, pinned to commit `589f3f49`; the build fails if the tag moves                                                                                                    |
| Change             | Only `.has_wifi = true` becomes `false` in the `heltec_v4`, `heltec_v42` and `heltec_v43` board files; the build fails if that line is not found exactly once                                |
| Build              | `firmware/build-usb-only.sh` with openHop's own build tool and PlatformIO 6.2.0, in the `modem-firmware` CI job; images and `SHA256SUMS.txt` kept as a 90-day artifact and rebuilt on demand |
| Check on the board | After flashing, no `openHop-Modem-...` network is visible from a phone                                                                                                                       |
| Updates            | Each new openHop release: change the pinned tag and commit, rebuild, flash through the same runbook                                                                                          |

Cost line: GitHub Actions minutes, free for a public repository; nothing at run time.
