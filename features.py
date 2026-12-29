"""Sign-up, recovery, account, requests, manage page, files, terminal, broadcast, feedback."""
import json, posixpath, secrets, subprocess, threading
from io import BytesIO
from flask import abort, flash, redirect, render_template, request, send_file, session
from werkzeug.security import check_password_hash as matches, generate_password_hash as hashed
import db, lxd

def register(app, need, me, setting, save, build, full):
    db.q("CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, user INT, name TEXT, cpu INT, ram INT, disk INT)")
    db.q("CREATE TABLE IF NOT EXISTS recovery(user INTEGER PRIMARY KEY, code TEXT)")
    db.q("CREATE TABLE IF NOT EXISTS feedback(id INTEGER PRIMARY KEY, user TEXT, body TEXT)")
    form = lambda k: request.form.get(k, "").strip()

    def go(message, to="/"):
        flash(message)
        return redirect(to)

    def suspended(vid):
        return setting(f"susp:{vid}") == "1"

    def new_code(uid):
        code = secrets.token_hex(8)
        db.q("INSERT OR REPLACE INTO recovery VALUES(?,?)", (uid, hashed(code)))
        flash(f"Your recovery code is {code}. Save it now; it is shown only once.")

    def mine(vid):
        u = need()
        v = db.q("SELECT * FROM vps WHERE id=?", (vid,), one=True)
        if not v or (not u["admin"] and (v["owner"] != u["id"] or suspended(vid))):
            abort(404)
        if v["status"] != "ready":
            abort(409)
        return v

    def start_build(name, owner, cpu, ram, disk, kvm=0):
        pw = secrets.token_urlsafe(12)
        db.q("INSERT INTO vps(name,owner,cpu,ram,disk,kvm,password,status) VALUES(?,?,?,?,?,?,?,'creating')",
             (name, owner, cpu, ram, disk, kvm, pw))
        vid = db.q("SELECT id FROM vps WHERE name=?", (name,), one=True)["id"]
        threading.Thread(target=build, args=(vid, (name, cpu, ram, disk, kvm, pw)), daemon=True).start()

    @app.context_processor
    def extras():
        return dict(broadcast=setting("broadcast"), signup=setting("signup") == "1", suspended=suspended)

    @app.before_request
    def block_suspended():
        u = me()
        if request.endpoint == "act" and u and not u["admin"] and suspended(request.view_args["vid"]):
            return go("This server is suspended.")

    @app.route("/register", methods=["GET", "POST"])
    def signup():
        if setting("signup") != "1":
            abort(404)
        if request.method == "POST":
            name, pw = form("name"), request.form.get("password", "")
            if not (3 <= len(name) <= 24 and name.replace("_", "").replace("-", "").isalnum() and len(pw) >= 8):
                return go("Use a 3-24 character name and an 8+ character password.", "/register")
            if db.q("SELECT 1 FROM users WHERE name=?", (name,)):
                return go("That username is taken.", "/register")
            db.q("INSERT INTO users(name,pw,admin) VALUES(?,?,0)", (name, hashed(pw)))
            new_code(db.q("SELECT id FROM users WHERE name=?", (name,), one=True)["id"])
            return redirect("/")
        return render_template("forms.html", kind="register")

    tries = {}
    @app.route("/forgot", methods=["GET", "POST"])
    def forgot():
        if request.method == "POST":
            name, pw = form("name"), request.form.get("password", "")
            tries[name] = tries.get(name, 0) + 1
            row = db.q("SELECT r.* FROM recovery r JOIN users u ON u.id=r.user WHERE u.name=?", (name,), one=True)
            if tries[name] > 5 or not row or len(pw) < 8 or not matches(row["code"], form("code")):
                return go("Reset failed. Check the details or ask an admin.", "/forgot")
            db.q("UPDATE users SET pw=? WHERE id=?", (hashed(pw), row["user"]))
            new_code(row["user"])
            return redirect("/")
        return render_template("forms.html", kind="forgot")

    @app.route("/account", methods=["GET", "POST"])
    def account():
        u = need()
        if request.method == "POST":
            if not matches(u["pw"], request.form.get("password", "")):
                return go("Current password is wrong.", "/account")
            action, new = form("action"), request.form.get("new", "")
            if action == "password" and len(new) >= 8:
                db.q("UPDATE users SET pw=? WHERE id=?", (hashed(new), u["id"]))
                flash("Password changed.")
            elif action == "code":
                new_code(u["id"])
            elif action == "delete" and not u["admin"] and not db.q("SELECT 1 FROM vps WHERE owner=?", (u["id"],)):
                for table, col in (("users", "id"), ("recovery", "user"), ("requests", "user")):
                    db.q(f"DELETE FROM {table} WHERE {col}=?", (u["id"],))
                session.clear()
                return go("Account deleted.")
            else:
                flash("Not done. New passwords need 8 characters; accounts with servers (or admins) cannot be deleted.")
            return redirect("/account")
        return render_template("forms.html", kind="account")

    @app.post("/request")
    def ask():
        u, name = need(), form("name").lower()
        cpu, ram, disk = int(setting("cpu", "2")), int(setting("ram", "2")) * 1024, int(setting("disk", "20"))
        if not (3 <= len(name) <= 32 and name.isascii() and name[0].isalpha() and name[-1] != "-" and name.replace("-", "").isalnum()):
            return go("Use 3-32 letters, digits or hyphens, starting with a letter.")
        if db.q("SELECT 1 FROM requests WHERE user=?", (u["id"],)) or db.q("SELECT 1 FROM vps WHERE owner=?", (u["id"],)):
            return go("You already have a server or a waiting request.")
        if full():
            return go("All server slots are in use.")
        if setting("mode", "1") == "2":
            db.q("INSERT INTO requests(user,name,cpu,ram,disk) VALUES(?,?,?,?,?)", (u["id"], name, cpu, ram, disk))
            return go("Request sent.")
        if db.q("SELECT 1 FROM vps WHERE name=?", (name,)) or lxd.state(name) != "missing":
            return go("That name is in use, or LXD is not responding.")
        start_build(name, u["id"], cpu, ram, disk)
        return go("Creating your server.")

    @app.post("/feedback")
    def feedback():
        u = need()
        if form("body"):
            db.q("INSERT INTO feedback(user,body) VALUES(?,?)", (u["name"], form("body")[:1000]))
        return go("Feedback sent.")

    @app.get("/admin/inbox")
    def inbox():
        need(admin=True)
        return render_template("forms.html", kind="inbox",
            requests=db.q("SELECT r.*, u.name owner FROM requests r JOIN users u ON u.id=r.user"),
            notes=db.q("SELECT * FROM feedback ORDER BY id DESC LIMIT 50"),
            servers=db.q("SELECT * FROM vps ORDER BY name"))

    @app.post("/admin/inbox")
    def inbox_action():
        need(admin=True)
        action = form("action")
        if action == "settings":
            save("broadcast", form("broadcast")[:300])
            save("signup", "1" if "signup" in request.form else "0")
        elif action in ("approve", "deny"):
            r = db.q("SELECT * FROM requests WHERE id=?", (form("id"),), one=True) or abort(404)
            if action == "approve":
                if full():
                    return go("All server slots are in use.", "/admin/inbox")
                if db.q("SELECT 1 FROM vps WHERE name=?", (r["name"],)) or lxd.state(r["name"]) != "missing":
                    return go("Name in use or LXD not responding.", "/admin/inbox")
                start_build(r["name"], r["user"], r["cpu"], r["ram"], r["disk"])
            db.q("DELETE FROM requests WHERE id=?", (r["id"],))
        elif action == "suspend":
            v = db.q("SELECT * FROM vps WHERE id=?", (form("id"),), one=True) or abort(404)
            on = not suspended(v["id"])
            try:
                lxd.lxc("stop" if on else "start", v["name"])
            except RuntimeError as e:
                flash(str(e))
            save(f"susp:{v['id']}", "1" if on else "0")
        return go("Saved.", "/admin/inbox")

    def manage_page(v, output="", path="/root"):
        stats, files = {}, []
        try:
            s = json.loads(lxd.lxc("query", f"/1.0/instances/{v['name']}/state", timeout=20))
            stats = {"Status": s["status"], "Processes": s["processes"],
                     "Memory used": f"{s['memory']['usage'] // 1048576} MB",
                     "CPU time": f"{s['cpu']['usage'] // 10**9} s"}
            files = lxd.lxc("exec", v["name"], "--", "ls", "-1Ap", "--", path, timeout=20).splitlines()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            flash(str(e))
        return render_template("manage.html", v=v, stats=stats, files=files, path=path,
                               output=output, join=posixpath.join, parent=posixpath.dirname(path))

    clean = lambda p: posixpath.normpath("/" + p.lstrip("/"))

    @app.get("/vps/<int:vid>")
    def manage(vid):
        return manage_page(mine(vid), path=clean(request.args.get("path", "/root")))

    @app.get("/vps/<int:vid>/download")
    def download(vid):
        v, path = mine(vid), clean(request.args.get("path", ""))
        r = lxd.run(["file", "pull", v["name"] + path, "-"], timeout=120)
        if r.returncode:
            abort(404)
        return send_file(BytesIO(r.stdout), as_attachment=True, download_name=posixpath.basename(path))

    @app.post("/vps/<int:vid>/do")
    def do(vid):
        v, action, path = mine(vid), form("action"), clean(form("path") or "/root")
        n, output = v["name"], ""
        try:
            if action == "run":
                r = lxd.run(["exec", n, "--", "timeout", "30", "bash", "-lc", form("cmd")], timeout=40)
                output = f"$ {form('cmd')}\n{(r.stdout + r.stderr).decode(errors='replace')[-20000:]}"
            elif action == "upload" and request.files.get("file"):
                f = request.files["file"]
                target = posixpath.join(path, posixpath.basename(f.filename))
                if lxd.run(["file", "push", "-", n + target], f.read(), 120).returncode:
                    flash("Upload failed.")
            elif action == "mkdir" and form("name"):
                lxd.lxc("exec", n, "--", "mkdir", "-p", "--", posixpath.join(path, form("name")))
            elif action == "delete":
                target = clean(form("target"))
                if target != "/":
                    lxd.lxc("exec", n, "--", "rm", "-rf", "--", target)
            elif action == "reinstall":
                lxd.lxc("delete", n, "--force")
                db.q("DELETE FROM vps WHERE id=?", (vid,))
                start_build(n, v["owner"], v["cpu"], v["ram"], v["disk"], v["kvm"])
                return go("Reinstalling.")
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            flash(str(e))
        return manage_page(v, output, path)
