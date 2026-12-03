# Tests

## Automated

### Packages (CI: `.github/workflows/apt.yml`, job `test`)

[`packages/test-packages`](packages/test-packages) runs in the pinned build
container:

- builds every package; `linbox-system` runs its unit tests
  (`packages/linbox-system/tests/`) during the build
- checks that every version already on `apt.linbox.in` is rebuilt byte for
  byte (one version, one binary)
- lintian, with no errors or warnings allowed
- installs `linbox-base` and its dependencies on Debian 13 and checks:
  - the OS identity (D7), with Debian's `os-release` diverted
  - GRUB keeps `/EFI/debian`
  - zram is sized as documented (half the RAM, at most 8 GiB, zstd), using
    zram-generator's test mode with a fake `/proc/meminfo`, and an `/etc`
    override wins
- checks `linbox version` and `linbox doctor` against dpkg, `/proc` and a
  deliberately broken keyring
- reinstalls, removes and purges the packages, and checks that Debian's
  `os-release` comes back byte for byte
- resolves `linbox-desktop` with apt (simulated, so Plasma is not
  downloaded): its dependencies bring Plasma on Wayland and SDDM with Xephyr
  but no Xorg server or `kwin-x11`; the image's package lists resolve with
  no Xorg, `xnest` or `zutty`; Konsole and Firefox can be left out

[`apt/test-repo`](apt/test-repo) tests the APT repository tooling with a
throwaway key (see [docs/apt-repository.md](../docs/apt-repository.md)).

### ISO (CI: `.github/workflows/iso.yml`)

| Job | What it proves |
|---|---|
| `lint` | Build scripts and hooks pass `shellcheck`; Python tools compile. |
| `build` (×2) | The ISO builds from the pinned Debian snapshot. The build fails if any Xorg component is installed (hook `9000-linbox-assert-no-xorg`). |
| `reproducibility` | Two independent builds of the same commit produce identical package manifests. |
| `boot-test` | [`vm/boot-test.py`](vm/boot-test.py) boots the ISO in QEMU/OVMF **with Secure Boot enforced**. It checks that the live user can log in over serial, that `linbox-desktop` is installed, that the OS identifies as Linbox OS, that `linbox version` reports this build, and that `linbox doctor` agrees with the system (failed units, memory, Secure Boot) and reaches `apt.linbox.in`. It also checks that `apt update` is clean and has no Linbox package to downgrade, that zram swap is active with the configured size and zstd, that `fstrim.timer` is enabled, that no Xorg packages or processes exist, and that SDDM autologin starts a Plasma **Wayland** session (`kwin_wayland`). It saves the serial log and a screenshot. |

## Manual (M1): install to disk with Calamares

Calamares has no unattended mode, so this step is manual for now.

1. Create a VM (UEFI, Secure Boot on, 4+ GB RAM, 30 GB disk). Use
   virt-manager with an `OVMF_CODE*.secboot.fd` firmware, Hyper-V Gen 2 with the
   "Microsoft UEFI Certificate Authority" template, or VirtualBox 7 with EFI and
   Secure Boot.
2. Boot the ISO and open **Install Debian** (Calamares) from the desktop.
   Use the default erase-disk partitioning.
3. Reboot into the installed system and run these commands. Record the
   results in the M1 PR:
   ```sh
   dpkg -l linbox-desktop linbox-base                             # Linbox packages reached the target
   dpkg -l | grep -E 'xserver-xorg|live-boot'                     # expect: none
   loginctl show-session "$XDG_SESSION_ID" -p Type                # expect: Type=wayland
   mokutil --sb-state 2>/dev/null || sudo dmesg | grep -i 'secure boot'
   sudo apt update && apt list --upgradable                       # repo health
   ```
