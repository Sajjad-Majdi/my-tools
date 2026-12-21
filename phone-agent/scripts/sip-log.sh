#!/bin/bash
# Turn the PJSIP message log on (or off with "off") in the running daemon; with "reg" also refresh the registration.
A="asterisk -C $HOME/.phone-agent/ast/etc/asterisk.conf -rx"
if [ "$1" = "off" ]; then $A "pjsip set logger off"; exit; fi
$A "pjsip set logger on"
[ "$1" = "reg" ] && $A "pjsip send register asiatech-reg"
sleep 4
grep -a -E "^(REGISTER|INVITE|SIP/2.0|Contact|Via|To|From):" "$HOME/.phone-agent/ast/var/log/full" | tail -24 | sed 's/[0-9]\{9,\}/<num>/g'
