"""Last Z loc-bot loop (macOS):
screenshot the game chat -> AI reads new "!" commands -> look the player up on the game
server (direct connection) -> type the castle location back into the chat.

The heavy platform work (find the Last Z window, screenshot it, click, type) is in macos.py.
The lookups reuse the same engine the Windows bot uses (direct.py + locate.py), so they work
on any machine that can reach the game server once login.bin is present.
"""
import json
import os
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
    "answered_count": 0,
    # license / permissions bookkeeping (read by main.py)
    "lic": {},
    "lic_checked": 0,
    "unlock_hash": "",
    "last_version": 0,
    "perm_version": 0,
}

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
        digits = "".join(c for c in tok if c.isdigit())
        if digits and digits == tok and lo <= int(digits) <= hi:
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
        if not self._key():
            return self._set("error", "حط مفتاح Claude (أو Gemini) في الإعدادات")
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
        self._seen.clear()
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
        while self.running:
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
        jpeg = macos.capture_jpeg(win["id"])
        if not jpeg:
            return self._set("error", "مش قادر يصوّر الشاشة — راجع إذن تسجيل الشاشة")
        read = self.read_chat(jpeg)
        if read is None:
            return
        box = read.get("input_box") or read.get("send_button")
        cmds = read.get("commands") or []
        new = [c for c in cmds if c.get("text")
               and db.name_key(c["text"]) and db.name_key(c["text"]) not in self._seen]
        if not new:
            return self._set("running", "بيراقب الشات")
        for c in new:
            if not self.running:
                break
            self.handle(c, win, box)

    def read_chat(self, jpeg):
        prefix = self.cfg.get("prefix") or "!"
        prompt = (
            "This is a screenshot of the Last Z game chat on screen. Read the visible chat messages.\n"
            "Find every message that STARTS WITH \"%s\" (a command typed by a player), e.g. \"%sloc Name 390\".\n"
            "Also locate the text input box at the bottom where a new message is typed.\n"
            "Answer ONLY with compact JSON, nothing else:\n"
            "{\"commands\":[{\"text\":\"the message EXACTLY as written\"}],"
            "\"input_box\":[x,y],\"send_button\":[x,y]}\n"
            "x,y are 0-1000 relative to THIS image (center of the element). "
            "If no command messages are visible, return \"commands\":[] but still give input_box."
            % (prefix, prefix)
        )
        try:
            if self._provider() == "claude":
                r = net.ask_claude(self.cfg["claude_key"], self.cfg.get("claude_model"), prompt, jpeg)
            else:
                model = net.pick_flash_model(self.cfg["gemini_key"]) if self.cfg.get("gemini_model") in (None, "", "auto") else self.cfg["gemini_model"]
                r = net.ask_gemini(self.cfg["gemini_key"], model, prompt, jpeg)
        except Exception as e:
            self._logline("AI: " + ascii_only(str(getattr(e, "message", e))))
            return None
        return r if isinstance(r, dict) else None

    def handle(self, c, win, box):
        self._seen.append(db.name_key(c["text"]))
        lo, hi = int(self.cfg["server_from"]), int(self.cfg["server_to"])
        cmd = parse_command(c["text"], self.cfg.get("prefix") or "!", lo, hi)
        if not cmd:
            return
        self._set("running", "بيدور على " + ascii_only(cmd["name"]))
        reply = self.lookup_reply(cmd)
        if not reply:
            where = (" #%d" % cmd["server"]) if cmd["server"] else ""
            reply = "%s%s: not found" % (ascii_only(cmd["name"]), where)
        self.send_reply(reply, win, box)
        self.cfg["answered_count"] = int(self.cfg.get("answered_count") or 0) + 1
        self.cfg.save()
        self._logline(ascii_only(cmd["text"]) + " -> " + reply)
        self._set("running", "بيراقب الشات")

    def lookup_reply(self, cmd):
        try:
            if cmd["kind"] == "where":
                hits = locate.find(cmd["name"], cmd["server"], engine=self._game)
                if hits:
                    return locate.reply_for(hits[0])
                return None
            p = self._game.lookup(cmd["name"], cmd["server"])
            if not p:
                return None
            return self._info_reply(p)
        except direct.OutOfRange as oor:
            return "%s is in #%s (outside range)" % (ascii_only(oor.player_name), oor.server)
        except Exception as e:
            self._logline("lookup: " + ascii_only(str(e)))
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
        x, y = macos.to_screen(win, box[0], box[1])
        macos.click(x, y)
        time.sleep(0.35)
        macos.type_text(text)
        time.sleep(0.25)
        macos.press_return()
        time.sleep(0.3)
