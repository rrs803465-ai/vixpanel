"""Run by run.sh: secret key, database and your admin account."""
import getpass, os, secrets, sys
from werkzeug.security import generate_password_hash
import db

os.umask(0o077)
here = os.path.dirname(os.path.abspath(__file__))
key = os.path.join(here, ".secret")
if not os.path.exists(key):
    with open(key, "w") as f:
        f.write(secrets.token_hex(32))
db.init()

def choose_password():
    while True:
        pw = getpass.getpass("Choose an admin password (8+ characters): ")
        if len(pw) < 8:
            print("Too short.")
        elif pw != getpass.getpass("Type it again: "):
            print("They did not match.")
        else:
            return pw

admin = db.q("SELECT * FROM users WHERE admin=1 ORDER BY id", one=True)
tty, preset = sys.stdin.isatty(), os.getenv("VIX_ADMIN_PASSWORD", "")
if preset and len(preset) < 8:
    sys.exit("VIX_ADMIN_PASSWORD needs 8 or more characters.")
if not admin:
    name = (input("Admin username [admin]: ").strip() if tty and not preset else "") or "admin"
    pw = preset or (choose_password() if tty else secrets.token_urlsafe(12))
    db.q("INSERT INTO users(name,pw,admin) VALUES(?,?,1)", (name, generate_password_hash(pw)))
    if not preset and not tty:
        print(f"Generated password for {name}: {pw}")
elif preset or (tty and input(f"Change the password for {admin['name']}? [y/N]: ").lower() == "y"):
    db.q("UPDATE users SET pw=? WHERE id=?", (generate_password_hash(preset or choose_password()), admin["id"]))
    print("Admin password changed.")

# settings from the original first-run setup, plus the panel name
def current(k, default):
    row = db.q("SELECT v FROM settings WHERE k=?", (k,), one=True)
    return row["v"] if row else default

def save(k, v):
    db.q("INSERT OR REPLACE INTO settings(k,v) VALUES(?,?)", (k, str(v)))

def ask(k, prompt, default):
    old = current(k, default)
    new = input(f"{prompt} [{old}]: ").strip() if tty else ""
    return new or old

def ask_int(k, prompt, default, lo, hi):
    while True:
        raw = str(ask(k, f"{prompt} ({lo}-{hi})", default))
        if raw.isdigit() and lo <= int(raw) <= hi:
            return save(k, int(raw))
        print("Enter a number in that range.")

save("name", ask("name", "Panel name", "VixPanel")[:30])
print("\nResources for each user server")
ask_int("cpu", "CPU cores", 2, 1, 32)
ask_int("ram", "RAM in GB", 2, 1, 256)
ask_int("disk", "Dedicated disk in GB", 20, 5, 2000)
ask_int("slots", "Total servers allowed on this panel", 100, 1, 10000)
print("\n1) Self-service: users create their server instantly\n2) Admin approval: users send a request")
while True:
    choice = ask("mode", "Choose 1 or 2", "1")
    if choice in ("1", "2"):
        save("mode", choice)
        break
print("Setup complete.")
