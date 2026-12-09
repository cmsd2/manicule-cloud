#!/usr/bin/env bash
# Build the archive variant's shards from the local image: list the files a
# header's import needs (closure.py), split them into SHARDS parts of equal
# size, tar and compress each with zstd -19, and list their directories.
# Writes build/archive/.  Upload it to the EC2 stack's bucket under
# artifacts/archive/, then run install-archive.sh on the instance.
set -euo pipefail
cd "$(dirname "$0")/.."
SHARDS="${SHARDS:-4}"
HEADER="${HEADER:-$'module\n\npublic import Mathlib.Tactic\npublic import Mathlib.Analysis.SpecialFunctions.Integrals.Basic'}"
OUT=build/archive
rm -rf "$OUT" && mkdir -p "$OUT"

docker run --rm --read-only --tmpfs /tmp:rw,size=512m --user 993:990 -v "$PWD/ec2:/w:ro" \
  --entrypoint /var/lang/bin/python3 manicule-lean-spike:local /w/closure.py "$HEADER" > "$OUT/files.list"

docker run --rm -v "$PWD/ec2:/w:ro" -v "$PWD/$OUT:/o:ro" --entrypoint /var/lang/bin/python3 \
  manicule-lean-spike:local /w/shard.py /o/files.list "$SHARDS" > "$OUT/shards.txt"

for i in $(seq 0 $((SHARDS - 1))); do
  awk -v i="$i" '$1 == i {print $2}' "$OUT/shards.txt" > "$OUT/shard-$i.list"
  docker run --rm -v "$PWD/$OUT:/w:ro" --entrypoint /bin/sh manicule-lean-spike:local \
    -c "cd / && tar -cf - -T /w/shard-$i.list 2>/dev/null" \
    | zstd -q -19 --long=27 -T0 -f -o "$OUT/subset-$i.tar.zst" &
done
wait
sed 's|^/||' "$OUT/files.list" | xargs -n1 dirname | sort -u > "$OUT/dirs.txt"
rm "$OUT"/shard-*.list "$OUT/shards.txt"
ls -l "$OUT"
