# Requirement: banshee-v releases on GitHub

Status: agreed by the owner 2026-12-10.

## Purpose

Anyone can install a known version of banshee-v from GitHub without cloning the repository, and check that what they downloaded is what CI built. Release 0.1.0 has notes only; from 0.2.0 each release carries built files.

## Acceptance criteria

| #   | Criterion                                                                                                                                                                  |
| --- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AC1 | Pushing a tag `vX.Y.Z` makes CI build and publish a GitHub Release `banshee-v X.Y.Z`; nothing is published by hand                                                       |
| AC2 | The release carries: the install bundle `banshee-v-X.Y.Z.tar.gz` (the repository at the tag: code, locks, `deploy/`), the Python package `banshee_v-X.Y.Z-py3-none-any.whl`, and `SHA256SUMS` for both |
| AC3 | Each file has a GitHub build attestation, so `gh attestation verify <file> --repo nathanallmont/banshee-v` proves CI built it from that tag                              |
| AC4 | The release is refused unless the tag matches `pyproject.toml`'s version, `CHANGELOG.md` has that version's section, and every CI check passes at the tag               |
| AC5 | The release notes are that version's `CHANGELOG.md` section                                                                                                               |
| AC6 | README "Install and update" shows: download the bundle, check it (`sha256sum -c`, `gh attestation verify`), unpack, run the installer                                     |
| AC7 | The first release made this way is 0.2.0, covering everything in "Unreleased" today; it is tried on the Pi from the downloaded bundle before it is announced              |

## Edge cases the tests must cover

| Case                                       | Expected                    |
| ------------------------------------------ | --------------------------- |
| Tag differs from `pyproject.toml` version  | No release                  |
| No changelog section for the version       | No release                  |
| A CI check fails at the tag                | No release                  |
| The same tag pushed again                  | Refused; a release is never replaced |
| Bundle unpacked and installed              | Same result as a repository copy |

## Engineering review

| Check          | Answer                                                                                                                                                           |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Best approach  | A GitHub Actions workflow on version tags; GitHub's own release and attestation tools. GitHub has no Python package registry, and PyPI refuses banshee-v while it depends on a fork's download link |
| Security       | Built only by CI from the tag; checksums and attestations let anyone check a download. The workflow gets write access to releases only, and only on tags          |
| Cost           | None: public repository, GitHub Actions and releases are free                                                                                                   |
| Load           | None on the Pi                                                                                                                                                   |
| Infrastructure | One new workflow, `.github/workflows/release.yml`; the build tool pinned with hashes in `requirements-dev.lock`                                                  |
| Reliability    | A failed check publishes nothing; a published release is never overwritten                                                                                     |
| Reversibility  | A bad release can be marked as a pre-release or deleted by the owner; the tag stays                                                                             |
| Risk           | The bundle depends on GitHub for the forked openHop and the guest program at install time, as installs do today                                                  |

Cost line: no cloud cost; no added load; home server not measured.

## As built

| AC | Where |
| --- | --- |
| AC1 | `.github/workflows/release.yml`, on tags `v*` |
| AC2 | The workflow's bundle (`git archive` at the tag, checked to equal the checkout), package (`python -m build`, installed and imported) and checksum steps |
| AC3 | `actions/attest-build-provenance` on the bundle and the package |
| AC4 | `ci.yml` runs first as a called workflow; `scripts/release_check.py` (tests: `tests/test_release_check.py`); an existing release stops the run |
| AC5 | `scripts/release_check.py` writes the changelog section as the notes |
| AC6 | README "Install and update" |
| AC7 | Done 2026-12-10: 0.2.0 released by CI, downloaded on the Pi, checksum OK (attestations checked on the PC; the Pi has no `gh`), installed, all roles running |
