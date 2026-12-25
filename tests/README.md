# Tests

## Automated

### Packages (CI: `.github/workflows/apt.yml`, job `test`)

[`packages/test-packages`](packages/test-packages) runs in the pinned build
container:

- builds every package; `linbox-system` runs its unit tests (doctor, update
  planning and confirmation, migrations)
  (`packages/linbox-system/tests/`) during the build
- checks that every version already on `apt.linbox.in` is rebuilt byte for
  byte (one version, one binary)
- lintian, with no errors or warnings allowed
- installs `linbox-base` and its dependencies on Debian 13 and checks:
  - the OS identity (D7), with Debian's `os-release` diverted
  - GRUB keeps `/EFI/debian`, and its menu says "Linbox OS GNU/Linux"
    (`GRUB_DISTRIBUTOR` read as `grub-install` and `grub-mkconfig` read it)
  - `linbox-branding` selects the Linbox desktop-base theme, every image that
    follows it exists, `/etc/issue` is displaced, `/etc/motd` is Linbox's,
    and `hwclock` is installed
  - zram is sized as documented (half the RAM, at most 8 GiB, zstd), using
    zram-generator's test mode with a fake `/proc/meminfo`, and an `/etc`
    override wins
  - unattended-upgrades is on, for Debian security updates only
- checks `linbox version` and `linbox doctor` against dpkg, `/proc` and a
  deliberately broken keyring, that `linbox hardware test` writes a model file that
  validates, that `linbox hardware quirks` writes nothing for an unknown model and
  the validator refuses bad quirks, and that `linbox hardware` reads the hardware
  database and lists every PCI device; validates the hardware database, and
  checks that the validator rejects a broken model file
- runs `linbox update` for real: it refuses without root, stops before apt
  runs when a pre-flight check fails, and otherwise leaves nothing to upgrade;
  test migrations show that a first run only records them, that later ones
  run once (system ones as root, user ones as the user), and that
  `linbox_backup` keeps a copy of what a migration changes
- reinstalls, removes and purges the packages, and checks that Debian's
  `os-release`, `/etc/issue`, `/etc/motd` and the desktop-base theme come
  back byte for byte, and that an admin's own `/etc/motd` is never replaced
- installs `linbox-desktop-settings` with Debian's SDDM theme and the part of
  Plasma it needs (no Recommends), and checks that SDDM's default theme is
  Linbox's, that SDDM's own greeter loads it without QML errors (its test mode
  on Qt's offscreen platform), and that Plasma's config cascade (`kreadconfig6`)
  gives the Linbox About logo and Konsole profile; removing it restores
  Debian's About file and login theme
- resolves `linbox-desktop` with apt (simulated, so Plasma is not
  downloaded): its dependencies bring Plasma on Wayland and SDDM with Xephyr
  but no Xorg server or `kwin-x11`; the image's package lists resolve with
  no Xorg, `xnest` or `zutty`; Konsole and Firefox can be left out
- checks `linbox-installer-config` unpacked
  ([`packages/check-calamares-config.py`](packages/check-calamares-config.py)):
  - every Calamares config is valid YAML, and every installer step is a module
    Calamares ships or a Linbox helper
  - GRUB stays in `/EFI/debian` (Secure Boot)
  - ext4, swap none or a swap file
  - Linbox branding with no log upload
  - its helpers, run against a scratch root, write deb822 Debian sources with
    `non-free-firmware` and keep the Linbox source
- purges `linbox-system`: the system migration state and units go, users'
  migration state stays
- `linbox-developer` (its unit tests run at build time: the profile format, plans,
  install, retry, licenses, uninstall, and the root helper's package records):
  - the four shipped profiles load, and every Debian package they name resolves
  - the shipped Microsoft key has the fingerprint the profiles pin, and the
    polkit action allows only the helper, for administrators
  - a test profile installs for real as a user, with the helper run through
    `sudo` and a download served over HTTPS from a local server; a bad download
    fails the step, and the same command retries from it
  - uninstall removes the new package, the tool, its link and its `.bashrc`
    block, and keeps a package the system already had; purge removes only the
    helper's state
  - Developer Setup (the app, offscreen) installs and uninstalls the same test
    profile through the command, and apt's output reaches its Details; its
    menu entry passes `desktop-file-validate`
  - the app's own unit tests (build time, offscreen, against a fake command):
    the window, plan and license prompts, progress, a failure and Retry, a
    crash, and uninstall
- `linbox-desktop` recommends Developer Setup

[`apt/test-repo`](apt/test-repo) tests the APT repository tooling with a
throwaway key (see [docs/apt-repository.md](../docs/apt-repository.md)).

### ISO (CI: `.github/workflows/iso.yml`)

| Job | What it proves |
|---|---|
| `lint` | Build scripts and hooks pass `shellcheck`; Python tools compile; the nightly issue reporter works against a stand-in for `gh` ([`ci/test-nightly-issue`](ci/test-nightly-issue)). |
| `build` (×2) | The ISO builds from the pinned Debian snapshot. The build fails if any Xorg component is installed (hook `9000-linbox-assert-no-xorg`). |
| `reproducibility` | Two independent builds of the same commit produce identical package manifests. |
| `boot-test` | [`vm/boot-test.py`](vm/boot-test.py) boots the ISO in QEMU/OVMF **with Secure Boot enforced**. It checks that the live user can log in over serial, that `linbox-desktop` is installed, that the OS identifies as Linbox OS, that `linbox version` reports this build, and that `linbox doctor` agrees with the system (failed units, memory, Secure Boot) and reaches `apt.linbox.in`. It also checks that `apt update` is clean and has no Linbox package to downgrade, that zram swap is active with the configured size and zstd, that `fstrim.timer` is enabled, that the Plasma wallpaper, login and GRUB backgrounds come from the Linbox theme, `/etc/issue` and `/etc/motd` are Linbox's and `hwclock` is installed, that the system and user migration units ran at boot and login, that SDDM's default theme, the About page logo and Konsole's default profile are Linbox's, that the installer is Linbox's Calamares config with the boot loader packages in the medium's package pool, that no Xorg packages or processes exist, and that SDDM autologin starts a Plasma **Wayland** session (`kwin_wayland`). It saves the serial log and a screenshot. |
| `install-test` | [`vm/install-test.py`](vm/install-test.py) installs the ISO to a blank 32 GB disk with Calamares and boots the installed system, in QEMU/OVMF **with Secure Boot enforced**. The installer is started from the live session's **Install Linbox OS** entry and driven with the keyboard (QEMU `sendkey`), with the shipped configuration plus two test presets ("Erase disk" pre-selected; the user's names fixed); the host name and password are typed. The network is unplugged during the install, so it runs offline. A serial getty is enabled on the target before the installer's own restart, so the test can log in. On the installed system it checks Secure Boot through `\EFI\debian\shimx64.efi`, the "Linbox OS GNU/Linux" boot menu, the OS identity, sudo, that no live, installer or Xorg packages remain, ext4 with `noatime` and no `discard`, zram-only swap, that the installer set the hardware clock, the Linbox `/etc/motd`, deb822 Debian sources with `non-free-firmware`, a clean `apt update` and simulated full upgrade, `linbox doctor` and failed units, that `linbox hardware` reads the database and finds drivers for the virtio devices, and `sudo linbox hardware --report` saves a private report without the host name, that the installer wrote no hardware quirk files for QEMU, that `sudo linbox support` saves a report only the user can read, without the host name, full name or machine ID, that the migration units ran, that `linbox update --check` is not blocked and unattended-upgrades takes only security updates, the Linbox SDDM theme, and that logging in on the SDDM login screen starts a Plasma **Wayland** session. It saves a screenshot of every installer page, the login screen and the desktop, the Calamares log and the serial log. |
| `recovery-test` | [`vm/recovery-test.py`](vm/recovery-test.py) tests `linbox recovery` in the `install-test` job, on a copy-on-write overlay of the installed disk. First it makes an extra NVMe drive report that it is failing, which `linbox doctor` must show. Then it breaks the system and checks the report and the repair each time: the Linbox repository file deleted and the keyring overwritten; packages unpacked but not configured, with dependencies missing; a package that can only be removed (`--yes` must refuse, a typed `yes` removes it); the initramfs and `grub.cfg` deleted, repaired on the running system; and deleted again, repaired from the live ISO with the steps in [docs/recovery.md](../docs/recovery.md). After each startup repair the system must boot to a login, with Secure Boot on. It saves a screenshot of rescue mode and the state of the root account. |
| `profiles-test` | [`vm/profiles-test.py`](vm/profiles-test.py) is the **M3 exit test**. It runs in the `install-test` job, on the disk `install-test.py --keep-disk` installed, with the network connected, so the profiles download from their real sources (about 4 GB). First the command, on the serial console (with a test-only sudoers entry and `--sudo`): it installs and uninstalls each profile in turn. Web is installed with VS Code, then python, then flutter, which installs android first. It checks that the tools run: `node` and `npm` in a new shell, `code` with its telemetry off, `uv` and `uvx`, Java 21, the Android Studio launcher and menu entry, `flutter` and `dart`. It checks that no profile installs an Xorg server, and that uninstalling android is refused while flutter needs it. After each uninstall the installed and manually installed packages, the files under `/etc/apt`, the files in the home directory (except caches and state) and `.bashrc`/`.profile` must match the fresh system. Files the tools made when they ran are listed in `results.json`, not failed. Then **Developer Setup in the real Plasma session**: it logs in on the SDDM screen, starts the app from KRunner and drives it with the keyboard. With `github.com` blocked in `/etc/hosts`, it installs web: the password is typed in **Plasma's polkit dialog**, the Debian packages are installed, and the fnm download fails. Then it unblocks `github.com`. **Retry** continues from that step without asking for the password again, and Uninstall puts the system back. Last, **the tools in the Plasma session (R2)**: flutter and android are installed again with VS Code, a new Flutter app is built for Linux, and VS Code, Android Studio and the Flutter app are started as from the menu. Each must start and connect to the display, Android Studio without its "Start Failed" error, and the Flutter app (GTK) must be native Wayland. At least 2 GiB of disk space must be free. Whether each runs on Wayland or through Xwayland is recorded in `results.json`, from the unix sockets its processes are connected to (`ss`). The Android emulator needs nested KVM and a system image, so it is tested by hand. It saves screenshots of each stage (plan, password dialog, failure, retry, uninstall, each R2 app) for a person to check, plus the command logs and the serial log. |
| `upgrade-base`, `upgrade-test` | [`vm/upgrade-test.py`](vm/upgrade-test.py) updates an older Linbox OS to the commit under test. `upgrade-base` builds the older version's ISO and installs it, both with that version's own scripts. It starts from `main` in a PR, or from the *upgrade_from* commit, tag or branch of a manual run. In a PR the jobs run only when packages, the hardware database or this test change. `upgrade-test` boots a copy of that disk with Secure Boot on, adds the new packages as a second APT source (test-only), changes two Linbox configuration files as a user would, and runs `sudo linbox update --yes`. It then checks that apt used that source, that every Linbox package of a fresh install is there in the new version, that a second update has nothing to do, and that no Xorg server came in. After a restart it checks Secure Boot, `linbox doctor`, `linbox recovery`, failed units and pending migrations, that the user's file and configuration changes are kept, that no other file of a Linbox package differs, and that logging in on the login screen starts Plasma on **Wayland**. When no package version changed, only Debian's updates are tested. It saves the output of `linbox update`, screenshots and the serial log. |

### Nightly ISO (CI: `.github/workflows/nightly.yml`)

Every night at 02:37 UTC the ISO workflow runs on `main` with the newest Debian packages
(`snapshot.debian.org` at 00:00 UTC that day) instead of the snapshot in the manifest. It
runs the same boot, install, recovery, profiles and upgrade tests, but builds the ISO once,
so `reproducibility` is skipped. The upgrade test starts from the commit before `main`,
built from the manifest's snapshot. A failure therefore means that something outside the
repository changed (Debian, `apt.linbox.in`, a developer tool's download), or that `main`
itself is broken.

[`tools/nightly-issue`](../tools/nightly-issue) reports failures in one GitHub issue with the
label `nightly-failure`: it opens the issue, adds a comment each night that fails, and closes
it when a night passes. Runs that someone cancels, or starts on another branch, are not
reported. GitHub turns off scheduled workflows in a public repository after 60 days without
activity; turn it on again under Actions → **Nightly ISO**.

To try one Debian date by hand, run the **ISO** workflow with *snapshot* set, or build
locally with `DEBIAN_SNAPSHOT` ([build guide](../docs/build-guide.md)).

## Manual: real hardware, other hypervisors, encryption

The `install-test` CI job covers a default install in QEMU. Check these by hand
before a release, and record the results in the PR:

1. Install in another UEFI + Secure Boot VM (Hyper-V Gen 2 with the
   "Microsoft UEFI Certificate Authority" template, or VirtualBox 7 with EFI
   and Secure Boot) or on a test laptop, offline, with the default
   erase-disk partitioning. The commands from `install-test.py` apply, for example:
   ```sh
   mokutil --sb-state                                             # expect: SecureBoot enabled
   sudo efibootmgr -v | grep -i debian                            # boot entry: \EFI\debian\shimx64.efi
   grep -m1 ^menuentry /boot/grub/grub.cfg                        # expect: 'Linbox OS GNU/Linux'
   loginctl show-session "$XDG_SESSION_ID" -p Type                # expect: Type=wayland
   linbox doctor                                                  # no failures
   ```
2. Look at what screenshots don't check: the login screen shows the whole
   "Linbox OS" logo once its controls fade, and System Settings > About this
   System shows the Linbox logo.
3. Repeat with **Encrypt system** ticked (LUKS); GRUB asks for the
   passphrase before the menu.
4. Wayland (R2), on a machine with KVM: install the android profile, let Android
   Studio download the SDK, then create and start an emulator. `ls -l /dev/kvm`
   must show the device. Note whether its window opens and takes input. Do the
   same with another JetBrains IDE, such as PyCharm, if one is at hand.
