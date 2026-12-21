#!/bin/bash
# One-time setup of the phone-agent WSL distro (run as root). Iranian mirrors from the first command.
set -euo pipefail
MIRROR="${APT_MIRROR:-http://mirror.arvancloud.ir/ubuntu}"
PIP_INDEX="${PIP_INDEX:-https://mirror-pypi.runflare.com/simple}"
cat > /etc/apt/sources.list.d/ubuntu.sources <<SRC
Types: deb
URIs: $MIRROR
Suites: noble noble-updates noble-security
Components: main restricted universe multiverse
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
SRC
rm -f /etc/apt/sources.list
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends asterisk asterisk-core-sounds-en python3-venv python3-pip ca-certificates sox
systemctl disable asterisk 2>/dev/null || true
service asterisk stop 2>/dev/null || true
id pa >/dev/null 2>&1 || useradd -m -s /bin/bash pa
cat > /etc/wsl.conf <<CONF
[user]
default=pa
[boot]
systemd=false
[interop]
appendWindowsPath=false
CONF
sudo -u pa python3 -m venv /home/pa/venv
sudo -u pa /home/pa/venv/bin/pip install -q -i "$PIP_INDEX" websockets numpy soxr scipy pillow
asterisk -V
/home/pa/venv/bin/python -c "import websockets, numpy, soxr; print('python ok', websockets.__version__, soxr.__version__)"
