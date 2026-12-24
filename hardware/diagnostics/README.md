# Hardware diagnostics

The collectors used by `linbox hardware` are in
`packages/linbox-system/lib/linbox/hardware.py` (DMI, PCI and USB from `/sys`,
names from `lspci`, firmware errors from the kernel log, batteries), and
`linbox hardware test`'s checks per component in `hwtest.py`. This
directory is for test procedures and scripts that need more than that. See [docs/hardware-compatibility.md](../../docs/hardware-compatibility.md).
