#!/bin/bash
# Restart the running answer daemon with new code (Git Bash on Windows): bash scripts/restart.sh. Refuses during a call.
cd "$(dirname "$0")/.." || exit 1
grep -q '"active_call": ""' data/daemon-status.json || { echo "a call is active (or no status): not restarted"; exit 1; }
rm -f data/daemon/answer.exit
MSYS_NO_PATHCONV=1 wsl.exe -d "${PA_DISTRO:-phone-agent}" -- bash -c 'pkill -TERM -f "[p]hone_agent answer"'
for i in $(seq 25); do [ -f data/daemon/answer.exit ] && break; sleep 1; done; sleep 1
wscript.exe "$(cygpath -w answer-hidden.vbs)"
for i in $(seq 40); do sleep 1; grep -q "answering as" data/daemon/answer.log 2>/dev/null && break; done
sleep 2; cat data/daemon-status.json; echo
