#!/bin/bash
# Replace Amazon Linux 2023's SQLite 3.40.0 with a pinned upstream release,
# packaged as sqlite-libs (rpm/sqlite-libs.spec) and locked with dnf
# versionlock.  3.40.0 segfaults in FTS5 when a LIKE of fewer than 3
# characters is ANDed with a longer one (search.py works around it too).
# Run by boot.sh before the services start.  Builds the RPM once, from the
# pinned source, keeps it on the data volume, and checks its library before
# installing it.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# The version comes from the spec; the source's checksum is pinned here
VERSION=$(awk '/^Version:/ {print $2}' "$HERE/rpm/sqlite-libs.spec")
TARBALL=sqlite-autoconf-3550000.tar.gz
URL=https://www.sqlite.org/2026/$TARBALL
SHA256=1d9c4569215c99f8e8e1c4a8aa405a89105de45bb1ce010a6bfba9dfa74049e8
CACHE=/opt/lean/sqlite

if [ "$(rpm -q --qf '%{VERSION}' sqlite-libs)" = "$VERSION" ]; then
  dnf versionlock list 2> /dev/null | grep -q "sqlite-libs-0:$VERSION" \
    || dnf versionlock add -q sqlite-libs > /dev/null
  exit 0
fi

cached() {
  [ -d "$CACHE" ] || return 0
  find "$CACHE" -maxdepth 1 -name "sqlite-libs-$VERSION-*.rpm" | head -1
}
rpm_file=$(cached)
if [ -z "$rpm_file" ]; then
  echo "Building the sqlite-libs $VERSION RPM"
  dnf install -y -q rpm-build gcc > /dev/null
  top=$(mktemp -d)
  trap 'rm -rf "$top"' EXIT
  mkdir -p "$top/SOURCES"
  curl -fsSL --retry 3 -o "$top/SOURCES/$TARBALL" "$URL"
  echo "$SHA256  $top/SOURCES/$TARBALL" | sha256sum -c --quiet -
  rpmbuild -bb --quiet --define "_topdir $top" "$HERE/rpm/sqlite-libs.spec" > "$top/build.log" 2>&1 \
    || { tail -20 "$top/build.log"; exit 1; }
  mkdir -p "$CACHE"
  cp "$top"/RPMS/*/sqlite-libs-"$VERSION"-*.rpm "$CACHE/"
  rpm_file=$(cached)
fi

# Check the package's library before it replaces the system's
check=$(mktemp -d)
(cd "$check" && rpm2cpio "$rpm_file" | cpio -idm --quiet)
LD_LIBRARY_PATH="$check/usr/lib64" python3 - "$VERSION" << 'PY'
import sqlite3, sys
assert sqlite3.sqlite_version == sys.argv[1], sqlite3.sqlite_version
con = sqlite3.connect(":memory:")
con.execute("CREATE VIRTUAL TABLE t USING fts5(name, tokenize='trigram case_sensitive 0', detail=none)")
con.execute("INSERT INTO t VALUES ('Real.pi_pos')")
rows = con.execute("SELECT name FROM t WHERE name LIKE '%pi%' AND name LIKE '%pos%'").fetchall()
assert rows == [("Real.pi_pos",)], rows
PY
rm -rf "$check"

dnf install -y -q python3-dnf-plugin-versionlock > /dev/null
dnf versionlock delete -q sqlite-libs > /dev/null 2>&1 || true
dnf install -y -q "$rpm_file" > /dev/null
dnf versionlock add -q sqlite-libs > /dev/null
echo "Installed and locked sqlite-libs $(rpm -q --qf '%{VERSION}-%{RELEASE}' sqlite-libs)"
