#!/bin/bash
# Debug: wait up to 5 min for a new incoming INVITE in the daemon's SIP log, then show what happened.
L="$HOME/.phone-agent/ast/var/log/full"
n0=$(grep -a -c '^INVITE sip' "$L")
for i in $(seq 1 100); do
  if [ "$(grep -a -c '^INVITE sip' "$L")" -gt "$n0" ]; then
    echo "INVITE ARRIVED $(date +%T)"; sleep 45
    grep -a -E '^(INVITE|SIP/2.0 [0-9]|CANCEL|BYE)' "$L" | tail -10 | sed 's/[0-9]\{9,\}/<num>/g'; exit 0
  fi
  sleep 3
done
echo "NO INVITE in 5 min"
