# Release process

**Status:** Approved (D5/D6, 2026-11-22). Versioning is defined in
[architecture.md §7](architecture.md#7-versioning).

## Channels

| Channel | APT suite | Who | Contents |
|---|---|---|---|
| testing | `trixie-testing` | Linbox team, early adopters | Every merged package change, after CI |
| stable | `trixie` | All users, shipped laptops | Packages promoted unchanged from testing |

Debian's own archive (`deb.debian.org`, `security.debian.org`) is never mirrored
or filtered. Users get Debian security updates directly from Debian. Linbox suites are unrelated to Debian's own "testing" distribution.

## Package flow

1. A PR bumps the package version in `debian/changelog`. CI tests the
   repository tooling end to end (`shellcheck`, `tests/apt/test-repo`).
2. On merge into `main`, CI builds every package and publishes new versions to
   **testing**. An unchanged version with changed content fails the job.
   Details: [apt-repository.md](apt-repository.md).
3. Validation: a fresh VM install plus an upgrade from the current stable,
   then `linbox doctor`, plus a manual check for desktop-visible changes.
   CI's `upgrade-test` job upgrades from `main` in every PR that changes
   packages. For the upgrade from stable, run the **ISO** workflow by hand
   (Actions → **ISO** → *Run workflow*) with *upgrade_from* set to the commit or
   tag that stable was promoted from.
4. **Promote** the package to stable by copying it without rebuilding (the
   APT workflow's manual run). Record it in the channel changelog.
5. **Rollback** means uploading a higher version that reverts the change.
   We never delete a published version.

## Moving the Debian snapshot

PR and release builds use the Debian snapshot in the manifest. The nightly ISO
([tests/README.md](../tests/README.md)) runs every ISO test with the newest
Debian packages. To move the snapshot, open a PR that sets `base.snapshot` (and
`security_mirror`, `mirror`, `build.image` with it) to the date of a nightly that
passed.

## ISO releases

1. Freeze: stable contains the intended package set.
2. Build the ISO from a tagged commit (`release/1.0-previewN`). CI produces
   the ISO, SHA256SUMS, build-info and manifest.
3. Release checklist (in a `tests/` doc):
   - UEFI + Secure Boot install in a VM
   - install on at least one supported laptop
   - upgrade from the previous release
   - offline install
4. Publish:
   - signed `SHA256SUMS` (Linbox release key)
   - release notes covering changes, known issues, supported hardware and
     upgrade notes
   - git tag
5. Failures found after release go into the release notes' known-issues list
   and are fixed through package updates. Re-spin the ISO only for
   installer or boot problems.

## Failure reporting

`linbox support` saves a **local** report in the user's home folder, with
user and host names, network names, addresses and serial numbers replaced, for
the user to review and attach. `sudo linbox support` adds the system's log.
`linbox hardware --report` does the same for hardware problems. Nothing is sent automatically (see
[security.md](security.md)).
