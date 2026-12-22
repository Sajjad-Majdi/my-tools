#!/bin/bash
# Keep the phone provider's network on the home line, also while a VPN runs on this PC. The provider sends the sound
# from another address than its SIP server: with a VPN on, a call connects but both sides hear nothing (2026-12-22).
# Usage (root): media-route.sh <network/24> ...   Prints a line only when it changed something.
# Install once: scripts/wsl-setup-route.sh. The answer daemon runs it every 30 s and at every incoming call.
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
read -r _ _ gw _ dev _ < <(ip -4 route show default | sort -t' ' -k1,1 | head -1)
[[ $gw =~ ^[0-9.]+$ && $dev =~ ^[a-z0-9]+$ ]] || { echo "no home gateway"; exit 1; }
for net in "$@"; do
  [[ $net =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.0/24$ ]] || { echo "bad network: $net"; exit 2; }
  ip -4 route show "$net" | grep -q "via $gw dev $dev " && continue
  while ip route del "$net" 2>/dev/null; do :; done
  ip route add "$net" via "$gw" dev "$dev" metric 5 && echo "route $net via $gw $dev"
done
exit 0
