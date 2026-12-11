"""SQLite store shared by the capture service, the bot and the dashboard."""
import json
import os
import sqlite3
import threading
import time

import paths
DB_PATH = os.path.join(paths.base_dir(), "gamebot.db")
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    uid TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    server INTEGER,
    tag TEXT,
    alliance TEXT,
    power INTEGER,
    migrate_power INTEGER,
    updated REAL NOT NULL,
    migrate_updated REAL
);
CREATE INDEX IF NOT EXISTS idx_players_name ON players(name_key, server);

CREATE TABLE IF NOT EXISTS alliances (
    server INTEGER NOT NULL,
    tag TEXT NOT NULL,
    name TEXT,
    alliance_id TEXT,
    members INTEGER,
    updated REAL NOT NULL,
    PRIMARY KEY (server, tag)
);

-- a player can hold several map points (city, shelter, outposts), so all of them are kept
CREATE TABLE IF NOT EXISTS positions (
    uid TEXT NOT NULL,
    server INTEGER NOT NULL,
    x INTEGER NOT NULL,
    y INTEGER NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (uid, x, y)
);
CREATE INDEX IF NOT EXISTS idx_pos_server ON positions(server);
CREATE INDEX IF NOT EXISTS idx_pos_uid ON positions(uid);

-- the player's confirmed home castle (the one map point that carries their name).
-- stored once located so !loc is a pure DB read afterwards, no live scan needed.
CREATE TABLE IF NOT EXISTS castles (
    uid TEXT NOT NULL,
    server INTEGER NOT NULL,
    x INTEGER NOT NULL,
    y INTEGER NOT NULL,
    level INTEGER,
    updated REAL NOT NULL,
    PRIMARY KEY (uid, server)
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    channel TEXT,
    sender TEXT,
    command TEXT,
    status TEXT,
    reply TEXT,
    finished REAL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "enabled": False,
    "channels": ["alliance"],          # alliance | world | private
    "max_per_minute": 4,
    "max_alliances": 15,               # how many alliances to open per state before giving up
    "reply_searching": True,
    "home_server": 405,
    "prefix": "!",                                      # what a command starts with
    "info_words": ["migration", "migrate", "mig"],      # !migration Name 404  (also plain !Name 404)
    "where_words": ["where", "loc", "location", "pos"],  # !where Name 404
    "open_to_all": True,               # answer anyone who sends a private message
    "conversation": "MindSet",       # the private chat the bot sits in
    "allowed_senders": ["MindSet"],    # plus this account itself
    "min_server": 385,                # the bot only handles states in this range
    "max_server": 416,
}


def close():
    """Drop this thread's cached connection (e.g. after the db file is replaced on disk)."""
    c = getattr(_local, "conn", None)
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
        _local.conn = None


def conn():
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        _local.conn = c
    return c


_CONFUSABLE = str.maketrans({"0": "o", "1": "l", "5": "s", "8": "b", "2": "z", "6": "g", "9": "g"})


def _confusables(key: str) -> str:
    """Folds characters OCR commonly mixes up, so 's6o' and 's60' compare equal."""
    return key.translate(_CONFUSABLE)


def name_key(name: str) -> str:
    """Case/space/accent-insensitive key used to match names typed in chat (Bannęr69 == banner69)."""
    import unicodedata
    s = unicodedata.normalize("NFKD", (name or "").lower())
    return "".join(ch for ch in s if ch.isalnum() and not unicodedata.combining(ch))


# ---------- settings ----------

def get_settings():
    s = dict(DEFAULT_SETTINGS)
    for row in conn().execute("SELECT key, value FROM settings"):
        s[row["key"]] = json.loads(row["value"])
    return s


def set_setting(key, value):
    conn().execute("INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value)))


# ---------- players ----------

def upsert_player(uid, name, server=None, tag=None, alliance=None, power=None, migrate_power=None):
    if not uid or not name:
        return
    now = time.time()
    conn().execute(
        """INSERT INTO players(uid, name, name_key, server, tag, alliance, power, migrate_power, updated, migrate_updated)
           VALUES(?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(uid) DO UPDATE SET
             name=excluded.name, name_key=excluded.name_key,
             server=COALESCE(excluded.server, players.server),
             tag=COALESCE(excluded.tag, players.tag),
             alliance=COALESCE(excluded.alliance, players.alliance),
             power=COALESCE(excluded.power, players.power),
             migrate_power=COALESCE(excluded.migrate_power, players.migrate_power),
             migrate_updated=CASE WHEN excluded.migrate_power IS NOT NULL THEN excluded.updated ELSE players.migrate_updated END,
             updated=excluded.updated""",
        (str(uid), name, name_key(name), server, tag or None, alliance or None, power, migrate_power, now,
         now if migrate_power is not None else None))


def find_players(name, server=None):
    key = name_key(name)
    if not key:
        return []
    q = "SELECT * FROM players WHERE name_key = ?" + (" AND server = ?" if server else "")
    args = [key] + ([server] if server else [])
    rows = conn().execute(q + " ORDER BY updated DESC", args).fetchall()
    if rows:
        return rows
    # loose match: typed name contained in the real one (e.g. symbols dropped by OCR)
    q = "SELECT * FROM players WHERE name_key LIKE ?" + (" AND server = ?" if server else "")
    rows = conn().execute(q + " ORDER BY updated DESC LIMIT 5", [f"%{key}%"] + ([server] if server else [])).fetchall()
    if rows:
        return rows
    # OCR mixes up look-alike characters (0/o, 1/l, 5/s ...), so compare a folded form
    folded = _confusables(key)
    q = "SELECT * FROM players" + (" WHERE server = ?" if server else "")
    everyone = conn().execute(q, [server] if server else []).fetchall()
    same = [r for r in everyone if _confusables(r["name_key"]) == folded]
    if same:
        return same[:5]
    if len(key) < 4:
        return []
    # typo-tolerant: closest name (one or two letters off) — SIRSTONYSOPRANO -> SirTonySoprano
    import difflib
    by_key = {}
    for r in everyone:
        by_key.setdefault(r["name_key"], r)
    best = difflib.get_close_matches(key, list(by_key), n=3, cutoff=0.85)
    return [by_key[k] for k in best]


def upsert_castle(uid, server, x, y, level=None):
    """Store (or refresh) a player's confirmed home castle for a state."""
    if not uid or server is None:
        return
    conn().execute(
        """INSERT INTO castles(uid, server, x, y, level, updated) VALUES(?,?,?,?,?,?)
           ON CONFLICT(uid, server) DO UPDATE SET
             x=excluded.x, y=excluded.y,
             level=COALESCE(excluded.level, castles.level), updated=excluded.updated""",
        (str(uid), int(server), int(x), int(y), level, time.time()))


def get_castle(uid, server):
    if not uid or server is None:
        return None
    return conn().execute("SELECT * FROM castles WHERE uid=? AND server=?",
                          (str(uid), int(server))).fetchone()


def upsert_alliance(server, tag, name=None, alliance_id=None, members=None):
    if not server or not tag:
        return
    conn().execute(
        """INSERT INTO alliances(server, tag, name, alliance_id, members, updated) VALUES(?,?,?,?,?,?)
           ON CONFLICT(server, tag) DO UPDATE SET name=COALESCE(excluded.name, alliances.name),
             alliance_id=COALESCE(excluded.alliance_id, alliances.alliance_id),
             members=COALESCE(excluded.members, alliances.members), updated=excluded.updated""",
        (server, tag, name, alliance_id, members, time.time()))


def counts():
    c = conn()
    return {
        "players": c.execute("SELECT COUNT(*) FROM players").fetchone()[0],
        "with_migrate": c.execute("SELECT COUNT(*) FROM players WHERE migrate_power IS NOT NULL").fetchone()[0],
        "servers": c.execute("SELECT COUNT(DISTINCT server) FROM players").fetchone()[0],
    }


# ---------- events (capture -> bot) ----------

def add_event(kind, data):
    conn().execute("INSERT INTO events(ts, kind, data) VALUES(?,?,?)", (time.time(), kind, json.dumps(data)))
    conn().execute("DELETE FROM events WHERE ts < ?", (time.time() - 3600,))


def events_since(event_id, kind=None):
    q = "SELECT * FROM events WHERE id > ?" + (" AND kind = ?" if kind else "") + " ORDER BY id"
    return [dict(r) | {"data": json.loads(r["data"])}
            for r in conn().execute(q, [event_id] + ([kind] if kind else []))]


def last_event_id():
    return conn().execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


# ---------- requests log ----------

def log_request(channel, sender, command):
    cur = conn().execute("INSERT INTO requests(ts, channel, sender, command, status) VALUES(?,?,?,?,?)",
                         (time.time(), channel, sender, command, "queued"))
    return cur.lastrowid


def update_request(req_id, status, reply=None):
    conn().execute("UPDATE requests SET status=?, reply=COALESCE(?, reply), finished=? WHERE id=?",
                   (status, reply, time.time() if status in ("done", "failed", "not found") else None, req_id))


def recent_requests(limit=50):
    return [dict(r) for r in conn().execute("SELECT * FROM requests ORDER BY id DESC LIMIT ?", (limit,))]
