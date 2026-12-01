# live-build configuration

The `lb config` tree: package lists, chroot hooks and `includes.chroot`. It is
copied to `work/lb/` before each build, so this directory is never written to.
It arrives in Milestone M1. See [docs/image-build-options.md](../../docs/image-build-options.md).

`config/archives/linbox-build.pref.*` pins `apt.linbox.in` to priority -1 while
the image is built. The ISO is made only from the Linbox packages in this tree
and the Debian snapshot, never from what is currently published. These files are
not copied into the image.
