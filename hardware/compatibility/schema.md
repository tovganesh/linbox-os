# Hardware model file schema (v1)

Each model is one YAML file at `models/<vendor>/<model-slug>.yaml`. The
strategy and status meanings are in
[docs/hardware-compatibility.md](../../docs/hardware-compatibility.md).

```yaml
schema: 1
vendor: string                 # marketing vendor name
model: string                  # marketing model name
dmi:                           # match keys from /sys/class/dmi/id
  sys_vendor: string
  product_name: string | null  # null = not yet captured
  product_sku: string | null
  board_name: string | null
role: development | commercial | community
specs:                         # nominal configuration of the tested unit
  cpu: string
  ram: string
  storage: string
components:
  <component-id>:              # see list below
    status: untested | works | works-with-workaround | partial | broken | not-present
    device: string | null      # e.g. "8086:a7a0 i915" or "USB 0bda:5634 uvcvideo"
    notes: string | null
    workaround: string | null  # required when status is works-with-workaround
    tests:                     # required when status is not untested / not-present
      - date: YYYY-MM-DD
        build: string          # Linbox build ID
        kernel: string
        tester: string
        report: string         # URL or repo path of the test report
known_limitations: [string]
quirks:                        # per-model fixes that linbox applies; [] for none
  - component: <component-id>  # what it makes work: works-with-workaround or partial
    type: kernel_param | modprobe | package
    value: string              # e.g. "acpi_backlight=native",
                               #  "options iwlwifi power_save=0", "blacklist ucsi_acpi",
                               #  "firmware-misc-nonfree"
    reason: string             # what goes wrong without it
```

Component IDs:

- `cpu`, `gpu_integrated`, `gpu_discrete`
- `wifi`, `bluetooth`, `ethernet`
- `webcam`, `microphone`, `speakers`, `headphone_jack`
- `display_internal`, `brightness`, `display_external_hdmi`,
  `display_external_usbc`
- `touchpad`, `trackpoint`, `keyboard_hotkeys`, `keyboard_backlight`
- `suspend_resume`, `hibernate`
- `battery`, `charge_thresholds`
- `fingerprint`, `card_reader`, `usb_c_dock`
- `firmware_updates`, `secure_boot`, `tpm`

`packages/linbox-hardware/hardware-db validate hardware/compatibility` checks
every file against this schema, in CI (the ISO workflow's `lint` job) and when
`linbox-hardware` is built, which turns the files into the JSON snapshot
`linbox hardware` reads. Besides the types above it requires:

- the path `models/<vendor>/<model-slug>.yaml`, in lower case
- every component ID, and no others
- `dmi.sys_vendor` and `dmi.product_name` set together (a model matches only
  when both are known); no two files with the same DMI identifiers
- `notes` for `partial`, `workaround` for `works-with-workaround`, and at
  least one test for any status except `untested` and `not-present`
- for each quirk: a component whose status is `works-with-workaround` or
  `partial` (so it has a test), a reason, and a value of its type: a kernel
  parameter `name` or `name=value`, `options <module> <key>=<value>...` or
  `blacklist <module>`, or a Debian package name, with no spaces or quotes
  beyond those. Kernel parameters that weaken security or change how the
  system starts (`init`, `lockdown`, `module.sig_enforce`, `mitigations`,
  `apparmor`, `iommu`, `nokaslr` and the like) are refused, and so is the
  same quirk twice. A backports kernel (`backports_kernel`) is refused until
  decision D10's Secure Boot question is settled.

How linbox applies quirks: [docs/hardware-compatibility.md](../../docs/hardware-compatibility.md#quirks).

Fill in `dmi` from the block at the end of `linbox hardware --report`.
