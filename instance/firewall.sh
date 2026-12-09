#!/bin/bash
# Lean runs as the lean user: reject every new outbound connection that user
# opens, including to the instance metadata service.  Replies to the
# forwarder's inbound connections belong to established connections and
# pass.
set -euo pipefail
for tables in iptables ip6tables; do
  rule=(OUTPUT -m owner --uid-owner lean -m conntrack --ctstate NEW -j REJECT)
  "$tables" -C "${rule[@]}" 2> /dev/null || "$tables" -A "${rule[@]}"
done
