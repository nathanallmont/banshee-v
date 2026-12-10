# Requirement: the installer sets up room servers and repeaters

Status: draft for the owner's agreement (2026-12-10). Backlog item 5 (was High Charity 79).

## Purpose

Room servers and repeaters run openhop_repeater, a separate program, in its own Python environment. On the Pi it was installed by hand as `/opt/banshee-v/room-venv`, and each deploy that changes it needs a hand step. The installer should set it up and keep it at the pinned version, on any host, so a deploy is one command.

## Acceptance criteria

| #   | Criterion                                                                                                                                                                        |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AC1 | `deploy/install.sh` creates `/opt/banshee-v/guest-venv` and installs openhop_repeater and its dependencies exactly as `deploy/guest.lock` pins them (renamed from `room-server.lock`) |
| AC2 | Running the installer again brings the guest program to the pinned versions, so every deploy updates it with no hand step                                                         |
| AC3 | The room-server and repeater templates are copied to `/etc/banshee-v` only when missing; one already there is never replaced                                                     |
| AC4 | On a host with the old `/opt/banshee-v/room-venv`: settings commands that use it are changed to `guest-venv` (the previous settings kept as `banshee-v.toml.before-guest-venv`), and the old folder is removed once the service runs from the new one |
| AC5 | Without `git` (needed to fetch the pinned openhop_repeater), the installer stops before changing anything and says what to install                                              |
| AC6 | README and the deploy notes describe one install and one deploy command; no hand steps for guests remain                                                                          |

## Edge cases the tests must cover

| Case                                         | Expected                                         |
| -------------------------------------------- | ------------------------------------------------ |
| Fresh host                                   | guest-venv made, both templates copied           |
| Templates already there, edited              | Left alone                                       |
| Old room-venv and settings that use it       | Settings rewritten with a backup; room-venv gone |
| Settings with no guest roles                 | guest-venv still made, settings untouched        |
| Run twice                                    | Same result; nothing duplicated                  |
| No git                                       | Stops first, nothing changed                     |

## Engineering review

| Check          | Answer                                                                                                                                      |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| Best approach  | Extend the existing installer; one lock file for the guest program, as CI already pins it                                                   |
| Security       | The guest lock can't use hashes for openhop_repeater (pip can't hash a git source); its exact commit is pinned instead. Other packages stay version-pinned |
| Cost           | None                                                                                                                                        |
| Load           | None at run time; a deploy takes a minute longer when the guest program changes                                                             |
| Infrastructure | Needs `git` and `python3-venv` on the host                                                                                                  |
| Reliability    | The settings rewrite keeps a backup; the old folder goes only after the service starts from the new one                                    |
| Reversibility  | Restore `banshee-v.toml.before-guest-venv` and reinstall the old lock                                                                       |
| Risk           | A bad guest install stops room servers and repeaters; the installer checks the program starts (`--help`) before switching                   |

Cost line: no cloud use; no added load; home server not measured.
