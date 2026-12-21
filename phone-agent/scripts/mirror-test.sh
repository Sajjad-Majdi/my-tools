#!/bin/bash
# Find a reachable Ubuntu mirror from inside the WSL distro (Iran: try local mirrors first).
for m in http://mirror.arvancloud.ir/ubuntu http://ir.archive.ubuntu.com/ubuntu https://ubuntu.pishgaman.net/ubuntu http://archive.ubuntu.com/ubuntu; do
  printf "%s " "$m"; curl -s -m8 -o /dev/null -w "%{http_code} %{time_total}\n" "$m/dists/noble/Release" || echo fail
done
