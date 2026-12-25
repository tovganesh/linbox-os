# Milestone plan

Each milestone ends in a **buildable, tested state**. Exit criteria are
checked by a person and recorded in the PR that closes the milestone. Decision
IDs (D1…) and risk IDs (R1…) refer to [architecture.md](architecture.md).

## M0 — Architecture and foundation (Phase 1) — done

- Architecture proposal, image-build comparison, hardware strategy, release
  and security policy, repo skeleton, image manifest pinned to a Debian
  snapshot.
- **Exit:** D4–D13 approved or amended. D1 (Debian 13), D2 (Wayland only)
  and D3 (KDE Plasma 6) are already decided.

## M1 — Build spike (Phase 2a) — done

- Linux build environment: a privileged Debian 13 container in CI, plus a
  local VM or WSL2 (R6).
- A minimal live-build config pinned to `snapshot.debian.org`. It contains
  Plasma 6 on Wayland (D3), Calamares, and **one trivial test package** from
  a local repo.
- Verify the open items:
  - Calamares in a Wayland-only live session
  - the display manager's Wayland greeter
  - Secure Boot with Debian's signed chain
- **Exit:** the M1 criteria in [image-build-options.md](image-build-options.md):
  - it boots with UEFI + Secure Boot in QEMU/OVMF
  - the Calamares install succeeds
  - the installed system contains the test package
  - two builds produce identical package manifests

## M2 — First bootable Linbox ISO (Phase 2b) — done

- Packages: `linbox-keyring`, `linbox-repository`, `linbox-base`,
  `linbox-branding` (first pass), `linbox-desktop-settings` (first pass),
  `linbox-desktop`, `linbox-installer-config`.
  Done: `linbox-keyring`, `linbox-repository`, `linbox-base` (OS
  identity, D7; zram swap), and `linbox-desktop` (the default edition's
  package selection, which replaced the M1 `linbox-spike` marker), and
  `linbox-installer-config` (Calamares: GRUB kept in `/EFI/debian`, deb822
  Debian sources with `non-free-firmware`, ext4 without a swap partition,
  first-pass branding, boot loader packages in a pool on the ISO for offline
  installs), and `linbox-branding` (first pass: wallpaper, lock screen,
  login and GRUB backgrounds, console banner and login message; boot menu
  named "Linbox OS GNU/Linux" while GRUB stays in `/EFI/debian`), and
  `linbox-desktop-settings` (first pass: Linbox logo on the About page and
  the SDDM login screen, default Konsole profile). Debian already enables the
  weekly `fstrim.timer`.
- `linbox-system` with `linbox version` and a read-only `linbox doctor`
  (repo health, disk, memory, failed units, network). Done.
- A Linbox APT repo (D5) with the `trixie-testing` channel: reprepro in CI,
  GitHub Pages at `apt.linbox.in` ([apt-repository.md](apt-repository.md)).
  Done, live since 2026-12-01.
- The ISO ships with build-info, SHA256SUMS and a package manifest.
- **Exit:** installs in a VM (UEFI and Secure Boot), boots to a branded
  Wayland session with no Xorg installed, `apt update && apt full-upgrade` is
  clean, and `linbox doctor` output is accurate. Tested on every ISO change by
  the `install-test` CI job (Calamares driven by keyboard in QEMU/OVMF, offline,
  then the installed system); encryption and other hypervisors are manual
  ([tests/README.md](../tests/README.md)). Met: the install test passed in CI
  (PR #10), and the wrap-up PR that closed M2 fixed what it turned up
  (`hwclock` for the installer's hardware-clock step, a Linbox `/etc/motd`).

## M3 — Developer experience (Phase 3) — in progress

- Developer Setup app and the four profiles, with progress, failure reporting,
  retry and uninstall notes.
  Done: the profile format and the `linbox-developer` command, with the four
  profiles (web, python, android, flutter) and VS Code as an option; the
  Developer Setup app (`linbox-developer-setup`), in the image. Uninstall
  deletes the profile's downloads unless asked to keep them (0.2.2).
- Wayland and Xwayland compatibility testing of the profile tools (R2):
  Android Studio + emulator, JetBrains IDEs, VS Code, Flutter.
  Done in CI (PR #17): VS Code, Android Studio and a Flutter Linux app run on
  Wayland with no extra settings. Still to test by hand: the Android emulator
  and other JetBrains IDEs.
- `linbox update` (pre-flight checks plus migrations), `linbox recovery` docs
  and helpers, a fuller `linbox doctor`.
  Done: `linbox update` and `linbox migrate` (the migration framework, with a
  boot unit and a per-user login unit), and unattended-upgrades for Debian
  security updates only. `linbox recovery`, with repairs for packages, startup
  and the Linbox repository ([recovery.md](recovery.md)). A fuller
  `linbox doctor`: dependencies, security updates, pending restart, startup,
  clock, disk health and battery wear.
- `linbox support`: a local, redacted report to attach to a bug. Done:
  personal details are replaced, and nothing is sent.
- **Exit:** each profile installs and uninstalls cleanly in a fresh VM, and a
  failure-injection test shows errors and lets the user retry. Met: the
  `install-test` CI job runs `tests/vm/profiles-test.py` on the system it has
  just installed (PR #15). Each profile is installed, checked and uninstalled
  with the command, then Developer Setup is driven in Plasma through a blocked
  download, Retry and uninstall. The first runs found uninstall leftovers
  (dependencies, apt marks, empty folders), fixed in linbox-developer 0.2.1.
  Still to do in M3: the hand tests above.

## M4 — Hardware validation (Phase 4)

- Test the ZeroBook, write the first hardware report, `linbox hardware`,
  `linbox-hardware` quirks, and the kernel/backports policy in practice (D10).
  Done: `linbox hardware` (devices, drivers, firmware errors, battery, the
  model's tested status, and `--report`), `linbox-hardware` with the
  database as JSON and a schema validator in CI, and `linbox hardware test`,
  a guided test that writes the model file and test report, and quirks
  (kernel parameters, modprobe options and packages per model, applied by the
  installer and on updates; packages only after asking). Next: the
  ZeroBook's DMI identifiers and tests, from `sudo linbox hardware test` run
  on it.
- Pick the first ThinkPad, Latitude and EliteBook generations and test them.
- Factory provisioning decision (D11).
- **Exit:** at least one model with every component in a non-`untested`
  state, and a published list of known limitations.

## M5 — Release engineering and Developer Preview (Phase 5)

- Testing → stable promotion, automated nightly ISO builds, VM install and
  upgrade tests in CI.
  Done: the install test (M2), and the upgrade test: an older Linbox OS,
  installed from its own ISO, is updated with `linbox update` to a PR's
  packages. Nightly ISO builds from `main` with the newest Debian packages,
  with failures reported in one GitHub issue.
- Btrfs + Snapper opt-in evaluation (D9). Trademark review done (D12).
- **Exit:** public **Linbox OS 1.0 Developer Preview 1**, with release notes,
  checksums and signed artefacts.
