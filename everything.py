"""What else lives on the host, found automatically."""
import glob, json, os, pwd, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
PATHS = ["/home", "/root", "/opt", "/srv", "/var/www", "/usr/local", "/etc/environment", "/etc/nginx", "/etc/apache2",
         "/etc/mysql", "/etc/postgresql", "/etc/redis", "/etc/mongod.conf", "/etc/docker", "/var/spool/cron", "/etc/cron.d",
         "/var/lib/mysql", "/var/lib/postgresql", "/var/lib/redis", "/var/lib/mongodb", "/var/lib/docker", "/var/lib/containerd"]
SERVICES = ["docker.socket", "docker.service", "containerd.service", "mysql.service", "mariadb.service", "postgresql.service",
            "redis-server.service", "mongod.service", "nginx.service", "apache2.service", "cron.service"]

def out(*a):
    try:
        return subprocess.run(a, capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        return ""

def host():
    paths = [p for p in PATHS if os.path.exists(p)]
    services = [s for s in SERVICES if out("systemctl", "is-active", s) == "active"]
    for unit in glob.glob("/etc/systemd/system/*.service"):
        name = os.path.basename(unit)
        if os.path.islink(unit) or name.startswith(("vix", "snap", "cloudflared")) and not name.startswith("vix-proc-"):
            continue
        paths.append(unit)
        if out("systemctl", "is-active", name) == "active":
            services.append(name)
    users = [{"name": u.pw_name, "uid": u.pw_uid, "home": u.pw_dir, "shell": u.pw_shell}
             for u in pwd.getpwall() if 1000 <= u.pw_uid < 60000]
    snaps = [l.split()[0] for l in out("snap", "list").splitlines()[1:]]
    return paths, services, users, [s for s in snaps if s not in ("lxd", "snapd") and not s.startswith("core")]

def pack(target, paths):
    skip = [HERE, "*/.ssh", "*/.cache", "/root/snap", "/home/*/snap"]
    r = subprocess.run(["tar", "-cpPf", target, *[f"--exclude={s}" for s in skip], *paths], capture_output=True, text=True)
    if r.returncode > 1:  # 1 only means a file changed while being read
        raise RuntimeError("tar: " + r.stderr[-300:])

def storage():
    """Custom volumes from every pool."""
    pools = json.loads(out("lxc", "storage", "list", "--format", "json") or "[]")
    return [(p["name"], v["name"]) for p in pools
            for v in json.loads(out("lxc", "storage", "volume", "list", p["name"], "--format", "json") or "[]") if v["type"] == "custom"]

def default_profile():
    for p in json.loads(out("lxc", "profile", "list", "--format", "json") or "[]"):
        if p["name"] == "default":
            return {"config": p.get("config", {}), "devices": {k: v for k, v in p.get("devices", {}).items() if k not in ("root", "eth0")}}
    return {"config": {}, "devices": {}}
