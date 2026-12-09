"""Split the files listed in argv[1] into argv[2] shards of about equal
size, largest first into the smallest shard.  Prints "shard path" lines."""

import os
import sys

with open(sys.argv[1]) as f:
    files = sorted(f.read().split(), key=lambda path: -os.path.getsize(path))
n = int(sys.argv[2])
shards, totals = [[] for _ in range(n)], [0] * n
for path in files:
    i = totals.index(min(totals))
    shards[i].append(path)
    totals[i] += os.path.getsize(path)
for i, shard in enumerate(shards):
    for path in shard:
        print(i, path)
