# Requirement: health and echoes readable by another program

Status: agreed by the owner 2026-12-10.

## Purpose

High Charity's hc-radio, on the same host as another user, shows banshee-v's airtime used (its item 86) and the repeaters passing on banshee-v's packets (its item 85). It needs to read banshee-v's health file and echo log, and nothing else.

## Acceptance criteria

| #   | Criterion |
| --- | --------- |
| AC1 | The installer makes the group `banshee-v-read`; banshee-v's service joins it |
| AC2 | banshee-v writes the health file and the echo log as mode 640, group `banshee-v-read`; the echo log's `.1` copy keeps that mode. Keys, settings and every other file stay banshee-v's alone. With no such group, or banshee-v not in it, the files stay 600 |
| AC3 | README documents the stable contract: the health file's `airtime_used_s` and `airtime_limit_s`; the echo log's line format (`at`, `role`, `hops`, `repeater`, `rssi`, `snr`) and its rollover |
| AC4 | On the Pi: `service.echo_log = "/var/lib/banshee-v/echoes.jsonl"`, and `hc-radio` added to `banshee-v-read` |

## Engineering review

| Check | Answer |
| ----- | ------ |
| Best approach | One named group with read access to two files; no copies, no network |
| Security | Read-only; two files with no secrets; membership is set by root by hand |
| Cost | None |
| Load | None added; the echo log appends once a minute, as designed |
| Reversibility | `gpasswd -d hc-radio banshee-v-read`; the files go back to 600 for that reader |
| Risk | A reader joins the group only after its own restart |

Cost line: no cloud cost; no added load.
