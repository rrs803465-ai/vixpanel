import os, sqlite3
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vixpanel.db")

def q(sql, args=(), one=False):
    con = sqlite3.connect(PATH, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        with con:
            cur = con.execute(sql, args)
            rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows
    finally:
        con.close()

def init():
    q("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
    q("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE, pw TEXT, admin INT)")
    q("""CREATE TABLE IF NOT EXISTS vps(id INTEGER PRIMARY KEY, name TEXT UNIQUE, owner INT,
         cpu INT, ram INT, disk INT, kvm INT, password TEXT, status TEXT, error TEXT)""")
