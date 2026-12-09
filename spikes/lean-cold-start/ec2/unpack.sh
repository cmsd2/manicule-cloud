#!/bin/bash
# At boot, before the network: unpack the subset's Lean files from the
# archive shards on disk into memory (/mnt/fast), one shard per process,
# so the import reads memory instead of the disk.  Records its timings in
# /mnt/fast/.unpack.json and marks completion with /mnt/fast/.ready.
set -euo pipefail
began=$(date +%s.%N)
mkdir -p /mnt/fast
mountpoint -q /mnt/fast || mount -t tmpfs -o size=7g,mode=0755 tmpfs /mnt/fast
# A failure leaves a marker, so the handler stops waiting
trap 'touch /mnt/fast/.failed' ERR
# Every directory first: two tars creating the same directories at once
# race, and one can find a directory missing that the other is creating
(cd /mnt/fast && xargs mkdir -p < /opt/spike/archive/dirs.txt)
pids=()
for shard in /opt/spike/archive/subset-*.tar.zst; do
  ( zstd -dc --long=27 "$shard" | tar -x -C /mnt/fast ) &
  pids+=($!)
done
for pid in "${pids[@]}"; do wait "$pid"; done
ended=$(date +%s.%N)
printf '{"started": %s, "ended": %s, "seconds": %s, "shards": %d}\n' \
  "$began" "$ended" "$(awk -v a="$began" -v b="$ended" 'BEGIN {printf "%.3f", b - a}')" "${#pids[@]}" > /mnt/fast/.unpack.json
touch /mnt/fast/.ready
