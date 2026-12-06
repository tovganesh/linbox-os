# shellcheck shell=sh
# Helpers for Linbox OS migrations. A migration can use them with:
#     . /usr/lib/linbox/migrations/lib.sh
# The migration contract is in linbox(1) and docs/migrations.md.

# linbox_backup FILE...: copy each existing FILE (keeping its absolute path) into
# $LINBOX_BACKUP_DIR before the migration changes it.
linbox_backup() {
	for f in "$@"; do
		[ -e "$f" ] || continue
		case $f in /*) ;; *) f=$PWD/$f ;; esac
		mkdir -p "$LINBOX_BACKUP_DIR$(dirname "$f")" &&
			cp -a "$f" "$LINBOX_BACKUP_DIR$f" || return 1
	done
}
