import os, re, secrets, threading, time
from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
import db, lxd, nodes

ROOT = os.path.dirname(os.path.abspath(__file__))
db.init()
# a build cannot survive a panel restart
db.q("UPDATE vps SET status='failed', error='Panel restarted during build. Delete and create again.' WHERE status='creating'")
app = Flask(__name__)
with open(os.path.join(ROOT, ".secret")) as f:
    app.secret_key = f.read()
THEMES = ["parchment", "midnight", "forest", "royal"]
BACKGROUNDS = ["none", "aurora", "snow", "stars", "image", "video"]
UPLOADS = os.path.join(ROOT, "static", "uploads")
app.config.update(MAX_CONTENT_LENGTH=8 * 1024 * 1024, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_HTTPONLY=True)
fails = []

def me():
    return db.q("SELECT * FROM users WHERE id=?", (session.get("uid"),), one=True)

def need(admin=False):
    u = me()
    if not u or (admin and not u["admin"]):
        abort(403)
    return u

@app.before_request
def csrf():
    if request.path.startswith("/api/"):
        return  # the API uses keys, not cookies
    session.permanent = True
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and not secrets.compare_digest(request.form.get("csrf", "").encode(), session["csrf"].encode()):
        flash("That page had expired. Please try again.")
        return redirect("/login" if not me() else "/")

@app.after_request
def no_cache(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response

def setting(k, default=""):
    row = db.q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    return row["v"] if row else default

def save(k, v):
    db.q("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, v))

@app.context_processor
def look():
    return dict(me=me(), theme=setting("theme", "parchment"), bg=setting("bg", "aurora"),
                image=setting("image"), video=setting("video"), themes=THEMES, panel=setting("name", "VixPanel"),
                mode=setting("mode", "1"), spec={k: int(setting(k, d)) for k, d in (("cpu", "2"), ("ram", "2"), ("disk", "20"))},
                backgrounds=BACKGROUNDS)

@app.errorhandler(413)
def too_big(e):
    flash("Image is too large. Uploads are limited to 8 MB (MP4: 6 MB).")
    return redirect("/admin")

@app.get("/admin")
def admin():
    need(admin=True)
    return render_template("admin.html", users=db.q("SELECT * FROM users ORDER BY name"),
                           kvm=os.path.exists("/dev/kvm"))

@app.post("/admin/look")
def set_look():
    need(admin=True)
    theme, bg = request.form.get("theme"), request.form.get("bg")
    if theme not in THEMES or bg not in BACKGROUNDS:
        abort(400)
    file = request.files.get("media")
    if file and file.filename:
        data = file.read()
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            kind, ext = "image", "png"
        elif data.startswith(b"\xff\xd8\xff"):
            kind, ext = "image", "jpg"
        elif data[4:8] == b"ftyp" and len(data) <= 6 * 1024 * 1024:
            kind, ext = "video", "mp4"
        else:
            flash("Upload a PNG, a JPG, or an MP4 of up to 6 MB.")
            return redirect("/admin")
        os.makedirs(UPLOADS, exist_ok=True)
        new = f"bg-{secrets.token_hex(6)}.{ext}"
        with open(os.path.join(UPLOADS, new), "wb") as out:
            out.write(data)
        old = setting(kind)
        if old and os.path.exists(os.path.join(UPLOADS, old)):
            os.remove(os.path.join(UPLOADS, old))
        save(kind, new)
        bg = kind
    if bg in ("image", "video") and not setting(bg):
        flash("Upload a file for that background first.")
        return redirect("/admin")
    save("theme", theme)
    save("bg", bg)
    flash("Appearance saved.")
    return redirect("/admin")

@app.get("/")
def home():
    u, rows = me(), []
    if u:
        where, args = ("", ()) if u["admin"] else ("WHERE v.owner=?", (u["id"],))
        found = db.q(f"SELECT v.*, u.name owner_name FROM vps v LEFT JOIN users u ON u.id=v.owner {where} ORDER BY v.id DESC", args)
        for r in found:
            v = dict(r)
            if v["status"] == "ready":
                v["state"] = lxd.state(v["name"])
                v["usage"] = lxd.disk_usage(v["name"]) if v["state"] == "running" else None
                v["ssh"] = lxd.ssh_address(v["name"]) if v["state"] == "running" else None
            else:
                v["state"] = v["status"]
            rows.append(v)
    if not u:
        return render_template("home.html")
    return render_template("servers.html", vps=rows, busy=any(v["state"] == "creating" for v in rows))

@app.get("/home")
def landing():
    return render_template("home.html")

@app.get("/login")
def login_page():
    return redirect("/") if me() else render_template("login.html")

@app.post("/login")
def login():
    now = time.time()
    fails[:] = [t for t in fails if now - t < 300]
    if len(fails) >= 10:
        flash("Too many attempts. Wait five minutes.")
        return redirect("/login")
    u = db.q("SELECT * FROM users WHERE name=?", (request.form.get("name", ""),), one=True)
    if u and check_password_hash(u["pw"], request.form.get("password", "")):
        session.clear()
        session["uid"] = u["id"]
    else:
        fails.append(now)
        flash("Wrong username or password.")
        return redirect("/login")
    return redirect("/")

@app.post("/logout")
def logout():
    session.clear()
    return redirect("/")

@app.post("/users")
def add_user():
    need(admin=True)
    name, pw = request.form.get("name", "").strip(), request.form.get("password", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,24}", name) or len(pw) < 8:
        flash("Use a 3-24 character name and a password of 8 or more characters.")
    elif db.q("SELECT 1 FROM users WHERE name=?", (name,)):
        flash("That username is taken.")
    else:
        db.q("INSERT INTO users(name,pw,admin) VALUES(?,?,0)", (name, generate_password_hash(pw)))
        flash("User created.")
    return redirect("/admin")

def full():
    return db.q("SELECT COUNT(*) n FROM vps", one=True)["n"] >= int(setting("slots", "100"))

def build(vid, args):
    try:
        lxd.create(*args)
        db.q("UPDATE vps SET status='ready' WHERE id=?", (vid,))
    except Exception as e:
        db.q("UPDATE vps SET status='failed', error=? WHERE id=?", (str(e), vid))

@app.post("/vps")
def create():
    need(admin=True)
    f = request.form
    name = f.get("name", "").strip().lower()
    if full():
        flash("All server slots are in use.")
        return redirect("/admin")
    try:
        cpu, ram, disk, owner = (int(f[k]) for k in ("cpu", "ram", "disk", "owner"))
    except (KeyError, ValueError):
        abort(400)
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}[a-z0-9]", name) or not (1 <= cpu <= 64 and 256 <= ram <= 262144 and 4 <= disk <= 2000):
        flash("Check the name (letters, digits, hyphens) and the sizes.")
        return redirect("/admin")
    elif db.q("SELECT 1 FROM vps WHERE name=?", (name,)) or lxd.state(name) != "missing":
        flash("That name is in use, or LXD is not responding.")
        return redirect("/admin")
    else:
        pw, kvm = secrets.token_urlsafe(12), int("kvm" in f)
        nodes.place(name, f.get("node", ""))
        db.q("INSERT INTO vps(name,owner,cpu,ram,disk,kvm,password,status) VALUES(?,?,?,?,?,?,?,'creating')",
             (name, owner, cpu, ram, disk, kvm, pw))
        vid = db.q("SELECT id FROM vps WHERE name=?", (name,), one=True)["id"]
        threading.Thread(target=build, args=(vid, (name, cpu, ram, disk, kvm, pw)), daemon=True).start()
    return redirect("/")

@app.post("/vps/<int:vid>/<action>")
def act(vid, action):
    u = need()
    v = db.q("SELECT * FROM vps WHERE id=?", (vid,), one=True)
    if not v or (not u["admin"] and v["owner"] != u["id"]):
        abort(404)
    if v["status"] == "creating":
        flash("Still being created.")
        return redirect("/")
    n = v["name"]
    try:
        if action in ("start", "stop", "restart"):
            lxd.lxc(action, n)
        elif action == "tunnel":
            address = lxd.regenerate_ssh(n)
            flash(f"New SSH link: {address}" if address else "Tunnel restarted. Refresh in a moment to see the link.")
        elif action == "password":
            pw = secrets.token_urlsafe(12)
            lxd.sh(n, "chpasswd", f"root:{pw}\n")
            db.q("UPDATE vps SET password=? WHERE id=?", (pw, vid))
        elif action == "delete" and u["admin"]:
            if lxd.state(n) != "missing":
                lxd.lxc("delete", n, "--force")
            db.q("DELETE FROM vps WHERE id=?", (vid,))
            nodes.place(n, "")
        else:
            abort(404)
    except (RuntimeError, OSError) as e:
        flash(str(e))
    return redirect("/")

import api, features
api.register(app, need, setting, build, full)
nodes.register(app, need)
import migrate
migrate.register(app, need)
features.register(app, need, me, setting, save, build, full)

if __name__ == "__main__":
    from waitress import serve
    serve(app, host=os.getenv("VIX_HOST", "127.0.0.1"), port=int(os.getenv("VIX_PORT", "5000")))
