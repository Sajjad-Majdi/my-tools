#!/bin/bash
# Run one Asterisk CLI command on the running daemon: scripts/ast-cli.sh "pjsip show registrations"
asterisk -C "$HOME/.phone-agent/ast/etc/asterisk.conf" -rx "$*"
