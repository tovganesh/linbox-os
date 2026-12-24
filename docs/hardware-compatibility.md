# Hardware compatibility strategy

**Status:** Approved (Phase 1). The database format is defined here.
`linbox hardware` and the `linbox-hardware` package exist (M4); testing models
starts with the ZeroBook.

## Principles

1. **Never claim support without evidence.** Every component status other than
   `untested` must cite a test: the date, the Linbox build ID and kernel, who
   tested it, and a link to the report.
2. **The model is not enough.** One "ThinkPad T14 Gen 3" can ship with
   different Wi-Fi cards, panels or webcams. Records are keyed on
   **DMI product name plus SKU/board**, and component variants are listed
   explicitly.
3. **Fix upstream first.** Prefer documented kernel parameters, firmware from
   `linux-firmware`, or packaged quirks over custom drivers. Avoid
   out-of-tree DKMS modules: they need MOK enrollment under Secure Boot and
   break on kernel updates. Each one is a decision recorded in the model file.
4. **The database is data, in git, reviewed by pull request.** The
   `linbox-hardware` package ships a snapshot of it so that `linbox hardware`
   can work offline.

## Database layout

```
hardware/compatibility/
├── schema.md                       field reference (below)
└── models/<vendor>/<model-slug>.yaml
```

### Status values

| Status | Meaning |
|---|---|
| `untested` | No Linbox test yet. This is the default for every field. |
| `works` | Tested and works with the stock Linbox OS install. |
| `works-with-workaround` | Works after a documented, packaged or one-step workaround. |
| `partial` | Some function is missing (e.g. the mic works, mute LED doesn't). Details are required. |
| `broken` | Tested and does not work. |
| `not-present` | The hardware variant doesn't have this component. |

### Components tracked

Every model file records these components:

- CPU
- integrated and discrete GPU
- Wi-Fi
- Bluetooth
- webcam (including IPU6/sensor), microphone, speakers and headphone jack
- internal display, brightness keys and backlight
- touchpad and TrackPoint
- keyboard hotkeys and backlight
- suspend/resume (s2idle and deep), hibernate
- external display (USB-C/DP and HDMI)
- battery reporting and charge thresholds
- fingerprint reader
- card reader, Ethernet
- USB-C docks
- firmware updates through fwupd/LVFS
- UEFI and Secure Boot
- TPM (for the installer's TPM-FDE)

Each component has:

- `status`
- `device`: the PCI or USB ID, driver and firmware file
- `notes`
- `workaround`
- `tests`: the list of evidence entries

## Webcams: Intel IPU6 and OV02C10

Many 12th/13th-gen Intel laptops use MIPI cameras through the **Intel IPU6**
image processor instead of a USB UVC webcam. Those need:

- the IPU6 kernel drivers
- a sensor driver (e.g. **OV02C10**)
- a userspace path, either the libcamera software ISP or Intel's camera HAL
  stack, with a v4l2 loopback or PipeWire bridge so ordinary apps can use the
  camera

How much of that works out of the box on Debian 13's 6.12 kernel (or a backports kernel) is
**unverified**. We mark it `untested` everywhere until a Linbox build is tested
on each specific model. Test procedure (Phase 4):

1. Check `lspci -nn` for the IPU device and `dmesg` for `intel-ipu6` and
   sensor probe messages.
2. Check `media-ctl` / `v4l2-ctl --list-devices`, and libcamera's `cam -l`.
3. Test video in a browser (WebRTC test page), in a PipeWire-aware app, and
   with `ffplay`.
4. Record the exact packages involved. Any non-archive packages require an
   architecture decision before we ship them.

## How `linbox hardware` uses it

`linbox hardware`:

1. collects DMI identifiers (never the serial number or UUID), PCI and USB IDs
   with the driver each uses, devices without a driver, firmware load errors
   and battery data. It is read-only and needs no root, except to read the
   firmware errors in the kernel log.
2. matches the DMI identifiers against the snapshot in `linbox-hardware`
   (`/usr/share/linbox-hardware/db.json`, built from these YAML files). A
   record matches when every identifier it gives equals the computer's,
   ignoring case; the most specific record wins.
3. prints each component's tested status, workarounds and known limitations
   for that model, or says the model is not in the database yet. The device
   list is shown either way.
4. with `--report`, writes a file with personal details replaced (as
   `linbox support` does), ending with the `dmi:` block for a new model file.
   The user can attach it to a support ticket or a DB pull request. It never
   uploads anything.

### Adding or retesting a model

1. On the model, with a current Linbox build, run `sudo linbox hardware test`.
   For each of the schema's components it shows what it found in `/sys` and
   `/proc` (device and driver, connectors, sleep modes, backlight, input
   devices, TPM and so on), says what to try, and asks: works, works with a
   workaround, partial, broken, not present, or skip. It changes nothing on
   the computer; the tester does each action. Nothing found is never taken
   as "not present": a device without a driver does not show up either.
2. It starts from the model's record if the database has it (or has it
   without DMI identifiers yet, like the ZeroBook), else from a new file with
   this computer's DMI identifiers. Each tested component gets a test entry
   with the date, build, kernel, tester and report path.
3. It saves the model file and a test report (personal details replaced) in
   the home folder, and prints where they go:
   `hardware/compatibility/models/<vendor>/<model>.yaml` and
   `hardware/reports/<vendor>/<model>-<date>.txt`. Read both, then open a pull
   request; `hardware-db validate` (run in CI) checks the model file.

`sudo linbox hardware --report` is the quicker alternative for a bug report:
the device list and the `dmi:` block, without the questions.

## Quirks

A model's `quirks` are the fixes its workarounds need, in a form linbox can
apply: kernel parameters, modprobe options (`options` or `blacklist`) and
Debian packages, each for a `works-with-workaround` or `partial` component
([schema](../hardware/compatibility/schema.md)). The rules:

- linbox writes only its own files, `/etc/default/grub.d/linbox-hardware.cfg`
  (kernel parameters, appended to `GRUB_CMDLINE_LINUX_DEFAULT`) and
  `/etc/modprobe.d/linbox-hardware.conf`, and rebuilds the GRUB menu or the
  initramfs when one changes. It never edits `/etc/default/grub` or an
  administrator's own files ([system-modifications.md](system-modifications.md)).
- The files are applied automatically: by the installer (a Calamares step
  before the boot loader, using the live system's DMI identifiers), and by
  `linbox-hardware`'s postinst whenever the database changes. A quirk that
  leaves the database is removed the same way.
- Packages are installed only by `sudo linbox hardware quirks apply`, which
  lists them and asks. `linbox doctor` warns while a quirk is not applied.
- `linbox hardware quirks` lists them and whether each is applied.
  `sudo linbox hardware quirks off` removes the files and keeps them off
  across updates; `on` turns them back on.
- A backports kernel is not a quirk yet: decision D10 allows one only for a
  model with a tested need, after checking that it is Secure Boot-signed.

## First models

| Model | Role | Status |
|---|---|---|
| Infinix ZeroBook (i9-13900H, Iris Xe, 32 GB, NVMe, Intel Wi-Fi) | Development and validation machine | All `untested`, and no DMI identifiers yet, so `linbox hardware` cannot match it: [models/infinix/zerobook-i9-13900h.yaml](../hardware/compatibility/models/infinix/zerobook-i9-13900h.yaml) |
| Lenovo ThinkPad T-series, Dell Latitude, HP EliteBook | Commercial targets | Pick specific generations once stock is known (Phase 4) |
