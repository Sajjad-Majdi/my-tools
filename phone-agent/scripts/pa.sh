#!/bin/bash
# Run the phone agent inside the phone-agent WSL distro. Env vars come from Windows through WSLENV.
cd "$(dirname "$(readlink -f "$0")")/.." && exec "${PA_VENV:-$HOME/venv}/bin/python" -m phone_agent "$@"
