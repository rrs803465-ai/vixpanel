"""Panel side of linked machines."""
import base64, json, re, subprocess, urllib.error, urllib.request
from flask import abort, flash, redirect, request
import db

db.init()
db.q("CREATE TABLE IF NOT EXISTS nodes(id INTEGER PRIMARY KEY, name TEXT UNIQUE, url TEXT, token TEXT)")
db.q("CREATE TABLE IF NOT EXISTS placement(name TEXT PRIMARY KEY, node INT)")

def call(url, path, token="", body=None, timeout=40):
    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}", "User-Agent": "VixPanel"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Machine unreachable or refused: {e}")

def of(name):
    return db.q("SELECT n.* FROM placement p JOIN nodes n ON n.id=p.node WHERE p.name=?", (name,), one=True)

def place(name, node):
    """node: id as text; empty means the main machine."""
    db.q("DELETE FROM placement WHERE name=?", (name,))
    if node:
        row = db.q("SELECT id FROM nodes WHERE id=?", (node,), one=True) or abort(404)
        db.q("INSERT INTO placement VALUES(?,?)", (name, row["id"]))

def run(node, args, data, timeout):
    body = {"args": args, "data": base64.b64encode(data).decode() if data else "", "timeout": timeout}
    r = call(node["url"], "/job", node["token"], body)
    while "job" in r:
        r = call(node["url"], "/job/" + r["job"], node["token"])
    return subprocess.CompletedProcess(args, r["code"], base64.b64decode(r["out"]), r["err"].encode())

def overview():
    out = []
    for n in db.q("SELECT * FROM nodes ORDER BY name"):
        try:
            info = call(n["url"], "/status", n["token"], timeout=8)
        except RuntimeError:
            info = {"setup": "offline", "stats": {}, "servers": {}}
        out.append(dict(info, id=n["id"], name=n["name"]))
    return out

def register(app, need):
    @app.context_processor
    def listing():
        return dict(node_list=db.q("SELECT id, name FROM nodes ORDER BY name"))

    @app.post("/admin/machines")
    def machines():
        need(admin=True)
        f = request.form
        if "remove" in f:
            if db.q("SELECT 1 FROM placement WHERE node=?", (f["remove"],)):
                flash("Delete that machine's servers first.")
            else:
                db.q("DELETE FROM nodes WHERE id=?", (f["remove"],))
            return redirect("/admin")
        name, url = f.get("name", "").strip()[:30], f.get("url", "").strip().rstrip("/")
        if not name or not re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", url):
            flash("Enter a name and the https://....trycloudflare.com URL from link.py.")
            return redirect("/admin")
        try:
            token = call(url, "/link", body={"code": f.get("code", "").strip()})["token"]
        except (RuntimeError, KeyError) as e:
            flash(f"Could not link. Check the URL and code. {e}")
            return redirect("/admin")
        # same name again = update its URL after the tunnel changed
        if db.q("SELECT 1 FROM nodes WHERE name=?", (name,)):
            db.q("UPDATE nodes SET url=?, token=? WHERE name=?", (url, token, name))
        else:
            db.q("INSERT INTO nodes(name,url,token) VALUES(?,?,?)", (name, url, token))
        flash("Machine linked. It is setting itself up; watch its status below.")
        return redirect("/admin")
