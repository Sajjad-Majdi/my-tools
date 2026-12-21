#!/bin/bash
# Re-render only extensions.conf for the running daemon and reload the dialplan (no restart, line stays registered).
cd "$(dirname "$0")/.."
R="$HOME/.phone-agent/ast/etc"
python3 - "$R" <<'PY'
import re, sys, pathlib
r = pathlib.Path(sys.argv[1]); cur = (r / "extensions.conf").read_text()
vals = dict(re.findall(r"^(PA_AS|PA_ANSWER|PA_RING)=(.*)$", cur, re.M))
t = pathlib.Path("asterisk/templates/extensions.conf.tmpl").read_text()
t = t.replace("${AS_PORT}", vals["PA_AS"].split(":")[1]).replace("${ANSWER}", vals["PA_ANSWER"]).replace("${RING}", vals["PA_RING"])
(r / "extensions.conf").write_text(t)
PY
asterisk -C "$R/asterisk.conf" -rx "dialplan reload"
asterisk -C "$R/asterisk.conf" -rx "dialplan show s@pa-inbound" | grep PA_UUID
