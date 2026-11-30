"""
The bot loop.

It sits in ONE private conversation (default: MindSet) and only reads the screen — no taps —
until a message starting with "!" arrives from an allowed sender (MindSet or this account).
Only then does it move: look the player up, come back to the conversation, reply.
"""
import collections
import threading
import time
import traceback

import brain
import chat
import db
import device
import direct
import locate
import screens

ENGINE = direct.Engine(log=lambda m: log(m))

STATUS = {"state": "stopped", "detail": "", "since": time.time(), "log": collections.deque(maxlen=200)}


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    print(line)
    STATUS["log"].appendleft(line)


def set_state(state, detail=""):
    STATUS.update(state=state, detail=detail, since=time.time())


def allowed(sender, mine, s):
    if mine:
        return True                                   # this account (ROORYF) typing a command itself
    sk = db.name_key(sender)
    return any(db.name_key(a) and db.name_key(a) in sk for a in s["allowed_senders"])


class Bot(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.watcher = chat.Watcher()
        self.watchers = {}
        self.seen_rows = set()
        self.primed = False
        self.in_conversation = False
        self.recent = collections.deque()
        self.loc_cache = {}                 # (name_key, server) -> (ts, hit) so repeats don't re-scan

    def run(self):
        device.ensure_connected()
        while True:
            s = db.get_settings()
            if not s["enabled"]:
                if STATUS["state"] != "stopped":
                    set_state("stopped")
                    log("stopped")
                self.primed = False
                self.in_conversation = False
                time.sleep(1.5)
                continue
            try:
                self.tick(s)
                time.sleep(2.5)
            except screens.AccountInUse:
                set_state("error", "حساب البوت اتفتح على جهاز تاني — اقفله من هناك ودوس Confirm في BlueStacks")
                log("account opened on another device — bot paused")
                db.set_setting("enabled", False)
            except Exception as e:
                set_state("error", str(e))
                log(f"error: {e}")
                traceback.print_exc()
                self.in_conversation = False
                time.sleep(8)

    def tick(self, s):
        if s.get("open_to_all"):
            return self.tick_list(s)
        who = s["conversation"]
        if not self.in_conversation:
            set_state("opening", who)
            if not chat.open_conversation(who, log=lambda m: None):
                raise RuntimeError(f"couldn't open the private chat with {who}")
            self.in_conversation = True
            log(f"watching private chat with {who}")

        # read-only: one screenshot, no taps
        img = device.screenshot()
        title = chat.conversation_title(img) or ""
        if not chat.in_conversation_with(who, img):
            # one bad read of the title is common; only reopen after three in a row
            self.misses = getattr(self, "misses", 0) + 1
            if self.misses >= 3:
                self.misses = 0
                self.in_conversation = False
            return
        self.misses = 0
        set_state("watching", who)
        cmds = self.watcher.new_commands("private", s["home_server"], prime=not self.primed,
                                         include_mine=True, img=img, opts=s)
        if not self.primed:
            self.primed = True
            log("ready — old messages ignored")
            return
        for cmd in cmds:                           # it's MindSet's private chat: both people are allowed
            self.answer(cmd, s)

    def tick_list(self, s):
        """Sits on the private-chat list and answers whoever writes a command."""
        chat.open_chat("private", log=lambda m: None)
        img = device.screenshot()
        if chat.conversation_title(img):          # we're inside a chat: step back to the list
            chat.back_to_list()
            img = device.screenshot()
        prefix = s.get("prefix") or "!"
        rows = chat.private_list(img, prefix)
        key_of = lambda a, b, t: (db.name_key(a), "".join(b.lower().split()), t)
        if not self.primed:
            self.seen_rows = {key_of(a, b, t) for a, b, _, t in rows}
            self.primed = True
            log("ready — answering private messages from anyone")
            return
        set_state("watching", f"{len(rows)} private chats")
        for sender, preview, y, when in rows:
            if not preview.startswith(prefix) or key_of(sender, preview, when) in self.seen_rows:
                continue
            self.seen_rows.add(key_of(sender, preview, when))
            if len(self.seen_rows) > 300:
                self.seen_rows = set(list(self.seen_rows)[-150:])
            self.open_and_answer(y, s)
            return                                 # one per tick; the rest come next time

    def open_and_answer(self, row_y, s):
        device.tap(450, row_y + 20, wait=1.5)
        title = chat.conversation_title()
        if not title:
            return
        log(f"opened private chat with {title}")
        w = self.watchers.setdefault(db.name_key(title), chat.Watcher())
        img = device.screenshot()
        # own messages are safe to read: replies never start with the command prefix
        cmds = w.new_commands("private", s["home_server"], prime=False,
                              include_mine=True, img=img, opts=s)
        for cmd in cmds[-1:]:                      # just the newest request
            cmd["sender"] = title                  # credit the person whose chat this is
            self.answer(cmd, s, target=title)
        w.new_commands("private", s["home_server"], prime=True, include_mine=True, opts=s)
        chat.back_to_list()

    def answer(self, cmd, s, target=None):
        now = time.time()
        while self.recent and now - self.recent[0] > 60:
            self.recent.popleft()
        req = db.log_request("private", cmd["sender"], cmd["text"])
        if len(self.recent) >= s["max_per_minute"]:
            db.update_request(req, "skipped", "rate limit")
            log(f"skipped (rate limit): {cmd['text']}")
            return
        log(f"{cmd['sender'] or 'me'}: {cmd['text']}")

        if cmd["server"] is not None and not (s["min_server"] <= cmd["server"] <= s["max_server"]):
            text = f"#{cmd['server']} not supported ({s['min_server']}-{s['max_server']})"
            self.reply(text, s, target)
            db.update_request(req, "skipped", text)
            return
        self.recent.append(now)

        self.reply("search...", s, target)               # instant ack so MindSet sees it's working
        set_state("searching", f"{cmd['name']} #{cmd['server'] or 'any'}")
        db.update_request(req, "searching")
        t = time.time()
        error = False
        try:
            if cmd.get("kind") == "where":
                p = self._locate(cmd, s, target)
            else:
                p = ENGINE.lookup(cmd["name"], cmd["server"])  # straight from the server, no taps
        except direct.OutOfRange as oor:
            text = f"{brain.ascii_only(oor.player_name)} is in #{oor.server} (outside {s['min_server']}-{s['max_server']})"
            self.reply(text, s, target)
            db.update_request(req, "skipped", text)
            log("out of range: " + text)
            return
        except Exception as e:
            p, error = None, True
            log(f"lookup error: {e}")
        log(f"lookup took {time.time() - t:.1f}s")
        if p and cmd.get("kind") == "where":
            text, status = locate.reply_for(p), "done"
            if p.get("sheltered"):        # castle not located: this is their biggest building
                text += " | biggest building - castle not located"
        elif p:
            text, status = brain.reply_for(p), "done"
        elif error:
            text, status = "err", "failed"
        else:
            where = f" #{cmd['server']}" if cmd["server"] else ""
            text, status = f"{brain.ascii_only(cmd['name'])}{where}: not found", "not found"
        ok = self.reply(text, s, target)
        db.update_request(req, status if ok else "failed", text)
        log(("sent: " if ok else "couldn't send: ") + text)

        # an info lookup is followed by the player's castle location, sent as a second message
        if cmd.get("kind") != "where" and p and not error:
            loc_cmd = dict(cmd, server=cmd["server"] or (p.get("server") if hasattr(p, "get") else None))
            if loc_cmd["server"]:
                loc = self._locate(loc_cmd, s, target)
                if loc:
                    ltext = locate.reply_for(loc)
                    if loc.get("sheltered"):
                        ltext += " | biggest building - castle not located"
                    self.reply(ltext, s, target)
                    log("sent location: " + ltext)

    def _locate(self, cmd, s, target):
        """Finds the player's castle: stored first, then a live scan, then the biggest building.
        Caches real hits so repeats don't re-scan; failures are never cached."""
        ckey = (db.name_key(cmd["name"]), cmd["server"])
        cached = self.loc_cache.get(ckey)
        if cached and time.time() - cached[0] < 480:
            return cached[1]                      # answered this one lately: don't re-scan
        hits = locate.find(cmd["name"], cmd["server"], engine=ENGINE)
        p = hits[0] if hits else None
        if p is None and cmd["server"]:           # no stored castle: scan live for it
            p = self._live_locate(cmd, s, target)
        if p is None and cmd["server"]:           # still nothing: give the biggest building
            p = self._fallback_structure(cmd)
        if p is not None and not p.get("sheltered"):
            self.loc_cache[ckey] = (time.time(), p)   # cache real hits only, never failures
        return p

    def _live_locate(self, cmd, s, target):
        """Scans the state live for the player's castle, telling the asker the seconds elapsed."""
        players = db.find_players(cmd["name"], cmd["server"])
        if not players:
            return None
        pl = players[0]
        hint = db.conn().execute("SELECT * FROM positions WHERE uid=?", (pl["uid"],)).fetchall()
        set_state("scanning", f"{pl['name']} #{cmd['server']}")
        self.reply("scanning 0s", s, target)          # shows next to the earlier "search..."
        xy = locate.scan_for(ENGINE, cmd["server"], pl["uid"], hint,
                             progress=lambda sec: self.reply(f"scanning {sec}s", s, target))
        if not xy:
            return None
        return {"name": pl["name"], "tag": pl["tag"], "server": cmd["server"],
                "x": xy[0] - 1, "y": xy[1], "age_hours": 0.0}

    def _fallback_structure(self, cmd):
        """When the castle can't be found at all, return the player's biggest known building."""
        players = db.find_players(cmd["name"], cmd["server"])
        if not players:
            return None
        pl = players[0]
        rows = db.conn().execute("SELECT * FROM positions WHERE uid=?", (pl["uid"],)).fetchall()
        row = locate.best_structure(rows, ENGINE, pl["uid"])
        if row is None:
            return None
        return {"name": pl["name"], "tag": pl["tag"], "server": row["server"],
                "x": row["x"] - 1, "y": row["y"], "age_hours": 0.0, "sheltered": True}

    def reply(self, text, s, target=None):
        who = target or s["conversation"]
        if not chat.in_conversation_with(who) and not chat.open_conversation(who, log=lambda m: None):
            return False
        self.in_conversation = True
        ok = chat.send_here(text)
        # what we just sent must not be read back as new
        self.watcher.new_commands("private", s["home_server"], prime=True, include_mine=True)
        return ok
