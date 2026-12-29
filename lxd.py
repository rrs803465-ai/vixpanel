import os, re, subprocess, time
import nodes

IMAGE = os.getenv("VIX_IMAGE", "ubuntu:24.04")

def target(args):
    """The server name in an lxc command, to find which machine holds it."""
    verb = args[0]
    if verb == "list" and args[1].startswith("-"):
        return ""
    if verb == "file":
        return args[2 if args[1] == "pull" else 3].split("/")[0]
    if verb == "query":
        return args[1].split("/")[3]
    i = {"launch": 2, "config": 3}.get(verb, 1)
    return args[i].strip("^$")

def run(args, data=None, timeout=600):
    node = nodes.of(target(args))
    if node:
        return nodes.run(node, list(args), data, timeout)
    return subprocess.run(["lxc", *args], input=data or b"", capture_output=True, timeout=timeout)

def lxc(*args, data=None, timeout=600):
    r = run(args, data.encode() if data else None, timeout)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace").strip()[-400:] or "lxc command failed")
    return r.stdout.decode(errors="replace")

def sh(name, script, data=None):
    return lxc("exec", name, "--", "bash", "-c", script, data=data)

TUNNEL = """[Unit]
Description=Pinggy SSH tunnel
After=network-online.target ssh.service
[Service]
ExecStartPre=/bin/sh -c ': > /var/log/pinggy.log'
ExecStart=/usr/bin/ssh -T -p 443 -i /root/.ssh/pinggy -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -o ExitOnForwardFailure=yes -R0:localhost:22 tcp@free.pinggy.io
StandardOutput=append:/var/log/pinggy.log
StandardError=append:/var/log/pinggy.log
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
"""

def create(name, cpu, ram, disk, kvm, password):
    lxc("launch", IMAGE, name, "-s", "vixpool", "-c", f"limits.cpu={cpu}", "-c", f"limits.memory={ram}MiB",
        "-c", "security.nesting=true", "-d", f"root,size={disk}GiB")
    sh(name, "cloud-init status --wait >/dev/null 2>&1; export DEBIAN_FRONTEND=noninteractive; "
             "apt-get update -q && apt-get install -yq openssh-server openssh-client")
    sh(name, "chpasswd", f"root:{password}\n")
    sh(name, "printf 'PermitRootLogin yes\\nPasswordAuthentication yes\\n' > /etc/ssh/sshd_config.d/00-vix.conf; "
             "mkdir -p /root/.ssh; ssh-keygen -q -t ed25519 -N '' -f /root/.ssh/pinggy")
    sh(name, "cat > /etc/systemd/system/vix-tunnel.service", TUNNEL)
    sh(name, "systemctl daemon-reload; systemctl enable ssh vix-tunnel; systemctl restart ssh vix-tunnel")
    if kvm:
        enable_kvm(name)

def enable_kvm(name):
    if not nodes.of(name) and not os.path.exists("/dev/kvm"):
        raise RuntimeError("This host has no /dev/kvm. Turn on nested virtualization at your provider.")
    lxc("config", "device", "add", name, "kvm", "unix-char", "path=/dev/kvm", "mode=0666")
    sh(name, "DEBIAN_FRONTEND=noninteractive apt-get install -yq qemu-system-x86 qemu-utils")

def ssh_address(name):
    try:
        found = re.findall(r"tcp://([\w.-]+):(\d+)", sh(name, "cat /var/log/pinggy.log"))
    except (RuntimeError, subprocess.TimeoutExpired):
        return None
    return f"ssh root@{found[-1][0]} -p {found[-1][1]}" if found else None

def regenerate_ssh(name):
    # the service empties its log on start, so any address found is the new one
    sh(name, ": > /var/log/pinggy.log; systemctl restart vix-tunnel")
    for _ in range(10):
        time.sleep(1.5)
        address = ssh_address(name)
        if address:
            return address
    return None

def disk_usage(name):
    try:
        used, size = sh(name, "df -BM --output=used,size / | tail -1").replace("M", "").split()
        return f"{int(used) / 1024:.1f} of {int(size) / 1024:.1f} GB used"
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return None

def state(name):
    try:
        return lxc("list", f"^{name}$", "-c", "s", "--format", "csv", timeout=30).strip().lower() or "missing"
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return "unknown"
