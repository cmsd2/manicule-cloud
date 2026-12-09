#!/bin/bash
# Lean runs as the lean user: reject every new outbound connection that user
# opens, including to the instance metadata service.  Replies to the
# forwarder's inbound connections belong to established connections and
# pass.
#
# The embed user (semantic search's job) may reach only DNS, HTTPS and the
# metadata service, for its role's credentials; nothing else.
set -euo pipefail
add() { "$1" -C "${@:2}" 2> /dev/null || "$1" -A "${@:2}"; }
# Maxima runs as the maxima user, under the same rule
for tables in iptables ip6tables; do
  add "$tables" OUTPUT -m owner --uid-owner lean -m conntrack --ctstate NEW -j REJECT
  if id maxima > /dev/null 2>&1; then
    add "$tables" OUTPUT -m owner --uid-owner maxima -m conntrack --ctstate NEW -j REJECT
  fi
done
if id embed > /dev/null 2>&1; then
  own=(-m owner --uid-owner embed -m conntrack --ctstate NEW)
  add iptables OUTPUT "${own[@]}" -p udp --dport 53 -j ACCEPT
  add iptables OUTPUT "${own[@]}" -p tcp --dport 53 -j ACCEPT
  add iptables OUTPUT "${own[@]}" -p tcp --dport 443 -j ACCEPT
  add iptables OUTPUT "${own[@]}" -d 169.254.169.254 -p tcp --dport 80 -j ACCEPT
  add iptables OUTPUT "${own[@]}" -j REJECT
  add ip6tables OUTPUT "${own[@]}" -j REJECT
fi
