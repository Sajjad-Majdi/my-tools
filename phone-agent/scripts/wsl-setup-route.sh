#!/bin/bash
# Once, as root inside the distro: lets the user "pa" run media-route.sh (and nothing else) as root.
set -e
D=$(dirname "$(readlink -f "$0")")
tr -d '\r' < "$D/media-route.sh" > /usr/local/sbin/pa-media-route
chown root:root /usr/local/sbin/pa-media-route; chmod 755 /usr/local/sbin/pa-media-route
echo 'pa ALL=(root) NOPASSWD: /usr/local/sbin/pa-media-route' > /etc/sudoers.d/pa-media-route
chmod 440 /etc/sudoers.d/pa-media-route; visudo -cf /etc/sudoers.d/pa-media-route
