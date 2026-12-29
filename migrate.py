"""Move the panel and everything on it to a standby machine. Source: `migrate.py`. Destination: `migrate.py apply`."""
import base64, fcntl, glob, hashlib, json, os, re, shutil, sqlite3, subprocess, sys, threading, time, urllib.request
import db, everything, procs

HERE = os.path.dirname(os.path.abspath(__file__))
WORK, LOG, CHUNK = "/var/lib/vixmig", "/var/log/vix-migrate.log", 8 * 1024 * 1024
os.environ["PATH"] += ":/usr/local/bin:/snap/bin"

def log(msg):
    line = time.strftime("%F %T ") + msg
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

def cmd(*a, check=True, **kw):
    r = subprocess.run(a, capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(a[:3])}: {r.stderr.strip()[-300:]}")
    return r.stdout

def get(k, d=""):
    row = db.q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    return row["v"] if row else d

def put(k, v):
    db.q("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, str(v)))

def containers():
    return {c["name"]: c["status"].lower() for c in json.loads(cmd("lxc", "list", "--format", "json"))}

def cloudflare_setup():
    """Every file and service that makes the existing tunnel work."""
    dirs = [d for d in ["/etc/cloudflared", "/usr/local/etc/cloudflared", "/root/.cloudflared", *glob.glob("/home/*/.cloudflared")] if os.path.isdir(d)]
    units = glob.glob("/etc/systemd/system/cloudflared*.service") + glob.glob("/etc/systemd/system/cloudflared*.timer")
    extra, configs = [], []
    for d in dirs:
        for c in glob.glob(d + "/*.yml") + glob.glob(d + "/*.yaml"):
            configs.append(c)
            with open(c) as f:
                for p in re.findall(r"^\s*credentials-file:\s*[\"']?([^\"'\n#]+)", f.read(), re.M):
                    p = p.strip()
                    if os.path.isfile(p) and os.path.dirname(p) not in dirs:
                        extra.append(p)
    listing = cmd("systemctl", "list-units", "cloudflared*.service", "--state=active", "--plain", "--no-legend", check=False)
    active = [line.split()[0] for line in listing.splitlines() if line.strip() and "update" not in line.split()[0]]
    return dirs + units + extra, active, configs

def get_cloudflared():
    if not shutil.which("cloudflared"):
        arch = "arm64" if os.uname().machine in ("aarch64", "arm64") else "amd64"
        urllib.request.urlretrieve(f"https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch}", "/usr/local/bin/cloudflared")
        os.chmod("/usr/local/bin/cloudflared", 0o755)

def domain_tunnel(token):
    get_cloudflared()
    cmd("cloudflared", "service", "uninstall", check=False)
    cmd("cloudflared", "service", "install", token)

def inside(name, script):
    return cmd("lxc", "exec", name, "--", "bash", "-c", script, check=False, timeout=300).strip()

def in_python(name, call):
    with open(os.path.join(HERE, "procs.py")) as f:
        code = f.read() + "\n" + call
    return cmd("lxc", "exec", name, "--", "python3", "-", input=code, check=False, timeout=300)

def inventory(name):
    """What is running inside a container, so it can be started and checked after the move."""
    inside(name, "command -v pm2 >/dev/null && pm2 save")
    required, optional = [], []
    listing = inside(name, "systemctl list-units --type=service --state=running --plain --no-legend")
    for line in listing.splitlines():
        unit = line.split()[0]
        if unit.startswith(("user@", "getty", "serial-getty", "console-getty", "session-", "run-")):
            continue
        enabled = inside(name, f"systemctl is-enabled '{unit}'") == "enabled"
        (required if enabled and not unit.startswith("vix-proc-") else optional).append(unit)
    loose = json.loads(in_python(name, "print(json.dumps(capture()))") or "[]")
    return {"loose": loose, "required": required, "optional": optional, "docker": inside(name, "command -v docker >/dev/null && docker ps -q").split()}

def revive(name, inv):
    """Start whatever was running before; return (failures, warnings)."""
    inside(name, "timeout 120 systemctl is-system-running --wait")
    in_python(name, f"restore(json.loads({json.dumps(json.dumps(inv['loose']))}))")
    for unit in inv["required"] + inv["optional"]:
        inside(name, f"systemctl is-active -q '{unit}' || systemctl start '{unit}'")
    for cid in inv["docker"]:
        inside(name, f"docker start '{cid}'")
    inside(name, "command -v pm2 >/dev/null && pm2 resurrect")
    time.sleep(15)
    down = lambda units: [f"{name}: {u}" for u in units if inside(name, f"systemctl is-active '{u}'") != "active"]
    failed = down(inv["required"])
    failed += [f"{name}: docker {c}" for c in inv["docker"] if inside(name, f"docker inspect -f '{{{{.State.Running}}}}' '{c}'") != "true"]
    return failed, down(inv["optional"])

def lxd_config():
    """Custom profiles, extra networks, custom volumes and every container's settings."""
    listing = lambda *a: json.loads(cmd("lxc", *a, "--format", "json"))
    profiles = {p["name"]: cmd("lxc", "profile", "show", p["name"]) for p in listing("profile", "list") if p["name"] != "default"}
    networks = {n["name"]: cmd("lxc", "network", "show", n["name"]) for n in listing("network", "list") if n.get("managed") and n["name"] != "lxdbr0"}
    return profiles, networks, everything.storage()

# ---------- source side ----------
def send(node, path, name):
    """Upload in chunks; chunks the destination already holds are skipped."""
    import nodes
    hashes, sent = [], 0
    with open(path, "rb") as f:
        while data := f.read(CHUNK):
            h = hashlib.sha256(data).hexdigest()
            hashes.append(h)
            for attempt in range(5):
                try:
                    if not nodes.call(node["url"], "/have", node["token"], {"sha": h})["have"]:
                        nodes.call(node["url"], "/chunk", node["token"], {"sha": h, "data": base64.b64encode(data).decode()}, timeout=90)
                        sent += 1
                    break
                except RuntimeError:
                    if attempt == 4:
                        raise
                    time.sleep(10)
    log(f"{name}: sent {sent} of {len(hashes)} chunks")
    os.remove(path)
    return hashes

def export(name):
    path = f"{WORK}/{name}.tar"
    if os.path.exists(path):
        os.remove(path)
    cmd("lxc", "export", name, path, "--compression", "none")  # snapshots included
    return path

def migrate():
    import nodes
    os.makedirs(WORK, mode=0o700, exist_ok=True)
    lock = open(WORK + "/lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    put("last_try", int(time.time()))
    ids = get("standby").split(",")
    ready = [n for n in nodes.overview() if str(n["id"]) in ids and n["setup"] == "ready"]
    if not ready:
        return log("No ready standby machine. Add one with link.py and tick it as standby.")
    pick = min(ready, key=lambda n: n["stats"].get("uptime_hours", 999))  # freshest lease
    node = db.q("SELECT * FROM nodes WHERE id=?", (pick["id"],), one=True)
    if db.q("SELECT 1 FROM vps WHERE status='creating'"):
        return log("A server is still being created. Will retry later.")
    local = {n: s for n, s in containers().items() if n != "vix-pre-copy"}  # every container here, panel-made or not
    running = [n for n, s in local.items() if s == "running"]
    services = get("services").split()
    stopped = False
    try:
        log(f"Migration to {node['name']} started. First copy runs while servers stay online.")
        for n in local:
            if n in running:
                cmd("lxc", "snapshot", n, "vixpre", "--reuse")
                cmd("lxc", "copy", f"{n}/vixpre", "vix-pre-copy")
                try:
                    cmd("lxc", "export", "vix-pre-copy", f"{WORK}/{n}.tar", "--instance-only", "--compression", "none")
                    send(node, f"{WORK}/{n}.tar", n + " (first copy)")
                finally:
                    cmd("lxc", "delete", "vix-pre-copy", "--force", check=False)
                    cmd("lxc", "delete", f"{n}/vixpre", check=False)
        log("Recording the services running inside each container.")
        inv = {n: inventory(n) for n in running}
        profiles, networks, volumes = lxd_config()
        auto_paths, auto_services, users, snaps = everything.host()
        services = list(dict.fromkeys(services + auto_services))
        loose = procs.capture()
        log("Freezing the panel and stopping servers for the final copy.")
        put("frozen", "1")
        stopped = True
        for n in running:
            cmd("lxc", "stop", n, "--timeout", "90")
        for s in services:
            cmd("systemctl", "stop", s)
        manifest = {"containers": {n: send(node, export(n), n) for n in local}, "running": running, "services": services,
                    "inside": inv, "users": users, "snaps": snaps, "loose": loose, "default": everything.default_profile(), "profiles": profiles, "networks": networks,
                    "configs": {n: cmd("lxc", "config", "show", n, "--expanded") for n in local}}
        manifest["volumes"] = {}
        for pool, v in volumes:
            path = f"{WORK}/volume-{pool}-{v}.tar"
            if os.path.exists(path):
                os.remove(path)
            cmd("lxc", "storage", "volume", "export", pool, v, path, "--compression", "none")
            manifest["volumes"][f"{pool}/{v}"] = send(node, path, "volume " + v)
        paths = list(dict.fromkeys(auto_paths + [p for p in get("paths").split() if p.startswith("/") and os.path.exists(p)]))
        if paths:
            everything.pack(WORK + "/files.tar", paths)
            manifest["files"] = send(node, WORK + "/files.tar", "host files")
        manifest["packages"] = cmd("apt-mark", "showmanual").split()
        copy = WORK + "/db"
        src, dst = sqlite3.connect(db.PATH), sqlite3.connect(copy)
        with dst:
            src.backup(dst)
            dst.execute("DELETE FROM nodes WHERE id=?", (node["id"],))
            dst.execute("DELETE FROM placement WHERE node=?", (node["id"],))
            for k, v in (("frozen", "0"), ("moved_to", ""), ("last_try", "0"),
                         ("standby", ",".join(i for i in ids if i != str(node["id"])))):
                dst.execute("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, v))
        src.close(); dst.close()
        manifest["db"] = send(node, copy, "panel database")
        state = [".secret"] + (["static/uploads"] if os.path.isdir(f"{HERE}/static/uploads") else [])
        cmd("tar", "-cf", WORK + "/state.tar", "-C", HERE, *state)
        manifest["state"] = send(node, WORK + "/state.tar", "panel files")
        files, units, configs = cloudflare_setup()
        if files:
            cmd("tar", "-cpPf", WORK + "/cf.tar", *files)
            manifest["cf"] = {"chunks": send(node, WORK + "/cf.tar", "Cloudflare setup"), "units": units,
                              "config": next((c for c in configs if os.path.basename(c).startswith("config.")), "")}
        else:
            log("No Cloudflare configuration files found on this machine.")
        manifest["token"] = get("cf_token")
        log("Restoring on the new machine.")
        nodes.call(node["url"], "/apply", node["token"], manifest)
        for _ in range(720):
            time.sleep(10)
            try:
                status = nodes.call(node["url"], "/applied", node["token"])
            except RuntimeError:
                continue
            if status.get("state") in ("ok", "failed"):
                break
        else:
            status = {"state": "failed", "error": "timed out"}
        if status["state"] != "ok":
            raise RuntimeError(status.get("error", "restore failed"))
    except BaseException as e:
        log(f"FAILED: {e}. Rolling back; this machine stays live.")
        try:
            nodes.call(node["url"], "/abort", node["token"], {})
        except RuntimeError:
            log("Could not reach the new machine to stop it. Check it by hand.")
        if stopped:
            for s in services:
                cmd("systemctl", "start", s, check=False)
            for n in running:
                cmd("lxc", "start", n, check=False)
        put("frozen", "0")
        return
    for w in status.get("warnings", []):
        log(f"Warning, not running after the move: {w}")
    where = status.get("url") or "your domain"
    put("moved_to", where)
    for n in local:
        cmd("lxc", "config", "set", n, "boot.autostart", "false", check=False)
    for u in units:
        cmd("systemctl", "disable", "--now", u, check=False)
    if get("cf_token") and not units:
        cmd("cloudflared", "service", "uninstall", check=False)
    try:
        nodes.call(node["url"], "/retire", node["token"], {})
    except RuntimeError:
        pass
    log(f"DONE. The panel now runs on {node['name']}: {where}")
    print(f"\nNEW PANEL: {where}\n")

# ---------- destination side ----------
def status(**data):
    with open(WORK + "/status.json", "w") as f:
        json.dump(data, f)

def build(hashes, path):
    with open(path, "wb") as out:
        for h in hashes:
            with open(f"{WORK}/{h}", "rb") as part:
                shutil.copyfileobj(part, out)
    return path

def apply():
    with open(WORK + "/manifest.json") as f:
        m = json.load(f)
    try:
        status(state="working")
        if m["packages"]:
            cmd("apt-get", "update", check=False)
            if subprocess.run(["apt-get", "install", "-y", *m["packages"]], capture_output=True).returncode:
                for p in m["packages"]:
                    cmd("apt-get", "install", "-y", p, check=False)
        for u in m["users"]:
            cmd("useradd", "-M", "-u", str(u["uid"]), "-d", u["home"], "-s", u["shell"], u["name"], check=False)
        for snap in m["snaps"]:
            if subprocess.run(["snap", "install", snap], capture_output=True).returncode:
                cmd("snap", "install", snap, "--classic", check=False)
        for s in m["services"]:
            cmd("systemctl", "stop", s, check=False)  # do not overwrite a live database
        if "files" in m:
            cmd("tar", "-xpPf", build(m["files"], WORK + "/files.tar"))
        os.makedirs("/var/lib/vixpanel-export", mode=0o700, exist_ok=True)
        with open("/var/lib/vixpanel-export/lxd-config.json", "w") as f:
            json.dump({k: m[k] for k in ("profiles", "networks", "configs", "inside")}, f, indent=2)
        for kind, items in (("network", m["networks"]), ("profile", m["profiles"])):
            for item, text in items.items():
                cmd("lxc", kind, "create", item, check=False)
                cmd("lxc", kind, "edit", item, input=text)
        for k, v in m["default"]["config"].items():
            cmd("lxc", "profile", "set", "default", f"{k}={v}", check=False)
        for dev, c in m["default"]["devices"].items():
            cmd("lxc", "profile", "device", "add", "default", dev, c["type"], *[f"{k}={v}" for k, v in c.items() if k != "type"], check=False)
        for volume, hashes in m["volumes"].items():
            pool, vol = volume.split("/")
            path = build(hashes, f"{WORK}/volume-{pool}-{vol}.tar")
            cmd("lxc", "storage", "create", pool, "dir", check=False)  # no-op if it exists
            cmd("lxc", "storage", "volume", "delete", pool, vol, check=False)
            cmd("lxc", "storage", "volume", "import", pool, path, vol)
            os.remove(path)
        for name, hashes in m["containers"].items():
            path = build(hashes, f"{WORK}/{name}.tar")
            cmd("lxc", "delete", name, "--force", check=False)
            cmd("lxc", "import", path, name, "--storage", "vixpool")
            os.remove(path)
        for name in m["running"]:
            cmd("lxc", "start", name)
        shutil.copy(build(m["db"], WORK + "/db"), os.path.join(HERE, "vixpanel.db"))
        cmd("tar", "-xf", build(m["state"], WORK + "/state.tar"), "-C", HERE)
        cf, units = m.get("cf"), []
        if cf:
            get_cloudflared()
            cmd("tar", "-xpPf", build(cf["chunks"], WORK + "/cf.tar"))
            units = list(cf["units"])
            binary = shutil.which("cloudflared")
            if not os.path.exists("/usr/bin/cloudflared"):
                os.symlink(binary, "/usr/bin/cloudflared")  # copied services expect the old path
            if not os.path.exists("/usr/local/bin/cloudflared"):
                os.symlink(binary, "/usr/local/bin/cloudflared")
            if not units and cf["config"]:  # it was started by hand before: make it a service
                import link
                link.service("cloudflared", f"{binary} --no-autoupdate tunnel --config {cf['config']} run")
                units = ["cloudflared.service"]
        cmd("sh", os.path.join(HERE, "run.sh"), stdin=subprocess.DEVNULL)
        cmd("systemctl", "daemon-reload")
        for s in m["services"]:
            cmd("systemctl", "enable", "--now", s)
        procs.restore(m["loose"])
        time.sleep(30)
        failed, warnings = [], []
        for name, inv in m["inside"].items():
            f, w = revive(name, inv)
            failed += f
            warnings += w
        found = containers()
        bad = [n for n in m["running"] if found.get(n) != "running"]
        bad += [s for s in m["services"] if cmd("systemctl", "is-active", s, check=False).strip() != "active"]
        bad += failed
        if bad:
            raise RuntimeError("not running after restore: " + ", ".join(bad))
        urllib.request.urlopen("http://127.0.0.1:5000/login", timeout=20)
        url = ""
        if units:
            for u in units:
                cmd("systemctl", "enable", u)
                cmd("systemctl", "restart", u)
            time.sleep(10)
            down = [u for u in units if cmd("systemctl", "is-active", u, check=False).strip() != "active"]
            if down:
                raise RuntimeError("Cloudflare tunnel did not start: " + ", ".join(down))
        elif m["token"]:
            domain_tunnel(m["token"])
        else:
            import link
            link.service("vix-panel-tunnel", f"{shutil.which('cloudflared')} tunnel --no-autoupdate --url http://127.0.0.1:5000",
                         "StandardOutput=append:/var/log/vix-panel-tunnel.log\nStandardError=append:/var/log/vix-panel-tunnel.log\n")
            cmd("systemctl", "daemon-reload")
            cmd("systemctl", "enable", "--now", "vix-panel-tunnel")
            for _ in range(60):
                time.sleep(2)
                with open("/var/log/vix-panel-tunnel.log") as f:
                    found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", f.read())
                if found:
                    url = found[-1]
                    break
            if not url:
                raise RuntimeError("no new panel URL")
        status(state="ok", url=url, warnings=warnings)
    except Exception as e:
        status(state="failed", error=str(e))

def abort_apply():
    try:
        with open(WORK + "/manifest.json") as f:
            m = json.load(f)
    except OSError:
        return
    cmd("systemctl", "disable", "--now", "vixpanel", "vix-panel-tunnel", check=False)
    for u in m.get("cf", {}).get("units") or ["cloudflared.service"]:
        cmd("systemctl", "disable", "--now", u, check=False)
    for n in m["containers"]:
        cmd("lxc", "stop", n, "--force", check=False)
        cmd("lxc", "config", "set", n, "boot.autostart", "false", check=False)
    for s in m["services"]:
        cmd("systemctl", "stop", s, check=False)

# ---------- panel page and schedule ----------
def start():
    cmd("systemd-run", "--collect", "--unit", "vix-migrate", sys.executable, os.path.join(HERE, "migrate.py"))

def uptime():
    with open("/proc/uptime") as f:
        return float(f.read().split()[0]) / 3600

def scheduler():
    while True:
        time.sleep(60)
        try:
            if (get("auto") == "1" and not get("moved_to") and uptime() >= float(get("after", "17"))
                    and time.time() - int(get("last_try", "0")) > 900):
                start()
        except Exception as e:
            log(f"Scheduler: {e}")

def register(app, need):
    if get("after") in ("21", "21.0"):
        put("after", "17")
    from flask import flash, redirect, render_template, request
    if get("frozen") == "1" and not get("moved_to") and subprocess.run(["systemctl", "is-active", "-q", "vix-migrate"]).returncode:
        put("frozen", "0")  # left over from an interrupted run

    @app.before_request
    def frozen():
        if request.method == "POST" and get("frozen") == "1" and request.path not in ("/login", "/logout"):
            return ("This panel is migrating or has moved. Changes are paused.", 503)

    @app.context_processor
    def moved():
        return dict(moved_to=get("moved_to"), frozen=get("frozen") == "1")

    @app.route("/admin/migration", methods=["GET", "POST"])
    def migration():
        need(admin=True)
        if request.method == "POST":
            f = request.form
            if "now" in f:
                try:
                    start()
                    flash("Migration started. Follow the log below.")
                except (RuntimeError, OSError) as e:
                    flash(str(e))
            else:
                token = f.get("cf_token", "").strip().split(" ")[-1]
                try:
                    hours = min(max(float(f.get("after", 17)), 0.1), 720)
                    if token:
                        domain_tunnel(token)
                        put("cf_token", token)
                    put("after", hours)
                    put("auto", "1" if "auto" in f else "0")
                    put("standby", ",".join(f.getlist("standby")))
                    put("paths", f.get("paths", ""))
                    put("services", f.get("services", ""))
                    flash("Saved.")
                except (ValueError, RuntimeError, OSError) as e:
                    flash(f"Not saved: {e}")
            return redirect("/admin/migration")
        import nodes
        try:
            with open(LOG) as fh:
                lines = "".join(fh.readlines()[-60:])
        except OSError:
            lines = "No migrations yet."
        return render_template("migration.html", machines=nodes.overview(), up=round(uptime(), 1), lines=lines,
                               after=get("after", "17"), auto=get("auto") == "1", chosen=get("standby").split(","),
                               paths=get("paths"), services=get("services"), has_token=bool(get("cf_token")))
    threading.Thread(target=scheduler, daemon=True).start()

if __name__ == "__main__":
    apply() if sys.argv[1:] == ["apply"] else migrate()
