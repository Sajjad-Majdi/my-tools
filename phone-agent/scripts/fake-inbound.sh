#!/bin/bash
# Test: push a fake incoming call into the running answer daemon (plays hello-world, then 25 s of silence).
asterisk -C "$HOME/.phone-agent/ast/etc/asterisk.conf" -rx 'channel originate Local/s@pa-inbound application Playback hello-world&silence/10&silence/10&silence/5'
