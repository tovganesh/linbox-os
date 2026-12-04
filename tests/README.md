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
  - GRUB keeps `/EFI/debian`, and its menu says "Linbox OS GNU/Linux"
    (`GRUB_DISTRIBUTOR` read as `grub-install` and `grub-mkconfig` read it)
  - `linbox-branding` selects the Linbox desktop-base theme, every image that
    follows it exists, and `/etc/issue` is displaced
  - zram is sized as documented (half the RAM, at most 8 GiB, zstd), using
    zram-generator's test mode with a fake `/proc/meminfo`, and an `/etc`
    override wins
- checks `linbox version` and `linbox doctor` against dpkg, `/proc` and a
  deliberately broken keyring
- reinstalls, removes and purges the packages, and checks that Debian's
  `os-release`, `/etc/issue` and the desktop-base theme come back byte for
  byte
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

[`apt/test-repo`](apt/test-repo) tests the APT repository tooling with a
throwaway key (see [docs/apt-repository.md](../docs/apt-repository.md)).

### ISO (CI: `.github/workflows/iso.yml`)

| Job | What it proves |
|---|---|
| `lint` | Build scripts and hooks pass `shellcheck`; Python tools compile. |
| `build` (×2) | The ISO builds from the pinned Debian snapshot. The build fails if any Xorg component is installed (hook `9000-linbox-assert-no-xorg`). |
| `reproducibility` | Two independent builds of the same commit produce identical package manifests. |
| `boot-test` | [`vm/boot-test.py`](vm/boot-test.py) boots the ISO in QEMU/OVMF **with Secure Boot enforced**. It checks that the live user can log in over serial, that `linbox-desktop` is installed, that the OS identifies as Linbox OS, that `linbox version` reports this build, and that `linbox doctor` agrees with the system (failed units, memory, Secure Boot) and reaches `apt.linbox.in`. It also checks that `apt update` is clean and has no Linbox package to downgrade, that zram swap is active with the configured size and zstd, that `fstrim.timer` is enabled, that the Plasma wallpaper, login and GRUB backgrounds come from the Linbox theme and `/etc/issue` is Linbox's, that SDDM's default theme, the About page logo and Konsole's default profile are Linbox's, that the installer is Linbox's Calamares config with the boot loader packages in the medium's package pool, that no Xorg packages or processes exist, and that SDDM autologin starts a Plasma **Wayland** session (`kwin_wayland`). It saves the serial log and a screenshot. |

## Manual (M1/M2 exit): install to disk with Calamares

Calamares has no unattended mode, so this step is manual for now.

1. Create a VM (UEFI, Secure Boot on, 4+ GB RAM, 30 GB disk). Use
   virt-manager with an `OVMF_CODE*.secboot.fd` firmware, Hyper-V Gen 2 with the
   "Microsoft UEFI Certificate Authority" template, or VirtualBox 7 with EFI and
   Secure Boot. **Disconnect the VM's network**: the installer must work
   offline (its boot loader packages come from the ISO).
2. Boot the ISO and open **Install Linbox OS** from the desktop. Check that
   the installer shows Linbox OS branding and that the swap choices are "No
   swap" and "Swap to file". Use the default erase-disk partitioning.
3. Reboot (Secure Boot still on). The login screen should show the Linbox
   logo on the Linbox background, and after login, System Settings > About
   this System the Linbox logo. Reconnect the network, log in and run these
   commands. Record the results in the PR:
   ```sh
   cat /etc/os-release | grep -E '^(ID|PRETTY_NAME)='             # expect: linbox, Linbox OS
   dpkg -l linbox-desktop linbox-base | grep ^ii                  # Linbox packages reached the target
   dpkg -l | grep -E '^ii +(xserver-xorg|live-boot|calamares|linbox-installer-config) ' # expect: none
   loginctl show-session "$XDG_SESSION_ID" -p Type                # expect: Type=wayland
   mokutil --sb-state                                             # expect: SecureBoot enabled
   sudo efibootmgr -v | grep -i debian                            # boot entry: \EFI\debian\shimx64.efi
   grep -m1 ^menuentry /boot/grub/grub.cfg                        # expect: 'Linbox OS GNU/Linux'
   readlink -e /usr/share/sddm/themes/debian-theme               # expect: /usr/share/sddm/themes/linbox
   cat /etc/apt/sources.list.d/debian.sources                     # trixie, updates, security; non-free-firmware
   swapon --show                                                  # expect: /dev/zram0 only
   sudo apt update && sudo apt full-upgrade                       # clean, no errors
   linbox doctor                                                  # no failures
   ```
4. Optional: repeat with **Encrypt system** ticked (LUKS); GRUB asks for the
   passphrase before the menu.
