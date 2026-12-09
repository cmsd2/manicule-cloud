#!/bin/bash
# Run at every boot by manicule-boot.service, after it has fetched this
# directory from the current deployment's asset.  Sets up the user, the data
# volume and the services; installs Lean and Mathlib when the configured
# version isn't the installed one; then (re)starts the server.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# Everything this script and the installer print goes to boot.log, which the
# CloudWatch agent ships; ERROR lines raise an alarm
mkdir -p /var/log/manicule
exec > >(tee -a /var/log/manicule/boot.log) 2>&1
echo "Boot $(date -Is), code $(cat "$HERE/.asset" 2> /dev/null)"
trap 'echo "ERROR boot.sh failed at line $LINENO (exit $?)"' ERR
# shellcheck disable=SC1091
. /etc/manicule/bootstrap.env
cfg() { python3 -c "import json; print(json.load(open('/etc/manicule/config.json'))['$1'])"; }
VERSION=$(cfg version)
ACTIVITY_PARAM=$(cfg activity_param)
LOG_GROUP=$(cfg log_group)

id lean > /dev/null 2>&1 || useradd --system --home-dir /var/lib/lean --create-home --shell /sbin/nologin lean
# Semantic search's embedding job runs as embed; the server asks it for
# constants through a spool both can write
id embed > /dev/null 2>&1 || useradd --system --home-dir /var/lib/embed --create-home --shell /sbin/nologin embed
# Maxima and aximar-mcp run as maxima, with no network (firewall.sh)
id maxima > /dev/null 2>&1 || useradd --system --no-create-home --home-dir /tmp --shell /sbin/nologin maxima
getent group manicule-spool > /dev/null || groupadd --system manicule-spool
usermod -aG manicule-spool lean
usermod -aG manicule-spool embed
mkdir -p /var/lib/manicule/embed-spool
touch /var/lib/manicule/activity
chown lean:lean /var/lib/manicule /var/lib/manicule/activity
chown root:manicule-spool /var/lib/manicule/embed-spool
chmod 2770 /var/lib/manicule/embed-spool
chmod 644 /etc/manicule/config.json

bash "$HERE/mount-data.sh" "$DATA_VOLUME_ID"
# SQLite 3.55.0 in place of the system's 3.40.0, as a locked RPM
# (install-sqlite.sh); the system's stays in use if that fails
bash "$HERE/install-sqlite.sh" || echo "ERROR installing SQLite $(cat "$HERE/rpm/sqlite-libs.spec" | awk '/^Version:/ {print $2}') failed; the system's stays in use"
mkdir -p /opt/lean/embed
chown embed:embed /opt/lean/embed

if ! command -v zstd > /dev/null || ! command -v iptables > /dev/null || ! command -v git > /dev/null \
  || [ ! -x /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl ] \
  || ! python3 -c "import numpy" 2> /dev/null; then
  dnf install -y zstd iptables-nft git tar gzip amazon-cloudwatch-agent python3-numpy
fi
sed "s|__LOG_GROUP__|$LOG_GROUP|" "$HERE/cloudwatch-agent.json" > /etc/manicule/cloudwatch-agent.json
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -s \
  -c file:/etc/manicule/cloudwatch-agent.json

install -m 644 "$HERE"/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable lean-unpack.service lean-firewall.service lean-server.service lean-idle.timer lean-embed.timer
systemctl start lean-firewall.service
# Again, for rules this code adds: idempotent, and restarting the unit would
# restart the server, which requires it
bash "$HERE/firewall.sh"

if [ "$(cat /opt/lean/.installed-version 2> /dev/null)" != "$VERSION" ]; then
  touch /run/manicule-installing
  # Tell the reaper the instance is busy while it installs
  ( while true; do
      aws ssm put-parameter --region "$REGION" --name "$ACTIVITY_PARAM" --type String --overwrite \
        --value "$(date +%s)" > /dev/null || true
      sleep 60
    done ) &
  heartbeat=$!
  # The server answers health checks with "installing" meanwhile
  systemctl restart lean-server.service
  status=0
  bash "$HERE/install.sh" "$VERSION" || status=$?
  kill "$heartbeat" || true
  rm -f /run/manicule-installing
  if [ "$status" -ne 0 ]; then
    echo "ERROR installing Lean and Mathlib $VERSION failed (exit $status)"
    exit "$status"
  fi
  systemctl restart lean-unpack.service
  touch /var/lib/manicule/activity
  systemctl restart lean-server.service
elif [ -e /run/manicule-code-changed ]; then
  systemctl restart lean-server.service
else
  systemctl start lean-server.service
fi
# Build lean_search's index if this version has none (about 8 minutes);
# does nothing otherwise
systemctl start --no-block lean-index.service
# Install Maxima if the configured version or packages aren't (about 12
# minutes, after Lean's installation); then its server
if [ "$(python3 -c "import json; print((json.load(open('/etc/manicule/config.json')).get('maxima') or {}).get('enabled', False))")" = True ]; then
  systemctl enable maxima-server.service
  systemctl start --no-block maxima-install.service
  if [ -e /run/manicule-code-changed ]; then
    systemctl restart maxima-server.service || true
  else
    systemctl start maxima-server.service || true
  fi
else
  systemctl disable --now maxima-server.service 2> /dev/null || true
fi
systemctl start lean-idle.timer lean-embed.timer
