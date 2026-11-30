"""
Direct connection to the Last Z game server (SmartFoxServer 2X on port 8505), like Skunk.

Login is done by replaying the game's own handshake + login packets (saved by the capture
service into login.bin whenever the game logs in). After that, lookups are plain requests:
    alliance.rank {serverId}      -> every alliance in a state
    al.rank {allianceId}          -> every member (uid, name, power)
    get.user.info.multi {uids}    -> full card incl. migratePower
"""
import os
import struct
import threading
import time

import db
import sfs

HOST, PORT = "15.197.67.229", 8505
import paths
HERE = os.path.dirname(os.path.abspath(__file__))
LOGIN_FILE = os.path.join(paths.base_dir(), "login.bin")
INDEX_MAX_AGE = 6 * 3600          # re-index a state after this many seconds


class OutOfRange(Exception):
    """The player exists, but in a state the bot isn't set up to handle."""

    def __init__(self, name, server):
        super().__init__(f"{name} is in #{server}")
        self.player_name, self.server = name, server


def _frame_packets(raw):
    """Yields only COMPLETE packets (header + len + full body) from a c2s byte stream."""
    i = 0
    while i + 3 <= len(raw):
        h = raw[i]
        if h & 0x08:
            if i + 5 > len(raw):
                break
            ln, off = struct.unpack(">I", raw[i + 1:i + 5])[0], 5
        else:
            ln, off = struct.unpack(">H", raw[i + 1:i + 3])[0], 3
        if i + off + ln > len(raw):
            break                       # packet not fully received yet
        yield raw[i:i + off + ln]
        i += off + ln


def has_complete_login(raw):
    """True once the stream holds a complete handshake AND a complete login packet."""
    pk = list(_frame_packets(raw))
    return (any(b"\x00\x03api" in p for p in pk) and
            any(b"loginSessionToken" in p for p in pk))


def save_login_from_bytes(raw):
    pk = list(_frame_packets(raw))
    hs = next(p for p in pk if b"\x00\x03api" in p)
    lg = next(p for p in pk if b"loginSessionToken" in p)
    with open(LOGIN_FILE, "wb") as f:
        f.write(struct.pack(">II", len(hs), len(lg)) + hs + lg)


def save_login_from_dump(c2s_path):
    save_login_from_bytes(open(c2s_path, "rb").read())


def _load_login():
    data = open(LOGIN_FILE, "rb").read()
    a, b = struct.unpack(">II", data[:8])
    return data[8:8 + a], data[8 + a:8 + a + b]


class Engine:
    def __init__(self, log=print):
        self.log = log
        self.client = None
        self.lock = threading.Lock()
        self.req_id = 5000
        self.bad_login_mtime = None      # login.bin version the server rejected

    # ---------------- connection ----------------

    def connected(self):
        return self.client is not None and self.client.alive

    def connect(self):
        if self.connected():
            return True
        if not os.path.exists(LOGIN_FILE):
            raise RuntimeError("no saved login yet â€” restart the game once while the bot is running")
        mtime = os.path.getmtime(LOGIN_FILE)
        if mtime == self.bad_login_mtime:
            # don't hammer the server with a login it already refused; wait for the game to log in again
            raise RuntimeError("waiting for a fresh game login (restart the game in BlueStacks)")
        hs, lg = _load_login()
        c = sfs.Client(HOST, PORT)
        c.send_raw(hs)
        if not c.request("sys:0", None, timeout=6) and not any(k == "sys:0" for _, k, _ in c.inbox):
            time.sleep(1)
        c.send_raw(lg)
        end = time.time() + 8
        while time.time() < end and not any(k == "push.init.small" for _, k, _ in c.inbox):
            time.sleep(0.2)
        if not any(k == "push.init.small" for _, k, _ in c.inbox):
            c.close()
            self.bad_login_mtime = mtime
            raise RuntimeError("the server didn't accept the saved login (it may have expired)")
        self.client = c
        self.log("direct: logged in")
        return True

    def req(self, cmd, params, timeout=8):
        with self.lock:
            self.connect()
            self.req_id += 1
            r = self.client.request(cmd, sfs.extension(cmd, dict(params, _id=self.req_id)), timeout=timeout)
        if not r:
            raise RuntimeError(f"no reply to {cmd}")
        p = r.get("p", {}).get("p", {})
        if isinstance(p, dict) and p.get("errorCode"):
            raise RuntimeError(f"{cmd} failed: {p['errorCode']}")
        return p

    # ---------------- data ----------------

    def request_many(self, cmd, param_list, timeout=20):
        """Sends many requests at once and collects the replies by _id (much faster than
        one-at-a-time, which pays the network round trip every time)."""
        with self.lock:
            self.connect()
            wanted = {}
            for prm in param_list:
                self.req_id += 1
                wanted[self.req_id] = prm

            def send():
                for rid, prm in wanted.items():
                    self.client.send(sfs.extension(cmd, dict(prm, _id=rid)))

            got = self.client.collect(cmd, wanted, send, timeout)
            missing = {r: p for r, p in wanted.items() if r not in got}
            if got and missing:
                # a few replies can go missing under load â€” ask for just those again
                retry = {}
                for rid, prm in missing.items():
                    self.req_id += 1
                    retry[self.req_id] = prm
                got.update({r: p for r, p in self.client.collect(
                    cmd, retry, lambda: [self.client.send(sfs.extension(cmd, dict(p, _id=r)))
                                         for r, p in retry.items()], timeout).items()})
                wanted.update(retry)
            if not got:
                # a silently dead connection answers nothing; drop it so the next call reconnects
                try:
                    self.client.close()
                finally:
                    self.client = None
                raise RuntimeError(f"no replies to {cmd} â€” connection dropped")
        return [(wanted[r], p) for r, p in got.items() if isinstance(p, dict)]

    def index_state(self, server):
        """Stores every alliance member of a state in the DB. ~60 requests, ~10-15s."""
        t = time.time()
        p = self.req("alliance.rank", {"serverId": server, "ismerge": 0})
        alliances = p.get("allianceRanking") or []
        total = 0
        for a in alliances:
            try:
                m = self.req("al.rank", {"allianceId": a["uid"]})
            except RuntimeError:
                continue
            members = [x for v in m.values() if isinstance(v, list) for x in v
                       if isinstance(x, dict) and x.get("uid") and x.get("name")]
            for x in members:
                # members of this state's alliances are in this state, whatever state they came from
                db.upsert_player(x["uid"], x["name"], server, a.get("abbr"), a.get("alliancename"), x.get("power"))
            db.upsert_alliance(server, a.get("abbr"), a.get("alliancename"), a["uid"], len(members))
            total += len(members)
            time.sleep(0.1)          # be gentle with the server
        db.set_setting(f"indexed_{server}", time.time())
        self.log(f"direct: state {server} indexed â€” {len(alliances)} alliances, {total} players in {time.time() - t:.0f}s")
        return total

    def card(self, uid):
        """Merges both profile calls: multi has alliance/vip/migration, new.user.info has the power split."""
        p = self.req("get.user.info.multi", {"allservers": "1", "uids": [str(uid)]})
        users = p.get("uids") or []
        card = dict(users[0]) if users else None
        if card is None:
            return None
        try:
            prof = self.req("get.new.user.info", {"uid": str(uid)})
            for k, v in prof.items():
                if k not in ("_id", "_ht", "_time") and v not in (None, ""):
                    card.setdefault(k, v)
            if prof.get("abbr"):
                card["allianceAbbrName"] = prof["abbr"]
        except RuntimeError:
            pass
        return card

    def lookup(self, name, server=None):
        """name (+ state) -> reply dict, or None. Without a state, searches every indexed state."""
        if server is None:
            s = db.get_settings()
            known = db.find_players(name)
            rows = [r for r in known if r["server"] and s["min_server"] <= r["server"] <= s["max_server"]]
            if not rows and known:
                # we know this player, they're just not in the states we handle
                raise OutOfRange(known[0]["name"], known[0]["server"])
            # exact name first, then the strongest
            key = db.name_key(name)
            rows.sort(key=lambda r: (r["name_key"] != key, -(r["power"] or 0)))
            if not rows:
                return None
            server = rows[0]["server"]
        else:
            last = db.get_settings().get(f"indexed_{server}") or 0
            rows = db.find_players(name, server)
            if not rows and time.time() - last > 15 * 60:      # recently indexed: don't redo it
                self.index_state(server)
                rows = db.find_players(name, server)
            if not rows:
                return None
        u = self.card(rows[0]["uid"])
        if not u:
            return None
        db.upsert_player(u["uid"], u["name"], u.get("server") or server,
                         u.get("allianceAbbrName"), u.get("allianceName"), u.get("power"), u.get("migratePower"))
        return {"name": u["name"], "tag": u.get("allianceAbbrName"), "server": u.get("server") or server,
                "power": u.get("power"), "migrate_power": u.get("migratePower"),
                "max_power": u.get("playerMaxPower"), "hq": u.get("mainBuildingLevel"), "vip": u.get("vipLevel"),
                "hero": u.get("heroPower"), "army": u.get("armyPower"), "building": u.get("buildingPower"),
                "tank": u.get("tankPower"), "science": u.get("sciencePower"),
                "kills": u.get("armyKill"), "dead": u.get("armyDead"), "country": u.get("countryflag")}

    def index_range(self, lo, hi, stop=lambda: False):
        for server in range(lo, hi + 1):
            if stop():
                return
            last = db.get_settings().get(f"indexed_{server}") or 0
            if time.time() - last < INDEX_MAX_AGE:
                continue
            try:
                self.index_state(server)
            except Exception as e:
                self.log(f"direct: indexing paused at state {server} ({e})")
                return                      # try again on the next round instead of hammering
