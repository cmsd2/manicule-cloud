#!/bin/bash
# Mount the data volume (by its EBS volume id) at /opt/lean, formatting it
# only when it has no file system, so a replaced instance keeps an existing
# installation.
set -euo pipefail
VOLUME_ID="$1"
DEVICE="/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${VOLUME_ID/-/}"
for _ in $(seq 1 150); do
  [ -e "$DEVICE" ] && break
  sleep 2
done
if [ ! -e "$DEVICE" ]; then
  echo "The data volume $VOLUME_ID isn't attached" >&2
  exit 1
fi
if ! blkid "$DEVICE" > /dev/null 2>&1; then
  mkfs.xfs -L leandata "$DEVICE"
fi
mkdir -p /opt/lean
grep -q '^LABEL=leandata ' /etc/fstab || echo 'LABEL=leandata /opt/lean xfs defaults,nofail 0 2' >> /etc/fstab
mountpoint -q /opt/lean || mount /opt/lean
