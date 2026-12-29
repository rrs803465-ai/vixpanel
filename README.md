# VixPanel
A small panel for LXD containers with optional nested KVM and Pinggy SSH.

## Install (Ubuntu 22.04/24.04 VPS with systemd)
    git clone https://github.com/YOUR_USERNAME/vixpanel.git && cd vixpanel && sudo sh run.sh

## Appearance
Admin, then Appearance: pick a theme and a background (none, aurora, snow, stars or your own PNG/JPG).

## Notes
- The panel listens on localhost:5000. Open it with `ssh -p 443 -R0:localhost:5000 free.pinggy.io`.
- Free Pinggy tunnels expire after 60 minutes. Each server reconnects itself with a new address; refresh the panel to see it.
- Disk limits need a ZFS, Btrfs or LVM storage pool.
- Root passwords are stored in `vixpanel.db` so the panel can show them. Keep that file private.
