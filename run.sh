#!/bin/sh
# VixPanel installer: sudo sh run.sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo sh run.sh"; exit 1; }
cd "$(dirname "$0")"
DIR="$(pwd)"
[ -d /run/systemd/system ] || { echo "systemd is required (a real VPS or VM, not Docker or Codespaces)."; exit 1; }

sh ./lxc_setup.sh
export PATH="$PATH:/snap/bin"

echo "==> Creating the Python environment"
python3 -m venv --clear venv
echo "==> Downloading Python packages"
venv/bin/pip install --timeout 30 --retries 3 -r requirements.txt
echo "==> Panel setup (answer the questions below)"
venv/bin/python setup.py   # asks you to choose the admin password

cat > /etc/systemd/system/vixpanel.service <<UNIT
[Unit]
Description=VixPanel
After=network-online.target snap.lxd.daemon.service
Wants=network-online.target
[Service]
WorkingDirectory=$DIR
Environment=PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/snap/bin
ExecStart="$DIR/venv/bin/python" app.py
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable vixpanel
systemctl restart vixpanel

echo
echo "VixPanel is running in the background at http://localhost:5000"
echo "To open it from elsewhere (temporary HTTPS link):"
echo "  ssh -p 443 -R0:localhost:5000 free.pinggy.io"
echo "Logs: journalctl -u vixpanel -f"
