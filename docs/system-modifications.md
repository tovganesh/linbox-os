# System modifications

Every change Linbox packages make to files that belong to Debian, or to
behaviour a Debian user would expect, is listed here. The rules
([architecture.md §5](architecture.md#configuration-management-rules)) are:

- Files owned by other packages are changed only through `dpkg-divert`.
  Debian's original is kept and restored when the Linbox package is removed.
- Files under `/etc` are dpkg conffiles: local edits are never silently
  overwritten.
- User files in `$HOME` are never touched by packages. When a default must
  change for existing users, a numbered migration does it at login
  (`linbox migrate`, see linbox(1)): once, backing up what it changes, never
  deleting user data. None ships yet.

| Package | Path | Change | Undo |
|---|---|---|---|
| `linbox-base` | `/usr/lib/os-release` (from `base-files`; `/etc/os-release` links to it) | **Diverted** to `/usr/lib/os-release.debian` and replaced with the Linbox OS identity: `ID=linbox`, `ID_LIKE=debian`, `VERSION_CODENAME=trixie`, `NAME="Linbox OS"` (decision D7). `DEBIAN_VERSION_FULL` is not set; Debian's point release is in `/etc/debian_version`, and `linbox version` shows it. | `apt remove linbox-base` restores Debian's file byte for byte. |
| `linbox-base` | `/etc/default/grub.d/grub-linbox.cfg` (new conffile) | `GRUB_DISTRIBUTOR` does two jobs. `grub-install` names the EFI directory after its first word, and Debian's signed GRUB only works from `/EFI/debian`: there, the file keeps Debian's value, `"Debian GNU/Linux"`. Without it, the new os-release `NAME` would move GRUB to `/EFI/linbox` and could break Secure Boot. `grub-mkconfig` (which sets `grub_mkconfig_dir` before reading the file) gets `"Linbox OS"`, so the boot menu says "Linbox OS GNU/Linux". The postinst runs `update-grub` when GRUB is installed. | `apt purge linbox-base`, then `update-grub`. |
| `linbox-base` | `/usr/lib/systemd/zram-generator.conf.d/50-linbox.conf` (new file; `systemd-zram-generator` is a dependency) | Turns on compressed swap in RAM: `zram-size = min(ram / 2, 8192)` (MiB) and `compression-algorithm = zstd`. Debian's own default is half the RAM, at most 4 GiB, with the kernel's default compressor. This is the place zram-generator.conf(5) reserves for vendor packages; Debian's `/usr/lib/systemd/zram-generator.conf` is untouched. | Override in `/etc/systemd/zram-generator.conf.d/`; turn off with `ln -s /dev/null /etc/systemd/zram-generator.conf.d/50-linbox.conf`; or `apt remove linbox-base`. |
| `linbox-base` | `/etc/apt/apt.conf.d/51linbox-unattended-upgrades` (new conffile; `unattended-upgrades` is a dependency) | Debian's `unattended-upgrades`, enabled by its own debconf default, installs Debian security updates on its daily timer. Debian's `50unattended-upgrades` also allows point-release updates (`label=Debian`); this file clears that list (`#clear Unattended-Upgrade::Origins-Pattern`) and allows only the security archive. Other updates, and Linbox's own packages, come with `linbox update`. Debian's file is untouched. | Add a later file (e.g. `52local-unattended-upgrades`) that sets `Unattended-Upgrade::Origins-Pattern`; turn it off with `dpkg-reconfigure unattended-upgrades`. |
| `linbox-base` | Dependency on `util-linux-extra` (Debian, priority standard) | Installs `hwclock`. Calamares' `hwclock` step sets the hardware clock from the system clock (UTC) with it; without it the step failed with a warning. No file is changed. | — |
| `linbox-branding` | `/usr/share/desktop-base/active-theme` (desktop-base's `desktop-theme` alternative) | Adds `/usr/share/desktop-base/linbox-theme` with priority 60, above Debian's theme (50). Every image desktop-base selects through that theme follows it: the Plasma default wallpaper (`DebianTheme`), the lock screen, the SDDM and GRUB backgrounds. No desktop-base file is changed. The postinst runs `update-grub` when GRUB is installed, for the GRUB background. | `apt remove linbox-branding` falls back to Debian's theme; `update-alternatives --config desktop-theme` picks another. |
| `linbox-branding` | `/etc/issue`, `/etc/issue.net` (from `base-files`) | **Displaced** with config-package-dev: Debian's files are diverted to `/etc/issue.linbox-orig` and `/etc/issue.net.linbox-orig`, and `/etc/issue` becomes a link to `/etc/issue.linbox` (console login banner: "Linbox OS 1 (trixie)" from os-release, then the host and tty). | `apt remove linbox-branding` restores Debian's files byte for byte. |
| `linbox-branding` | `/etc/motd` (not owned by any package: `base-files` copies it from `/usr/share/base-files/motd` once, and then it is the admin's) | The postinst replaces it with `/usr/share/linbox-branding/motd` (the same text, naming Linbox OS) **only while it is missing or still Debian's unchanged text**. A changed `/etc/motd` is never touched. | `apt remove linbox-branding` puts Debian's text back, only if `/etc/motd` is still Linbox's. |
| `linbox-desktop-settings` | `/usr/share/sddm/themes/debian-theme` (the `sddm-debian-theme` alternative, which Debian's SDDM uses by default: `Current=debian-theme`) | Adds `/usr/share/sddm/themes/linbox` with priority 70, above Debian's Breeze theme (60). It reuses Debian's theme code (`Main.qml` is a link to `debian-breeze`) with its own `theme.conf`: the Linbox logo, and the login background from the desktop-base theme. No SDDM or theme file is changed, and `/etc/sddm.conf` is not written, so a local `[Theme] Current=` still wins. | `apt remove linbox-desktop-settings` falls back to Debian's theme; `update-alternatives --config sddm-debian-theme` picks another. |
| `linbox-desktop-settings` | `/etc/xdg/kcm-about-distrorc` (from `desktop-base`) | **Displaced** with config-package-dev: Debian's file (`LogoPath=emblem-debian`) is diverted to `/etc/xdg/kcm-about-distrorc.linbox-orig`. Linbox's sets only `LogoPath=linbox`, so the About page shows the Linbox icon and takes the name, version and website from os-release. | `apt remove linbox-desktop-settings` restores Debian's file byte for byte. |
| `linbox-desktop-settings` | `/etc/xdg/konsolerc` (new conffile), `/usr/share/konsole/Linbox.profile` (new file) | Konsole's default profile for new users: Breeze colours, 10,000 lines of scrollback (Konsole's default is 1,000). A user's own `~/.config/konsolerc` or profile wins; files in `$HOME` are not touched. | Pick another profile in Konsole; or `apt purge linbox-desktop-settings`. |
| `linbox-system` | `linbox-migrate.service` (system, enabled), `linbox-migrate-user.service` (user, enabled for all users), state in `/var/lib/linbox/migrations` and `~/.local/state/linbox/migrations` | Run the configuration migrations Linbox packages ship in `/usr/lib/linbox/migrations` (none yet): system ones at boot and after `linbox update`, a user's own when they log in. The first run only records what exists. | `systemctl disable linbox-migrate.service`; `systemctl --global disable linbox-migrate-user.service`; `apt purge linbox-system` removes the system state (users' state stays in their homes). `linbox recovery fix repository` (only when run) rewrites `linbox.sources` and the archive keyring, and keeps the replaced files in `/var/lib/linbox/recovery`. |
| `linbox-developer` | `/usr/share/polkit-1/actions/in.linbox.developer.policy` (new file); when a user installs a profile: `/etc/apt/sources.list.d/linbox-developer-STEP.sources`, Debian packages, state in `/var/lib/linbox-developer` | Nothing at install time. `linbox-developer install` (run by a user, see linbox-developer(1)) installs a profile's Debian packages and vendor repositories through `linbox-developer-helper` with `pkexec`; the polkit action needs an administrator and allows only that helper, which only installs what the shipped profiles list. Vendor repositories are signed by keys shipped in `/usr/share/linbox-developer/keys`, with Debian's codename. In the user's home it writes `~/.local/share/linbox-developer`, links in `~/.local/bin`, a marked block in `~/.bashrc` (fnm), menu entries, `~/.config/Code/User/settings.json` (VS Code telemetry off, only if missing), and its state in `~/.local/state/linbox/developer`, all at the user's request. | `linbox-developer uninstall PROFILE` removes what it added: packages only if they were new, no other user or profile uses them and nothing else would be removed. `apt purge linbox-developer` removes `/var/lib/linbox-developer` only. |
| `linbox-developer-setup` | `/usr/share/applications/in.linbox.DeveloperSetup.desktop` (new file) | Nothing at install time: a menu entry for the Developer Setup app, which runs `linbox-developer` (above) and changes only what that changes, when the user asks. | `apt remove linbox-developer-setup`. |
| `linbox-repository` | `/etc/apt/sources.list.d/linbox.sources` (new conffile) | Adds the Linbox APT repository, trusted only through `Signed-By` with the Linbox keyring. | `apt purge linbox-repository`. |
| `linbox-keyring` | `/usr/share/keyrings/linbox-archive-keyring.asc` (new file) | The Linbox archive public key. It is not added to APT's global trust. | `apt remove linbox-keyring`. |

## Set by the installer

`linbox-installer-config` exists only on the live medium, so these are not
package changes on an installed system. They are what Calamares sets up
differently from Debian's own live installer (`calamares-settings-debian`):

| Path | What the installer does | Debian's live installer |
|---|---|---|
| `/etc/apt/sources.list.d/debian.sources` | deb822 sources for `trixie`, `trixie-updates` and `trixie-security`, components `main non-free-firmware`, `Signed-By` Debian's archive keyring. `/etc/apt/sources.list` is removed. | One-line `/etc/apt/sources.list`, also with `deb-src` lines and `trixie-backports`. |
| EFI system partition | GRUB and shim in `/EFI/debian` (`efiBootloaderId`), as Debian's signed GRUB requires. | The same directory, derived from the branding name "Debian". |
| `/etc/fstab` | `defaults,noatime`, no `discard`: the weekly `fstrim.timer` trims SSDs. | Adds `discard` on SSDs. |
| Swap | None on disk by default (zram from `linbox-base`); an optional swap file. No hibernation swap: Debian's kernel blocks hibernation under Secure Boot. | Calamares' defaults. |

## Known effects of the OS identity

- Third-party install instructions that build URLs from `$ID` (for example
  Docker's `download.docker.com/linux/$ID`) don't know `linbox` (risk R8).
  Use the `debian` instructions; `ID_LIKE=debian` and `VERSION_CODENAME=trixie`
  are kept for this. Developer Setup (`linbox-developer`) gives vendor
  repositories Debian's codename (`{debian_codename}` in a profile).
