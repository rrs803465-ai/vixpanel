"""REST API (Bearer keys), key management, and the live machine view."""
import hashlib, json, os, platform, re, secrets, shutil, subprocess, threading, time
from flask import abort, flash, jsonify, redirect, render_template, request
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash
import db, lxd, nodes
from link import stats

# method, path, JSON body, description: the docs page is built from this list
DOCS = [
    ("GET", "/api/v1/host", "", "Machine status, CPU, memory and disk"),
    ("GET", "/api/v1/users", "", "List users"),
    ("POST", "/api/v1/users", '{"name":"sam","password":"a-long-password"}', "Create a user"),
    ("GET", "/api/v1/vps", "", "List all servers with their state"),
    ("POST", "/api/v1/vps", '{"name":"web-one","owner":"sam","cpu":2,"ram_mb":2048,"disk_gb":20,"kvm":false,"node":""}', "Give a user a server (node: a machine name; empty for the main one)"),
    ("GET", "/api/v1/vps/web-one", "", "One server, with SSH command and root password"),
    ("POST", "/api/v1/vps/web-one/start", "", "Start"),
    ("POST", "/api/v1/vps/web-one/stop", "", "Stop"),
    ("POST", "/api/v1/vps/web-one/restart", "", "Restart"),
    ("POST", "/api/v1/vps/web-one/ssh", "", "Regenerate the SSH link"),
    ("DELETE", "/api/v1/vps/web-one", "", "Delete the server and its data"),
]

def local_states():
    try:
        return {c["name"]: c["status"].lower() for c in json.loads(lxd.lxc("list", "--format", "json", timeout=30))}
    except (RuntimeError, OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None

def states():
    found = local_states() or {}
    for n in nodes.overview():
        found.update(n["servers"])
    return found

def machine():
    found = local_states()
    return dict(stats(), status="running", lxd="running" if found is not None else "not responding"), found or {}

def register(app, need, setting, build, full):
    db.q("CREATE TABLE IF NOT EXISTS apikeys(id INTEGER PRIMARY KEY, label TEXT, hash TEXT UNIQUE, created TEXT)")
    digest = lambda k: hashlib.sha256(k.encode()).hexdigest()

    @app.before_request
    def check_key():
        if request.path.startswith("/api/"):
            key = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            if not key or not db.q("SELECT 1 FROM apikeys WHERE hash=?", (digest(key),)):
                time.sleep(1)
                return jsonify(error="Missing or invalid API key"), 401

    def fail(message, code=400):
        abort(app.response_class(json.dumps({"error": message}), code, mimetype="application/json"))

    def public(v, found):
        return {"name": v["name"], "owner": v["owner_name"], "cpu": v["cpu"], "ram_mb": v["ram"], "disk_gb": v["disk"],
                "kvm": bool(v["kvm"]), "suspended": setting(f"susp:{v['id']}") == "1", "error": v["error"],
                "state": found.get(v["name"], "unknown") if v["status"] == "ready" else v["status"]}

    SELECT = "SELECT v.*, u.name owner_name FROM vps v LEFT JOIN users u ON u.id=v.owner"

    def one(name):
        return db.q(SELECT + " WHERE v.name=?", (name,), one=True) or fail("No such server", 404)

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else fail("Send a JSON object")

    @app.get("/api/v1/host")
    def api_host():
        return jsonify(machine()[0])

    @app.route("/api/v1/users", methods=["GET", "POST"])
    def api_users():
        if request.method == "GET":
            return jsonify([{"name": u["name"], "admin": bool(u["admin"])} for u in db.q("SELECT * FROM users")])
        d = body()
        name, pw = str(d.get("name", "")), str(d.get("password", ""))
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,24}", name) or len(pw) < 8:
            fail("name: 3-24 characters; password: 8 or more")
        if db.q("SELECT 1 FROM users WHERE name=?", (name,)):
            fail("Username taken", 409)
        db.q("INSERT INTO users(name,pw,admin) VALUES(?,?,0)", (name, generate_password_hash(pw)))
        return jsonify(name=name), 201

    @app.route("/api/v1/vps", methods=["GET", "POST"])
    def api_vps():
        if request.method == "GET":
            found = states() or {}
            return jsonify([public(v, found) for v in db.q(SELECT)])
        d = body()
        name = str(d.get("name", ""))
        owner = db.q("SELECT id FROM users WHERE name=?", (str(d.get("owner", "")),), one=True) or fail("No such owner", 404)
        try:
            cpu, ram, disk = int(d.get("cpu", 1)), int(d.get("ram_mb", 1024)), int(d.get("disk_gb", 10))
        except (TypeError, ValueError):
            fail("cpu, ram_mb and disk_gb must be numbers")
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}[a-z0-9]", name) or not (1 <= cpu <= 64 and 256 <= ram <= 262144 and 4 <= disk <= 2000):
            fail("Invalid name or size")
        if full():
            fail("All server slots are in use", 409)
        if db.q("SELECT 1 FROM vps WHERE name=?", (name,)) or lxd.state(name) != "missing":
            fail("Name in use or LXD not responding", 409)
        node = db.q("SELECT id FROM nodes WHERE name=?", (str(d.get("node", "")),), one=True)
        if d.get("node") and not node:
            fail("No such machine", 404)
        kvm, pw = int(d.get("kvm") is True), secrets.token_urlsafe(12)
        nodes.place(name, str(node["id"]) if node else "")
        db.q("INSERT INTO vps(name,owner,cpu,ram,disk,kvm,password,status) VALUES(?,?,?,?,?,?,?,'creating')",
             (name, owner["id"], cpu, ram, disk, kvm, pw))
        vid = db.q("SELECT id FROM vps WHERE name=?", (name,), one=True)["id"]
        threading.Thread(target=build, args=(vid, (name, cpu, ram, disk, kvm, pw)), daemon=True).start()
        return jsonify(name=name, state="creating"), 202

    @app.route("/api/v1/vps/<name>", methods=["GET", "DELETE"])
    def api_one(name):
        v = one(name)
        if request.method == "GET":
            out = public(v, states() or {})
            out["root_password"] = v["password"]
            out["ssh"] = lxd.ssh_address(name) if out["state"] == "running" else None
            return jsonify(out)
        if v["status"] == "creating":
            fail("Still being created", 409)
        try:
            if lxd.state(name) != "missing":
                lxd.lxc("delete", name, "--force")
        except RuntimeError as e:
            fail(str(e), 502)
        db.q("DELETE FROM vps WHERE id=?", (v["id"],))
        nodes.place(name, "")
        db.q("DELETE FROM settings WHERE k=?", (f"susp:{v['id']}",))
        return jsonify(deleted=name)

    @app.post("/api/v1/vps/<name>/<action>")
    def api_action(name, action):
        v = one(name)
        if action not in ("start", "stop", "restart", "ssh"):
            fail("Unknown action", 404)
        if v["status"] != "ready":
            fail("Server is not ready", 409)
        if action != "stop" and setting(f"susp:{v['id']}") == "1":
            fail("Server is suspended", 409)
        try:
            if action == "ssh":
                return jsonify(name=name, ssh=lxd.regenerate_ssh(name))
            lxd.lxc(action, name)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            fail(str(e), 502)
        return jsonify(name=name, action=action, ok=True)

    @app.route("/admin/api", methods=["GET", "POST"])
    def api_admin():
        need(admin=True)
        new = None
        if request.method == "POST":
            if "revoke" in request.form:
                db.q("DELETE FROM apikeys WHERE id=?", (request.form["revoke"],))
                flash("Key revoked.")
                return redirect("/admin/api")
            new = "vix_" + secrets.token_urlsafe(32)
            db.q("INSERT INTO apikeys(label,hash,created) VALUES(?,?,date('now'))",
                 (request.form.get("label", "").strip()[:40] or "key", digest(new)))
        return render_template("api.html", new=new, docs=DOCS, base=request.host_url.rstrip("/"),
                               keys=db.q("SELECT * FROM apikeys ORDER BY id DESC"))

    @app.context_processor
    def tree():
        if request.path != "/admin":
            return {}
        m, found = machine()
        away = {r["name"] for r in db.q("SELECT name FROM placement")}
        return dict(host=m, nodes=nodes.overview(), tree=[public(v, found) for v in db.q(SELECT + " ORDER BY v.name") if v["name"] not in away])
