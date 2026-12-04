# System modifications

Every change Linbox packages make to files that belong to Debian, or to
behaviour a Debian user would expect, is listed here. The rules
([architecture.md §5](architecture.md#configuration-management-rules)) are:

- Files owned by other packages are changed only through `dpkg-divert`.
  Debian's original is kept and restored when the Linbox package is removed.
- Files under `/etc` are dpkg conffiles: local edits are never silently
  overwritten.
- User files in `$HOME` are never touched by packages.

| Package | Path | Change | Undo |
|---|---|---|---|
| `linbox-base` | `/usr/lib/os-release` (from `base-files`; `/etc/os-release` links to it) | **Diverted** to `/usr/lib/os-release.debian` and replaced with the Linbox OS identity: `ID=linbox`, `ID_LIKE=debian`, `VERSION_CODENAME=trixie`, `NAME="Linbox OS"` (decision D7). `DEBIAN_VERSION_FULL` is not set; Debian's point release is in `/etc/debian_version`, and `linbox version` shows it. | `apt remove linbox-base` restores Debian's file byte for byte. |
| `linbox-base` | `/etc/default/grub.d/grub-linbox.cfg` (new conffile) | Sets `GRUB_DISTRIBUTOR="Debian GNU/Linux"`, the value Debian itself gets from os-release. Without it, the new `NAME` would make `grub-install` move GRUB from `/EFI/debian` to `/EFI/linbox`, but Debian's signed GRUB has `/EFI/debian` built in, so Secure Boot boots could break. The boot menu therefore still says "Debian GNU/Linux". | `apt purge linbox-base`. |
| `linbox-base` | `/usr/lib/systemd/zram-generator.conf.d/50-linbox.conf` (new file; `systemd-zram-generator` is a dependency) | Turns on compressed swap in RAM: `zram-size = min(ram / 2, 8192)` (MiB) and `compression-algorithm = zstd`. Debian's own default is half the RAM, at most 4 GiB, with the kernel's default compressor. This is the place zram-generator.conf(5) reserves for vendor packages; Debian's `/usr/lib/systemd/zram-generator.conf` is untouched. | Override in `/etc/systemd/zram-generator.conf.d/`; turn off with `ln -s /dev/null /etc/systemd/zram-generator.conf.d/50-linbox.conf`; or `apt remove linbox-base`. |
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
  are kept for this. In M3, Developer Setup maps Linbox to Debian when it adds
  vendor repositories.
- `/etc/issue` (the text console login banner) still names Debian. It is a
  `base-files` conffile and will be handled together with branding.
