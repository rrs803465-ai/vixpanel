"""Capture programs started by hand (nohup, screen, tmux) and recreate them as systemd services."""
import glob, hashlib, json, os, pwd, subprocess

SKIP = {"bash", "sh", "zsh", "fish", "dash", "sshd", "screen", "SCREEN", "tmux", "tmux: server", "sudo", "su", "login",
        "vim", "nano", "less", "top", "htop", "tail", "sftp-server", "ssh-agent", "systemd", "(sd-pam)", "dbus-daemon",
        "gpg-agent", "agetty", "cloudflared", "lxc", "lxd", "apt", "apt-get", "dpkg"}

def read(path):
    with open(path, "rb") as f:
        return f.read().decode(errors="replace")

def capture():
    mine, p = set(), os.getpid()
    while p > 1:
        mine.add(p)
        p = int(read(f"/proc/{p}/stat").rsplit(")", 1)[1].split()[1])
    found = {}
    for d in glob.glob("/proc/[0-9]*"):
        try:
            pid = int(d[6:])
            args = read(d + "/cmdline").rstrip("\0").split("\0")
            group = read(d + "/cgroup").strip().split(":")[-1]
            last = group.rstrip("/").split("/")[-1]
            name = read(d + "/comm").strip()
            if (pid == 1 or pid in mine or not args[0] or name in SKIP or "migrate.py" in " ".join(args)
                    or last.endswith(".service") or last == "init.scope" or "lxc.payload" in group or "docker" in group):
                continue
            ppid = int(read(d + "/stat").rsplit(")", 1)[1].split()[1])
            found[pid] = (ppid, {"args": args, "exe": os.readlink(d + "/exe"), "cwd": os.readlink(d + "/cwd"),
                                 "user": pwd.getpwuid(os.stat(d).st_uid).pw_name,
                                 "env": [e for e in read(d + "/environ").split("\0") if "=" in e and "\n" not in e]})
        except (OSError, KeyError, IndexError, ValueError):
            pass
    return [info for ppid, info in found.values() if ppid not in found]  # children come back with their parent

def quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$").replace("\n", "\\n") + '"'

def restore(items):
    for i in items:
        name = "vix-proc-" + hashlib.sha1(json.dumps([i["args"], i["cwd"], i["user"]]).encode()).hexdigest()[:10]
        env = "".join(f"Environment={quote(e).replace('$$', '$')}\n" for e in i["env"])
        command = " ".join(quote(a) for a in [i["exe"], *i["args"][1:]])
        unit = (f"[Unit]\nAfter=network-online.target\n[Service]\nUser={i['user']}\nWorkingDirectory=-{i['cwd']}\n{env}"
                f"ExecStart={command}\nRestart=on-failure\n[Install]\nWantedBy=multi-user.target\n")
        with open(os.open(f"/etc/systemd/system/{name}.service", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(unit)
        subprocess.run(["systemctl", "daemon-reload"])
        subprocess.run(["systemctl", "enable", "--now", name])
