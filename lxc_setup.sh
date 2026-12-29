#!/bin/sh
# LXD, storage pool and networking
set -eu
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=600 update -q
apt-get -o DPkg::Lock::Timeout=600 install -yq python3 python3-pip snapd git openssh-client iptables
apt-get -o DPkg::Lock::Timeout=600 install -yq python3-venv

systemctl enable --now snapd.socket
snap wait system seed.loaded
snap list lxd >/dev/null 2>&1 || snap install lxd
export PATH="$PATH:/snap/bin"
lxd waitready --timeout=120
# initialise only if LXD has no network or disk yet
if ! lxc profile show default | grep -q 'type: nic'; then lxd init --auto; fi

modprobe kvm_intel 2>/dev/null || modprobe kvm_amd 2>/dev/null || true
[ -e /dev/kvm ] || echo "Note: no /dev/kvm here, so nested KVM will be unavailable."

# Docker sets FORWARD to DROP, which cuts containers off the internet
if iptables -L DOCKER-USER >/dev/null 2>&1; then
  iptables -I DOCKER-USER -i lxdbr0 -j ACCEPT
  iptables -I DOCKER-USER -o lxdbr0 -j ACCEPT
fi

# a ZFS (or Btrfs) pool gives every server its own dedicated disk size
if ! lxc storage show vixpool >/dev/null 2>&1; then
  POOL_GB=${VIX_POOL_GB:-$(df -BG --output=avail /var | tail -1 | tr -dc 0-9 | awk '{print int($1*0.8)}')}
  modprobe zfs 2>/dev/null || true
  lxc storage create vixpool zfs size="${POOL_GB}GiB" || lxc storage create vixpool btrfs size="${POOL_GB}GiB" \
    || { echo "Could not create a ZFS or Btrfs pool, so disk limits cannot be enforced."; exit 1; }
fi

