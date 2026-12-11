"""Last Z loc-bot loop (macOS):
screenshot the game chat -> AI reads new "!" commands -> look the player up on the game
server (direct connection) -> type the castle location back into the chat.

The heavy platform work (find the Last Z window, screenshot it, click, type) is in macos.py.
The lookups reuse the same engine the Windows bot uses (direct.py + locate.py), so they work
on any machine that can reach the game server once login.bin is present.
"""
import json
import os
import threading
import time
import unicodedata
from collections import deque

import osapi as macos
import net

import direct
import locate
import db

CONFIG_DIR = os.environ.get("LASTZ_HOME") or os.path.expanduser("~/Library/Application Support/Saad Last z")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

DEFAULTS = {
    "ai_provider": "claude",        # claude | gemini
    "claude_key": "",
    "claude_model": "claude-haiku-5-5",
    "gemini_key": "",
    "gemini_model": "auto",
    "conversation": "MindSet",      # the private chat the bot sits in (for reference)
    "prefix": "!",
    "server_from": 385,
    "server_to": 416,
    "interval": 3,
    "window_id": 0,
    "input_x": 400,                 # 0-1000 position of the chat input box (tuned from calibration)
    "input_y": 948,                 # the "Tap to enter text" row sits at ~951
    "read_max_y": 912,              # text below this (the input box strip) is ignored while reading
    "answered_count": 0,
    # license / permissions bookkeeping (read by main.py)
    "lic": {},
    "lic_checked": 0,
    "unlock_hash": "",
    "last_version": 0,
    "perm_version": 0,
}

_SEND_LOCK = threading.Lock()

WHERE_WORDS = ("where", "loc", "location", "pos", "where?")
INFO_WORDS = ("info", "power", "migration", "migrate", "mig", "stats")


def ascii_only(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in s if 32 <= ord(ch) < 127).strip()


def parse_command(text, prefix, lo, hi):
    """'!loc Name 390' / '!Name 390' -> {name, server, kind}. Returns None if not a command."""
    t = (text or "").strip()
    if not t.startswith(prefix):
        return None
    parts = t[len(prefix):].strip().split()
    if not parts:
        return None
    kind = "where"                           # castle location is the default answer
    low = parts[0].lower()
    if low in WHERE_WORDS:
        kind, parts = "where", parts[1:]
    elif low in INFO_WORDS:
        kind, parts = "info", parts[1:]
    server, name_parts = None, []
    for tok in parts:
        bare = tok.lstrip("#")                     # chat/OCR often writes the server as "#405"
        digits = "".join(c for c in bare if c.isdigit())
        if digits and digits == bare and lo <= int(digits) <= hi:
            server = int(digits)
            break
        name_parts.append(tok)
    name = " ".join(name_parts).strip()[:24].strip()
    if not name:
        return None
    return {"name": name, "server": server, "kind": kind, "text": t}


class Config(dict):
    def __init__(self):
        super().__init__(DEFAULTS)
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                self.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save(self):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_FILE)


class Engine:
    def __init__(self, on_change):
        self.cfg = Config()
        self.on_change = on_change
        self.running = False
        self.state = "stopped"              # stopped | running | error
        self.status = "واقف"
        self.window = None
        self.window_label = ""
        self._thread = None
        self._seen = deque(maxlen=80)        # name_keys of answered command texts (dedup)
        self._game = None                    # direct.Engine (the game-server connection)
        self.logs = deque(maxlen=120)
        self.scan = {"running": False, "server": 0, "percent": 0, "eta": "", "found": 0, "status": ""}

    # ------------------------------------------------------------ state

    def mode(self):
        return "auto"

    def snapshot(self):
        return {
            "running": self.running,
            "state": self.state,
            "status": self.status,
            "answered": self.cfg["answered_count"],
            "window": self.window_label,
            "screen_ok": macos.has_screen_recording(),
            "ax_ok": macos.has_accessibility(),
            "logs": list(self.logs)[-40:],
            "scan": dict(self.scan),
        }

    def _set(self, state=None, status=None):
        if state:
            self.state = state
        if status is not None:
            self.status = status
        try:
            self.on_change(self.snapshot())
        except Exception:
            pass

    def _logline(self, msg):
        self.logs.append(time.strftime("%H:%M:%S ") + msg)

    def _provider(self):
        return (self.cfg.get("ai_provider") or "claude").lower()

    def _key(self):
        return self.cfg["claude_key"] if self._provider() == "claude" else self.cfg["gemini_key"]

    # ------------------------------------------------------------ window

    def resolve_window(self):
        wid = int(self.cfg.get("window_id") or 0)
        info = macos.window_info(wid) if wid else None
        if info is None:
            g = macos.guess_game_window()
            if g:
                info = macos.window_info(g["id"])
                self.window_label = g["label"]
        else:
            match = [w for w in macos.list_windows() if w["id"] == wid]
            self.window_label = match[0]["label"] if match else self.window_label
        self.window = info
        return info

    # ------------------------------------------------------------ start / stop

    def start(self):
        if self.running:
            return self.snapshot()
        old = self._thread
        if old is not None and old.is_alive():
            old.join(timeout=15)              # never let two loops type into the chat at once
            if old.is_alive():
                return self._set("stopped", "لسه بيخلص الرد اللي فات — دوس START تاني بعد ثواني")
        if not macos.has_screen_recording():
            try:
                macos.ask_screen_recording()
            except Exception:
                pass
        if not self.resolve_window():
            return self._set("error", "مش لاقي نافذة اللعبة. افتح Last Z واختارها من القائمة")
        try:
            self._game = direct.Engine(log=lambda m: None)
        except Exception as e:
            return self._set("error", "مشكلة في الاتصال باللعبة: " + ascii_only(str(e)))
        self.running = True
        # keep _seen across restarts: a command still sitting on screen shouldn't be re-answered
        # just because the user pressed STOP then START.
        self._logline("بدأ المراقبة")
        import threading
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()
        self._set("running", "بيراقب الشات")
        return self.snapshot()

    def stop(self):
        self.running = False
        self._set("stopped", "واقف")
        self._logline("وقف")
        return self.snapshot()

    # ------------------------------------------------------------ loop

    def run(self):
        me = threading.current_thread()
        while self.running and self._thread is me:
            try:
                self.tick()
            except Exception as e:
                self._logline("error: " + ascii_only(str(e)))
                self._set("error", ascii_only(str(e)))
                time.sleep(3)
            time.sleep(max(1, int(self.cfg.get("interval") or 3)))

    def tick(self):
        win = self.resolve_window()
        if not win:
            return self._set("error", "مش لاقي نافذة اللعبة")
        macos.ensure_front(win)
        time.sleep(0.4)
        jpeg = macos.capture_jpeg(win["id"], max_width=1500)   # higher res = cleaner OCR
        if not jpeg:
            return self._set("error", "مش قادر يصوّر الشاشة — راجع إذن تسجيل الشاشة")
        read = self.read_chat(jpeg)
        if read is None:
            return
        box = read.get("input_box") or read.get("send_button")
        cmds = read.get("commands") or []
        # dedup on the PLAYER being asked (name + server), not the raw OCR text — OCR noise makes
        # the same command read slightly differently each frame, which used to trigger re-answers.
        new, keys = [], set()
        for c in cmds:
            key = self._cmd_key(c.get("text"))
            if not key or key in self._seen or key in keys:
                continue
            keys.add(key)
            new.append(c)
        if not new:
            return self._set("running", "بيراقب الشات")
        for c in new:
            if not self.running:
                break
            self.handle(c, win, box)

    def _cmd_key(self, text):
        """Stable dedup key for a command: name + server, independent of OCR noise."""
        lo, hi = int(self.cfg["server_from"]), int(self.cfg["server_to"])
        cmd = parse_command(text, self.cfg.get("prefix") or "!", lo, hi)
        if not cmd:
            return None
        return db.name_key(cmd["name"]) + "#" + str(cmd["server"] or "")

    def read_chat(self, jpeg):
        """Free on-device OCR (macOS Vision) — no API key. Reads the chat lines, pulls out any
        text that contains the command prefix, and works out where the chat input box is."""
        prefix = self.cfg.get("prefix") or "!"
        lines = macos.ocr(jpeg)                 # [(text, cx, cy)]
        cmds, bottom = [], 0.0
        read_max = int(self.cfg.get("read_max_y") or 0) or 910   # ignore the bottom input strip
        for text, cx, cy in lines:
            if cy > bottom:
                bottom = cy
            # the input box at the bottom = where the user is still TYPING; never read a command from there
            if cy > read_max:
                continue
            # skip the bot's OWN location replies (they carry "#:" / "X:" / "Y:"), only read fresh commands
            t = text.strip()
            low = t.lower()
            if any(k in low for k in ("#:", "x:", "y:", "not found", "power", "mig:", "|")):
                continue
            # a real command STARTS with the prefix; text with the prefix in the middle is
            # usually OCR reading a "|" of the bot's own reply as "!"
            if t.startswith(prefix):
                cmd_text = t
                # the name part shouldn't be absurdly long (a clean command is short)
                if len(cmd_text) > len(prefix):
                    cmds.append({"text": cmd_text[:28]})
        ix = int(self.cfg.get("input_x") or 0) or 500
        iy = int(self.cfg.get("input_y") or 0) or int(min(975.0, (bottom + 50.0) if bottom else 950.0))
        return {"commands": cmds, "input_box": [ix, iy]}

    def handle(self, c, win, box):
        lo, hi = int(self.cfg["server_from"]), int(self.cfg["server_to"])
        cmd = parse_command(c["text"], self.cfg.get("prefix") or "!", lo, hi)
        if not cmd:
            return
        self._seen.append(db.name_key(cmd["name"]) + "#" + str(cmd["server"] or ""))
        self._set("running", "بيدور على " + ascii_only(cmd["name"]))
        replies = self.lookup_reply(cmd)
        if not replies:
            where = (" #%d" % cmd["server"]) if cmd["server"] else ""
            replies = ["%s%s: not found" % (ascii_only(cmd["name"]), where)]
        for r in replies:
            if not self.running or self._thread is not threading.current_thread():
                break
            self.send_reply(r, win, box)
            time.sleep(0.5)
        self.cfg["answered_count"] = int(self.cfg.get("answered_count") or 0) + 1
        self.cfg.save()
        self._logline(ascii_only(cmd["text"]) + " -> " + " || ".join(replies))
        self._set("running", "بيراقب الشات")

    def lookup_reply(self, cmd):
        """Builds the reply straight from the stored data (power/alliance + castle) — no live
        connection needed for players already in the database. Returns a list of chat lines."""
        players = db.find_players(cmd["name"], cmd["server"])
        if not players:
            return None
        p = players[0]
        srv = cmd["server"] or p["server"]
        name = ascii_only(p["name"]) or "player"
        tag = "[%s]" % ascii_only(p["tag"]) if p["tag"] else ""
        # TWO messages, both only after the search is done:
        #  1) the info line (power / migration)
        #  2) the location ON ITS OWN, in the game's share format so it shows as a clickable spot
        power = p["power"] if p["power"] is not None else p["migrate_power"]
        ally = ascii_only(p["alliance"]) if p["alliance"] else ""
        ally_txt = ("%s (%s)" % (ally, ascii_only(p["tag"]))) if (ally and p["tag"]) else (ally or tag or "-")
        parts = ["Player: %s" % name,
                 "Alliance: %s" % ally_txt,
                 "Server: #%s" % srv,
                 "Power: %s" % self._fmt(power),
                 "Mig: %s" % self._fmt(p["migrate_power"])]
        info = " | ".join(parts)
        xy = None
        cas = db.get_castle(p["uid"], srv) if srv else None
        if cas:
            xy = (cas["x"] - 1, cas["y"])
        else:
            try:
                hits = locate.find(cmd["name"], srv, engine=self._game)
                if hits:
                    xy = (hits[0]["x"], hits[0]["y"])          # find() already returns display x
            except Exception as e:
                self._logline("scan: " + ascii_only(str(e)))
        if not xy and srv:
            xy = self._full_scan(p, srv, name)
        replies = [info]
        if xy:
            # same shape the game uses when a player shares a spot -> renders as a location link
            replies.append("%s%s [#:%s X:%s Y:%s]" % (tag, name, srv, xy[0], xy[1]))
        return replies

    def _full_scan(self, p, srv, name):
        """Castle not stored: sweep the whole state silently (nothing written in the game chat),
        showing progress in the app log every ~15s. Returns display (x, y) or None."""
        if self._game is None:
            try:
                self._game = direct.Engine(log=lambda m: None)
            except Exception as e:
                self._logline("scan: no connection " + ascii_only(str(e)))
                return None
        self._logline("بيعمل سكان لسيرفر %s يدوّر على %s ..." % (srv, name))
        self._set("running", "سكان #%s: %s" % (srv, name))
        hint = db.conn().execute("SELECT * FROM positions WHERE uid=?", (p["uid"],)).fetchall()

        def step(i, total, sec):
            pct = int(i * 100 / max(1, total))
            left = int(sec * (total - i) / max(1, i))
            msg = "سكان #%s: %s — %d%% (فاضل %s)" % (srv, name, pct, self._fmt_time(left))
            self._logline(msg)
            self._set("running", msg)

        try:
            r = locate.scan_for(self._game, srv, p["uid"], hint_rows=hint, step=step,
                                stop=lambda: not self.running)
        except Exception as e:
            self._logline("scan: " + ascii_only(str(e)))
            r = None
        if r:
            self._logline("لقاه: %s X:%s Y:%s" % (name, r[0] - 1, r[1]))
            return (r[0] - 1, r[1])
        self._logline("السكان خلص ومش لاقي قلعة %s" % name)
        return None

    @staticmethod
    def _fmt(n):
        if n is None:
            return "?"
        for d, s in ((1e9, "b"), (1e6, "m"), (1e3, "k")):
            if abs(n) >= d:
                return ("%.2f" % (n / d)).rstrip("0").rstrip(".") + s
        return str(n)

    def _info_reply(self, p):
        g = p.get if hasattr(p, "get") else (lambda k, d=None: p[k] if k in p.keys() else d)
        tag = "[%s]" % ascii_only(g("tag")) if g("tag") else ""
        parts = ["%s%s" % (tag, ascii_only(g("name")) or "player"),
                 "#%s" % (g("server")),
                 "Power: %s" % self._fmt(g("max_power") or g("power")),
                 "VIP: %s" % (g("vip") if g("vip") is not None else "-")]
        return " | ".join(parts)

    def send_reply(self, text, win, box):
        if not box:
            self._logline("مش لاقي خانة الكتابة في الشات")
            return
        with _SEND_LOCK:                      # one message typed at a time, never interleaved
            x, y = macos.to_screen(win, box[0], box[1])
            macos.click(x, y)
            time.sleep(0.35)
            macos.type_text(text)
            time.sleep(0.3)
            macos.press_return()
            time.sleep(0.4)

    # ------------------------------------------------------------ map scan (fill the database)

    @staticmethod
    def _fmt_time(sec):
        sec = int(max(0, sec))
        if sec >= 60:
            return "~%dد %02dث" % (sec // 60, sec % 60)
        return "~%dث" % sec

    def scan_server(self, server):
        """Starts a full map scan of a state in the background, reporting % and ETA."""
        if self.scan["running"]:
            return self.scan
        try:
            server = int(server)
        except (TypeError, ValueError):
            self.scan.update(status="رقم سيرفر غلط")
            return self.scan
        import threading
        threading.Thread(target=self._scan_run, args=(server,), daemon=True).start()
        return self.scan

    def scan_stop(self):
        self.scan["running"] = False
        return self.scan

    def _push_scan(self):
        try:
            self.on_change(self.snapshot())
        except Exception:
            pass

    def _scan_run(self, server):
        SX, SY = 16, 28
        views = [(x, y) for x in range(8, 1000, SX) for y in range(14, 1000, SY)]
        total = len(views)
        if self._game is None:
            try:
                self._game = direct.Engine(log=lambda m: None)
            except Exception as ex:
                self.scan.update(running=False, status="مشكلة اتصال: " + ascii_only(str(ex)))
                self._push_scan()
                return
        e = self._game
        import time as _t
        seen, found = set(), 0
        t0 = _t.time()
        self.scan.update(running=True, server=server, percent=0, eta="", found=0, status="بيبدأ المسح")
        self._push_scan()
        self._logline("بدأ سكان سيرفر %d" % server)
        for i, (cx, cy) in enumerate(views):
            if not self.scan["running"]:
                self.scan["status"] = "اتوقف"
                break
            r = None
            for _ in range(2):                       # one gentle retry for a throttled view
                try:
                    r = e.req("world.get.new", {"type": 0, "x": cx, "y": cy, "is_portrait": 1, "timeStamp": 0,
                              "serverId": server, "marchLimit": 300, "viewLvl": 0, "worldId": 0}, timeout=12)
                except Exception:
                    r = None
                if r and r.get("pointsIds"):
                    break
                _t.sleep(0.8)
            if r:
                for blob, pid in zip(r.get("points") or [], r.get("pointsIds") or []):
                    owner, lvl, name = locate._blob_castle(blob)
                    if not owner or not owner.isdigit() or len(owner) < 14:
                        continue
                    x, y = pid % 1000, pid // 1000
                    if (owner, x, y) not in seen:
                        seen.add((owner, x, y))
                        found += 1
                        try:
                            db.conn().execute(
                                "INSERT INTO positions(uid,server,x,y,updated) VALUES(?,?,?,?,?) "
                                "ON CONFLICT(uid,x,y) DO UPDATE SET updated=excluded.updated",
                                (owner, server, x, y, _t.time()))
                        except Exception:
                            pass
                    if name:                          # home castle: store the player + its castle
                        try:
                            db.upsert_player(owner, name, server)
                            db.upsert_castle(owner, server, x, y, lvl)
                        except Exception:
                            pass
            _t.sleep(0.2)
            if i % 15 == 0 or i == total - 1:
                done = i + 1
                el = _t.time() - t0
                pct = int(done * 100 / total)
                rem = (el / done) * (total - done) if done else 0
                self.scan.update(percent=pct, eta=self._fmt_time(rem), found=found, status="بيمسح")
                self._push_scan()
        if self.scan["running"]:
            self.scan.update(percent=100, status="خلص المسح ✓")
            try:
                db.set_setting("scanned_%d" % server, _t.time())
            except Exception:
                pass
        self.scan.update(running=False, found=found)
        self._logline("خلص سكان سيرفر %d — %d موقع" % (server, found))
        self._push_scan()
