# Repairing Linbox OS

Start with the problem you have:

| Problem | Go to |
|---|---|
| The system works, but something is wrong | [Find and repair problems](#find-and-repair-problems) |
| The desktop or the login screen does not appear | [Use a text console](#the-desktop-does-not-start) |
| It stops while starting, after an update | [Start an older kernel](#start-an-older-kernel) |
| It does not start at all | [Repair from the live USB](#repair-from-the-live-usb) |

Your files are in `/home`. Nothing on this page deletes them, but if they matter
and you have no backup, copy them to another disk first. The live USB can do that
too: open your disk in the file manager.

## Find and repair problems

```sh
linbox recovery
```

This changes nothing. It lists what is wrong, and the repair for it. There are
three repairs. Each shows what it will do and asks before it changes anything:

| Command | What it does |
|---|---|
| `sudo linbox recovery fix packages` | Finishes interrupted installs and completes missing dependencies. It removes a package only if you type `yes`. |
| `sudo linbox recovery fix boot` | Rebuilds the startup image (initramfs) of each kernel, and the GRUB menu. It leaves Secure Boot and the disk's partitions alone. |
| `sudo linbox recovery fix repository` | Restores the Linbox repository's settings and signing key. Files it replaces are kept in `/var/lib/linbox/recovery/`. |

If the disk is full, the first two refuse to run. Free some space first:
`sudo apt clean` deletes downloaded packages, which apt can download again.

## The desktop does not start

1. Press **Ctrl+Alt+F3** for a text console. (On some laptops: Ctrl+Alt+Fn+F3.)
2. Log in with your user name and password.
3. Run `linbox recovery`, and the repairs it names.
4. Restart with `sudo reboot`.

If `linbox recovery` finds nothing, `journalctl -b -p err` shows the errors
since the computer started. Ctrl+Alt+F1 or F2 goes back to the desktop.

## Start an older kernel

After a kernel update, the previous kernel is still installed and can be started:

1. Restart. When the **Linbox OS GNU/Linux** menu shows, choose
   **Advanced options for Linbox OS GNU/Linux**.
2. Choose the entry with the lower version number.

If that works, run `sudo linbox recovery fix boot` and restart normally. A fresh
install has one kernel only, so there is no older one until the first kernel
update.

## Repair from the live USB

Use this when the computer does not reach a login. You need the Linbox OS USB
stick you installed from (or any Linbox OS ISO). The installed system must have
linbox-system 0.3.0 or later; with an older one, run `update-initramfs -u -k all`
and then `update-grub` in step 4 instead.

1. Start the computer from the USB stick. Don't start the installer: open
   **Konsole**.
2. Find your disk:
   ```sh
   lsblk -o NAME,SIZE,FSTYPE,LABEL
   ```
   The system is the large `ext4` partition, `/dev/sda2` for example, and the
   EFI partition the small `vfat` one, `/dev/sda1` for example. On an NVMe disk
   they are called `/dev/nvme0n1p2` and `/dev/nvme0n1p1`.

   If the large one says `crypto_LUKS`, the disk is encrypted. Unlock it, and use
   `/dev/mapper/linbox` as the system partition:
   ```sh
   sudo cryptsetup open /dev/sda2 linbox
   ```
3. Mount them, with your partition names:
   ```sh
   sudo mount /dev/sda2 /mnt
   sudo mount /dev/sda1 /mnt/boot/efi
   for d in dev proc sys; do sudo mount --rbind --make-rslave /$d /mnt/$d; done
   ```
   `ls /mnt/home` should now show your user name.
4. Repair the installed system:
   ```sh
   sudo chroot /mnt linbox recovery fix boot
   ```
   `sudo chroot /mnt linbox recovery fix packages` works the same way, for packages
   that need no download.
5. Restart with `sudo reboot`, and remove the USB stick.

## Rescue mode

Rescue mode (`systemctl rescue`) and emergency mode need the root account, which
Linbox OS leaves locked: you use `sudo` instead. They say "Cannot open access to
console, the root account is locked", and don't open a shell. Use the live USB. The
GRUB menu has no "recovery mode" entries for the same reason.

Emergency mode usually means that a disk in `/etc/fstab` was not found. Repair that
from the live USB too: mount the system partition (steps 1 to 3 above) and correct
`/mnt/etc/fstab`.

## What has been tested

The CI job `install-test` breaks an installed system in a virtual machine and
checks that each repair works, the live USB steps included
([tests/vm/recovery-test.py](../tests/vm/recovery-test.py)). Not tested yet: an
encrypted disk, repairing `/etc/fstab`, starting an older kernel, and real hardware.
