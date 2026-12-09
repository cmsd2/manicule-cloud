#!/bin/bash
# Run every minute by lean-idle.timer: power off (the instance's shutdown
# behaviour is stop) once nothing has touched the activity file for the idle
# period.  Does nothing until the installation has finished.
set -euo pipefail
[ -f /opt/lean/.installed-version ] || exit 0
[ -e /run/manicule-installing ] && exit 0
IDLE_MINUTES=$(python3 -c 'import json; print(json.load(open("/etc/manicule/config.json"))["idle_minutes"])')
ACTIVITY=/var/lib/manicule/activity
[ -e "$ACTIVITY" ] || touch "$ACTIVITY"
age=$(( $(date +%s) - $(stat -c %Y "$ACTIVITY") ))
echo "Idle for ${age} s of ${IDLE_MINUTES} min"
if [ "$age" -ge $(( IDLE_MINUTES * 60 )) ]; then
  echo "Idle for ${age} s (limit ${IDLE_MINUTES} min): stopping"
  systemctl poweroff
fi
