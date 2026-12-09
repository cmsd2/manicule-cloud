#!/bin/bash
# Early in boot, before the network: unpack the default imports' files from
# the archive shards into memory, one process per shard, so Lean reads them
# from memory instead of the disk.  Marks completion with .ready, failure
# with .failed, and records its timings in .unpack.json.  Does nothing before
# the first installation has built the archive.
set -euo pipefail
ARCHIVE="${MANICULE_ARCHIVE:-/opt/lean/archive}"
TARGET="${MANICULE_FAST:-/mnt/lean-fast}"
shopt -s nullglob
shards=("$ARCHIVE"/subset-*.tar.zst)
if [ "${#shards[@]}" -eq 0 ]; then
  echo "No archive yet" >&2
  exit 0
fi
began=$EPOCHREALTIME
mkdir -p "$TARGET"
if [ "${NO_MOUNT:-0}" != 1 ]; then
  if mountpoint -q "$TARGET"; then umount -l "$TARGET"; fi
  mount -t tmpfs -o size=75%,mode=0755 tmpfs "$TARGET"
fi
rm -f "$TARGET/.ready" "$TARGET/.failed"
trap 'touch "$TARGET/.failed"; echo "ERROR unpacking failed at line $LINENO" >&2' ERR
# Every directory first: tars creating the same directories at once race
(cd "$TARGET" && xargs mkdir -p < "$ARCHIVE/dirs.txt")
pids=()
for shard in "${shards[@]}"; do
  (zstd -dc --long=27 "$shard" | tar -x -C "$TARGET") &
  pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid"; done
# Lean runs as the lean user, and an unreadable file makes an import come
# back empty without an error
chmod -R a+rX "$TARGET"
ended=$EPOCHREALTIME
echo "Unpacked ${#shards[@]} shards into $TARGET"
printf '{"started": %s, "ended": %s, "seconds": %s, "shards": %d}\n' "$began" "$ended" \
  "$(awk -v a="$began" -v b="$ended" 'BEGIN {printf "%.3f", b - a}')" "${#shards[@]}" > "$TARGET/.unpack.json"
touch "$TARGET/.ready"
