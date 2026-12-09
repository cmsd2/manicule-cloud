#!/bin/bash
# Install Lean, Mathlib and the REPL at the given version on the data volume
# (/opt/lean), build the compressed archive of the default imports' files,
# and trim what only compiling needs.  Run by boot.sh when the installed
# version differs from the configured one.  Everything comes from public
# sources; downloads are retried with backoff.
set -euo pipefail
VERSION="$1"
L=/opt/lean
HERE="$(cd "$(dirname "$0")" && pwd)"
export HOME=/root
export ELAN_HOME="$L/elan"
export PATH="$ELAN_HOME/bin:$PATH"

retry() {
  local n=0
  until "$@"; do
    n=$((n + 1))
    if [ "$n" -ge 6 ]; then
      echo "Giving up after $n attempts: $*" >&2
      return 1
    fi
    echo "Attempt $n failed, retrying: $*" >&2
    sleep $((n * n * 5))
  done
}

echo "Installing Lean and Mathlib $VERSION"
rm -rf "$L/elan" "$L/project" "$L/archive" "$L/.installed-version" "$L/lean_path" "$L/toolchain_dir"

retry curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh -o /tmp/elan-init.sh
retry curl -sSfL "https://raw.githubusercontent.com/leanprover-community/mathlib4/$VERSION/lean-toolchain" \
  -o /tmp/lean-toolchain
retry sh /tmp/elan-init.sh -y --no-modify-path --default-toolchain "$(cat /tmp/lean-toolchain)"

mkdir -p "$L/project"
cd "$L/project"
cp /tmp/lean-toolchain lean-toolchain
cat > lakefile.toml <<TOML
name = "manicule"

[[require]]
name = "mathlib"
git = "https://github.com/leanprover-community/mathlib4"
rev = "$VERSION"

[[require]]
name = "REPL"
git = "https://github.com/leanprover-community/repl"
rev = "$VERSION"
TOML
retry lake update
retry lake exe cache get
lake build repl
lake env printenv LEAN_PATH > "$L/lean_path"
dirname "$(dirname "$(elan which lean)")" > "$L/toolchain_dir"

# Readable by the lean user, before archiving: Mathlib's cache unpacks its
# files as 600, and the archive keeps each file's mode
chmod -R a+rX "$L"
echo "Building the archive of the default imports' files"
python3 "$HERE/closure.py" > "$L/archive.list"
SHARDS=$(nproc)
python3 "$HERE/shard.py" "$L/archive.list" "$SHARDS" > "$L/shards.txt"
mkdir -p "$L/archive"
for i in $(seq 0 $((SHARDS - 1))); do
  awk -v i="$i" '$1 == i {print $2}' "$L/shards.txt" \
    | tar -cf - -T - 2> /dev/null \
    | zstd -q -19 --long=27 -T1 -f -o "$L/archive/subset-$i.tar.zst" &
done
wait
sed 's|^/||' "$L/archive.list" | xargs -n1 dirname | sort -u > "$L/archive/dirs.txt"
rm -f "$L/shards.txt"

echo "Trimming what only compiling needs"
T="$(cat "$L/toolchain_dir")"
rm -rf /root/.cache "$L"/project/.lake/packages/*/.git "$L"/project/.lake/packages/*/.lake/build/ir \
  "$T"/lib/libLLVM* "$T"/lib/libclang*
find "$L/project/.lake" "$T" -type f \
  \( -name '*.c' -o -name '*.a' -o -name '*.ilean' -o -name '*.hash' -o -name '*.trace' \) -delete
chmod -R a+rX "$L"

echo "Checking the archive imports on its own"
CHECK=/mnt/lean-selftest
mkdir -p "$CHECK"
mount -t tmpfs -o size=75%,mode=0755 tmpfs "$CHECK"
MANICULE_FAST="$CHECK" NO_MOUNT=1 bash "$HERE/unpack.sh"
status=0
runuser -u lean -- env -i PATH=/usr/bin:/bin python3 "$HERE/selftest.py" "$CHECK" || status=$?
umount "$CHECK"
if [ "$status" -ne 0 ]; then
  echo "ERROR the archive failed its check; not marking $VERSION installed"
  exit 1
fi
echo "$VERSION" > "$L/.installed-version"
echo "Installed $VERSION: $(du -sh "$L" | cut -f1) on the data volume, archive $(du -sh "$L/archive" | cut -f1)"
