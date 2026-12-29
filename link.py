#!/usr/bin/env python3
"""Turn this machine into a VixPanel node:  sudo python3 link.py  (no panel is hosted here)."""
import base64, hashlib, hmac, json, os, platform, re, secrets, shutil, subprocess, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CONF, LOG = "/etc/vixnode.json", "/var/log/vix-cloudflared.log"
jobs, lock = {}, threading.Lock()

def load():
    try:
        with open(CONF) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def store(c):
    with open(os.open(CONF, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(c, f)

def stats():
    m = {"hostname": platform.node(), "kvm": os.path.exists("/dev/kvm"), "cpu_cores": os.cpu_count()}
    try:
        with open("/proc/meminfo") as f:
            mem = {l.split(":")[0]: int(l.split()[1]) for l in f}
        with open("/proc/uptime") as f:
            m["uptime_hours"] = round(float(f.read().split()[0]) / 3600, 1)
        m["load"] = round(os.getloadavg()[0], 2)
        m["ram_used_gb"] = round((mem["MemTotal"] - mem["MemAvailable"]) / 1048576, 1)
        m["ram_total_gb"] = round(mem["MemTotal"] / 1048576, 1)
    except (OSError, KeyError, ValueError):
        pass
    d = shutil.disk_usage("/")
    m["disk_used_gb"], m["disk_total_gb"] = d.used // 2**30, d.total // 2**30
    return m

def setup():
    with open("/var/log/vix-setup.log", "w") as log:
        rc = subprocess.run(["sh", os.path.join(HERE, "lxc_setup.sh")], stdout=log, stderr=log).returncode
    c = load(); c["setup"] = "ready" if rc == 0 else "failed"; store(c)

def execute(job, args, data, timeout):
    try:
        r = subprocess.run(["lxc", *args], input=data, capture_output=True, timeout=timeout)
        out = (r.returncode, r.stdout, r.stderr)
    except (OSError, subprocess.TimeoutExpired) as e:
        out = (1, b"", str(e).encode())
    job["result"] = {"code": out[0], "out": base64.b64encode(out[1]).decode(), "err": out[2].decode(errors="replace")}
    job["done"].set()

class Agent(BaseHTTPRequestHandler):
    bad = 0

    def reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if 0 < n < 32 * 1024 * 1024 else {}

    def authed(self):
        token = load().get("token", "")
        return bool(token) and hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

    def wait(self, jid):
        job = jobs.get(jid)
        if not job:
            return self.reply(404, {"error": "no such job"})
        if not job["done"].wait(20):  # stay under the tunnel's request time limit
            return self.reply(200, {"job": jid})
        jobs.pop(jid, None)
        self.reply(200, job["result"])

    def do_GET(self):
        if not self.authed():
            return self.reply(401, {"error": "unauthorized"})
        if self.path == "/applied":
            try:
                with open("/var/lib/vixmig/status.json") as f:
                    return self.reply(200, json.load(f))
            except (OSError, ValueError):
                return self.reply(200, {"state": "working"})
        if self.path.startswith("/job/"):
            return self.wait(self.path[5:])
        state, found = load().get("setup", "installing"), {}
        if state == "ready":
            try:
                r = subprocess.run(["lxc", "list", "--format", "json"], capture_output=True, timeout=15)
                found = {c["name"]: c["status"].lower() for c in json.loads(r.stdout)}
            except (OSError, ValueError, subprocess.TimeoutExpired):
                state = "lxd not responding"
        self.reply(200, {"setup": state, "stats": stats(), "servers": found})

    def do_POST(self):
        try:
            d = self.body()
            if self.path == "/link":
                with lock:
                    c = load()
                    if Agent.bad >= 5 or not c.get("code") or not hmac.compare_digest(str(d.get("code", "")).encode(), c["code"].encode()):
                        Agent.bad += 1
                        return self.reply(403, {"error": "wrong or used code; run link.py again"})
                    c.update(code="", token=secrets.token_urlsafe(32), setup="ready" if c.get("setup") == "ready" else "installing")
                    store(c)
                    if c["setup"] != "ready":
                        threading.Thread(target=setup, daemon=True).start()
                return self.reply(200, {"token": c["token"]})
            if not self.authed():
                return self.reply(401, {"error": "unauthorized"})
            work = "/var/lib/vixmig"
            os.makedirs(work, mode=0o700, exist_ok=True)
            tool = [sys.executable, os.path.join(HERE, "migrate.py")]
            if self.path in ("/have", "/chunk"):
                sha = str(d["sha"])
                if not re.fullmatch(r"[0-9a-f]{64}", sha):
                    return self.reply(400, {"error": "bad hash"})
                if self.path == "/have":
                    return self.reply(200, {"have": os.path.exists(f"{work}/{sha}")})
                data = base64.b64decode(d["data"])
                if hashlib.sha256(data).hexdigest() != sha:
                    return self.reply(400, {"error": "damaged chunk"})
                with open(f"{work}/{sha}.part", "wb") as f:
                    f.write(data)
                os.replace(f"{work}/{sha}.part", f"{work}/{sha}")
                return self.reply(200, {})
            if self.path == "/apply":
                with open(f"{work}/manifest.json", "w") as f:
                    json.dump(d, f)
                with open(f"{work}/status.json", "w") as f:
                    json.dump({"state": "working"}, f)
                subprocess.run(["systemd-run", "--collect", "--unit", "vix-apply", *tool, "apply"], check=True)
                return self.reply(200, {})
            if self.path == "/abort":
                subprocess.run(["systemctl", "stop", "vix-apply"])
                subprocess.run([sys.executable, "-c", "import migrate; migrate.abort_apply()"], cwd=HERE)
                shutil.rmtree(work, ignore_errors=True)
                return self.reply(200, {})
            if self.path == "/retire":
                shutil.rmtree(work, ignore_errors=True)
                subprocess.run(["systemd-run", "--on-active=5", "systemctl", "disable", "--now", "vix-node", "vix-node-tunnel"])
                return self.reply(200, {})
            jid = secrets.token_hex(8)
            job = jobs[jid] = {"done": threading.Event()}
            args = [str(a) for a in d["args"]]
            data = base64.b64decode(d["data"]) if d.get("data") else b""
            threading.Thread(target=execute, args=(job, args, data, min(int(d.get("timeout", 600)), 900)), daemon=True).start()
            self.wait(jid)
        except (ValueError, KeyError, TypeError):
            self.reply(400, {"error": "bad request"})

def service(name, command, extra=""):
    with open(f"/etc/systemd/system/{name}.service", "w") as f:
        f.write(f"[Unit]\nAfter=network-online.target\nWants=network-online.target\n[Service]\nExecStart={command}\n"
                f"Environment=PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/snap/bin\nRestart=always\n{extra}[Install]\nWantedBy=multi-user.target\n")

def install():
    if os.geteuid() != 0:
        sys.exit("Run as root: sudo python3 link.py")
    if not shutil.which("cloudflared"):
        arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "amd64"
        print("==> Downloading cloudflared")
        urllib.request.urlretrieve(f"https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch}", "/usr/local/bin/cloudflared")
        os.chmod("/usr/local/bin/cloudflared", 0o755)
    c = load()
    c["code"] = secrets.token_urlsafe(12)
    store(c)
    service("vix-node", f'{sys.executable} "{os.path.join(HERE, "link.py")}" agent')
    service("vix-node-tunnel", f"{shutil.which('cloudflared')} tunnel --no-autoupdate --url http://127.0.0.1:5001",
            f"ExecStartPre=/bin/sh -c ': > {LOG}'\nStandardOutput=append:{LOG}\nStandardError=append:{LOG}\n")
    for cmd in (["daemon-reload"], ["enable", "vix-node", "vix-node-tunnel"], ["restart", "vix-node"], ["start", "vix-node-tunnel"]):
        subprocess.run(["systemctl", *cmd], check=True)
    for _ in range(60):
        try:
            with open(LOG) as f:
                url = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", f.read())
        except OSError:
            url = []
        if url:
            return print(f"\nIn the panel: Admin, then Add machine\n  URL:  {url[-1]}\n  Code: {c['code']}\n")
        time.sleep(1)
    sys.exit(f"No tunnel URL yet. Check {LOG}")

if __name__ == "__main__":
    if sys.argv[1:] == ["agent"]:
        ThreadingHTTPServer(("127.0.0.1", 5001), Agent).serve_forever()
    else:
        install()
