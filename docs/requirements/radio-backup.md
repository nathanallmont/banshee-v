# Requirement: radio backup, verify and restore

Status: proposed, awaiting the owner. Backlog item 7.

## Purpose

Move a MeshCore radio into banshee-v, and roll one back, without High Charity. Replaces High Charity's meshcore.js tool, with the same backup file.

## Acceptance criteria

| #   | Criterion                                                                                                                                        |
| --- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| AC1 | One command, `banshee-v-radio-backup backup, verify or restore`, for a radio on USB (any port name: COM3, /dev/ttyACM0) or a companion on host:port |
| AC2 | Backup saves identity, name, radio settings, location, other settings, channels and contacts in the version 2 form the importer reads            |
| AC3 | The backup file is new and readable by its owner only; an existing file is never replaced                                                        |
| AC4 | Verify names what differs (identity, name, settings, channels, missing contacts), never the values                                               |
| AC5 | Restore writes a backup onto a radio on USB, waits for it to save, then verifies; refused over the network and for power above 10               |
| AC6 | The whole backup is checked before anything is sent; a refused step is named and stops the restore                                              |
| AC7 | No secret is ever printed; the tool never transmits                                                                                              |
| AC8 | Tried on a real MeshCore radio (backup, restore, verify) before release                                                                          |

## Edge cases the tests must cover

| Case                                  | Expected                         |
| ------------------------------------- | -------------------------------- |
| A damaged or unreadable backup        | Refused, nothing sent            |
| Power above 10 in the backup          | Refused, nothing sent            |
| A radio that won't export its key     | Says so; no file written         |
| A push frame mid-answer               | Skipped                          |
| The radio refuses a step              | That step named; restore stops   |
| Restore to host:port                  | Refused                          |

## Engineering review

| Check          | Answer                                                                                   |
| -------------- | ---------------------------------------------------------------------------------------- |
| Best approach  | Python on pyserial, already a dependency; same file format, so old backups still work    |
| Security       | The file holds the private key: owner-only, never printed; restore capped at power 10    |
| Cost           | None                                                                                     |
| Load           | Runs only when called; nothing on the air                                                |
| Reliability    | Every answer has a timeout; restore ends with a verify                                   |
| Reversibility  | A separate command; nothing runs unless called                                           |

Cost line: no cloud use; no running load.
