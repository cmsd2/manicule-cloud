#!/bin/bash
# Run on the instance (through Session Manager) to add the archive variant:
# fetch the subset's archive shards and the updated scripts from the
# results bucket's artifacts/, and unpack the shards into memory at every
# boot, before the network is up (lean-unpack.service, ec2/unpack.sh).
set -euxo pipefail
BUCKET=$(cat /opt/spike/bucket)
dnf install -y zstd
mkdir -p /opt/spike/archive
for f in app.py boot_measure.py unpack.sh; do
  aws s3 cp "s3://$BUCKET/artifacts/$f" "/opt/spike/$f"
done
aws s3 cp "s3://$BUCKET/artifacts/archive/" /opt/spike/archive/ --recursive
chmod +x /opt/spike/unpack.sh
cat > /etc/systemd/system/lean-unpack.service <<'UNIT'
[Unit]
Description=Unpack the Lean subset into memory (spike)
DefaultDependencies=no
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/opt/spike/unpack.sh
[Install]
WantedBy=sysinit.target
UNIT
systemctl daemon-reload
systemctl enable lean-unpack
