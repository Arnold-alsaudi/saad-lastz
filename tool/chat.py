"""Reads chat off the screen (OCR) and sends replies."""
import re
import time

import db
import device
import screens
from device import ocr

TABS = {"world": (283, 134), "alliance": (450, 134), "private": (785, 134)}
ALLIANCE_CHAT_SUBTAB = (246, 243)
INPUT_FIELD = (450, 1518)
SEND_BUTTON = (816, 1518)
CHAT_BAR = (450, 1545)          # the chat strip on the main screen

# "LV.35♂ [Ssj3]A63" — OCR turns the gender mark into junk, so skip anything up to the real name
_SPEAKER = re.compile(r"LV\.?\s*(\d+)[^A-Za-z\[]*(.+)$", re.I)
_TIME = re.compile(r"^(\d{1,2}-\d{1,2}\s+)?\d{1,2}[:.]\d{2}$")
_SERVER = re.compile(r"^#?(\d{1,4})$")
# the game prints a scam warning under the chat; it must never be read as part of a message
_WARNING = ("cautious", "private messaging", "unverified", "financial fraud",
            "download unknown", "stay alert")
MAX_NAME = 26                    # no player name is longer than this


def _is_warning(text):
    low = text.lower()
    return any(w in low for w in _WARNING)


def private_list(img=None, prefix="!"):
    """[(sender, preview, y)] for the rows on the private-chat list screen.
    A row still counts when OCR can't read the name line — the message line is what matters."""
    img = img or device.screenshot()
    lines = sorted(ocr.read(img, box=(150, 320, 885, 1465)), key=lambda l: l["y"])
    rows, sender, cur, have_preview = [], "", None, True
    for l in lines:
        t = l["text"].strip()
        if not t:
            continue
        m = _SPEAKER.search(t)
        if m:
            sender, cur, have_preview = m.group(2).strip(), None, False
            continue
        if _TIME.match(t):
            if cur is not None:
                cur["time"] = t              # same text sent twice differs by its time
            cur, have_preview = None, True
            continue
        if not have_preview:
            cur = {"sender": sender, "preview": t, "y": l["y"], "time": ""}
            rows.append(cur)
            have_preview = True
        elif t.startswith(prefix or "!"):
            cur = {"sender": "", "preview": t, "y": l["y"], "time": ""}
            rows.append(cur)                 # name unreadable, but clearly a command
    return [(r["sender"], r["preview"], r["y"], r["time"]) for r in rows]


def back_to_list():
    device.tap(84, 1518, wait=1.3)
    return conversation_title() is None


def in_conversation_with(who, img=None):
    t = conversation_title(img)
    return bool(t) and db.name_key(who) in db.name_key(t)


def open_conversation(who, log=print):
    """Opens the private conversation with `who`. No navigation at all if we're already in it."""
    if in_conversation_with(who):              # already there — don't touch the screen
        return True
    open_chat("private", log=log)
    if conversation_title():                   # a different conversation is open: back to the list
        device.tap(84, 1518, wait=1.5)
    for l in ocr.read(device.screenshot(), box=(150, 330, 880, 1460)):
        if db.name_key(who) and db.name_key(who) in db.name_key(l["text"]):
            device.tap(450, l["y"] + 20, wait=1.5)
            break
    return in_conversation_with(who)


def open_chat(channel, log=print):
    s = screens.look()
    if s.name != "chat":
        screens.go_home(log=log)
        s = screens.tap_until(*CHAT_BAR, "chat", timeout=5)
        if s.name != "chat":
            raise screens.NavError(f"chat didn't open (on {s.name})")
    device.tap(*TABS[channel], wait=1.2)
    if channel == "alliance":
        device.tap(*ALLIANCE_CHAT_SUBTAB, wait=1.0)
    return screens.look()


def read_messages(img=None, with_side=False):
    """[(speaker, text, y)] for chat bubbles on screen, top to bottom.
    with_side=True adds a 4th item: True for the bot account's own (right-aligned) messages."""
    img = img or device.screenshot()
    lines = sorted(ocr.read(img, box=(20, 280, 885, 1440)), key=lambda l: l["y"])
    msgs, speaker, mine, cur = [], "", False, None
    for l in lines:
        t = l["text"].strip()
        if not t or _TIME.match(t) or t in ("Chat", "Notice") or _is_warning(t):
            cur = None
            continue
        m = _SPEAKER.search(t)
        if m:
            speaker = m.group(2).strip()
            mine = l["x"] > 400          # own name line is right-aligned next to the avatar
            cur = None
            continue
        if cur and l["y"] - cur["y_last"] < 48 and abs(l["x"] - cur["x"]) < 70:
            cur["text"] += " " + t
            cur["y_last"] = l["y"]
            continue
        cur = {"speaker": speaker, "text": t, "x": l["x"], "y": l["y"], "y_last": l["y"], "mine": mine}
        msgs.append(cur)
    if with_side:
        return [(m["speaker"], m["text"], m["y"], m["mine"]) for m in msgs]
    return [(m["speaker"], m["text"], m["y"]) for m in msgs]


_NOT_TITLE = ("private chat", "group chat", "chat", "notice", "friend post", "world", "alliance", "duel")


def conversation_title(img=None):
    """Name centered at the top of an OPEN private conversation, or None on the conversation list.
    Independent of the input box (which may hold typed text)."""
    img = img or device.screenshot()
    best = None
    for l in ocr.read(img, box=(150, 205, 780, 275)):
        t = l["text"].strip()
        tl = t.lower()
        if not t or "invaded" in tl or "defense" in tl or any(n == tl for n in _NOT_TITLE):
            continue
        # the open-conversation title is roughly centered; list rows start at the left
        if l["x"] + l["w"] / 2 < 330:
            continue
        if best is None or l["y"] < best[1]:
            best = (t, l["y"])
    return best[0] if best else None


INFO_WORDS = ("migration", "migrate", "mig")
WHERE_WORDS = ("where", "loc", "location", "pos")


def parse_command(text, home_server, prefix="!", info_words=None, where_words=None,
                  min_server=None, max_server=None):
    """'!migration Name 404' / '!Name 404' / '!where Name 404' -> (name, server, kind) or None.
    The prefix and the keywords come from the dashboard settings. The game prints a scam
    warning under private messages that OCR merges into the line, so the server is taken as
    the first number in the allowed range and everything after it is dropped as noise."""
    info_words = [w.lower() for w in (info_words or INFO_WORDS) if w]
    where_words = [w.lower() for w in (where_words or WHERE_WORDS) if w]
    lo = min_server or 1
    hi = max_server or 9999
    t = text.strip()
    prefix = prefix or "!"
    if not t.startswith(prefix):
        return None
    parts = t[len(prefix):].split()
    kind = "info"
    if parts and parts[0].lower() in info_words:
        parts = parts[1:]
    elif parts and parts[0].lower() in where_words:
        kind, parts = "where", parts[1:]
    if not parts:
        return None
    # the server is the first bare number inside the allowed range; the name is what comes
    # before it, and anything after it (the scam-warning text OCR tacked on) is thrown away
    server, name_parts = None, []
    for tok in parts:
        digits = "".join(ch for ch in tok if ch.isdigit())
        if digits and digits == tok and lo <= int(digits) <= hi:
            server = int(digits)
            break
        name_parts.append(tok)
    name = " ".join(name_parts).strip()[:MAX_NAME].strip()
    return (name, server, kind) if name and not _is_warning(name) else None


def send(channel, text, log=print):
    """Types and sends a message in the given channel. Text must be ASCII (ADB limitation)."""
    open_chat(channel, log=log)
    return send_here(text)


def _field_text():
    return ocr.text(device.screenshot(), box=(140, 1440, 760, 1575)).replace("\n", " ")


def _box_empty():
    """True when the input box shows its placeholder again — i.e. the message went out."""
    return "tap to enter" in _field_text().lower()


MAX_CHARS = 80          # the game's chat box refuses longer messages


def send_here(text, attempts=2):
    """Sends one message, splitting it when it's longer than the game allows."""
    if len(text) > MAX_CHARS:
        chunks, cur = [], ""
        for part in text.split(" | "):
            if cur and len(cur) + 3 + len(part) > MAX_CHARS:
                chunks.append(cur)
                cur = part
            else:
                cur = f"{cur} | {part}" if cur else part
        chunks.append(cur)
        return all(_send_one(c, attempts) for c in chunks)
    return _send_one(text, attempts)


def _send_one(text, attempts=2):
    """Sends into the conversation that's open right now. Never sends the same text twice:
    confirmation is 'the input box emptied', which is far more reliable than re-reading the bubble."""
    probe = "".join(ch for ch in text if ch.isalnum())[-8:].lower()
    for attempt in range(attempts):
        device.tap(*INPUT_FIELD, wait=0.8)
        device.clear_field(80)
        device.type_text(text)
        # wait until the game actually has the text in the box (long text takes a moment)
        end = time.time() + 5
        while time.time() < end:
            if probe in "".join(ch for ch in _field_text() if ch.isalnum()).lower():
                break
            time.sleep(0.4)
        else:
            continue                      # never got typed: safe to try again, nothing was sent
        device.tap(816, 1510, wait=1.2)
        end = time.time() + 6
        while time.time() < end:
            img = device.screenshot()
            if "tap to enter" in ocr.text(img, box=(140, 1440, 760, 1575)).lower():
                return True               # box cleared => sent
            if any(probe in "".join(c for c in m[1] if c.isalnum()).lower()
                   for m in read_messages(img)[-3:]):
                return True               # the message is visible in the chat
            time.sleep(0.5)
        # box still holds the text: the send didn't register, tap send once more (no retype)
        device.tap(816, 1510, wait=1.5)
        if _box_empty():
            return True
        device.clear_field(80)            # give up on this text, leave the box clean
        return False
    return False


class Watcher:
    """Remembers what was already on screen so only new commands come out."""

    def __init__(self):
        self.counts = {}      # (channel, speaker, text) -> how many times it was visible last time

    def new_commands(self, channel, home_server, prime=False, include_mine=False, img=None, opts=None):
        # bot replies never start with "!", so the account's own "!" lines are safe to include
        msgs = [m for m in read_messages(img, with_side=True) if include_mine or not m[3]]
        now = {}
        for sp, tx, _, _ in msgs:
            now[(channel, sp, tx)] = now.get((channel, sp, tx), 0) + 1
        fresh = []
        if not prime:
            for key, n in now.items():
                o = opts or {}
                if n > self.counts.get(key, 0) and key[2].startswith(o.get("prefix") or "!"):
                    cmd = parse_command(key[2], home_server, o.get("prefix"),
                                        o.get("info_words"), o.get("where_words"),
                                        o.get("min_server"), o.get("max_server"))
                    if cmd:
                        fresh.append({"channel": channel, "sender": key[1], "text": key[2],
                                      "name": cmd[0], "server": cmd[1], "kind": cmd[2]})
        # keep what was seen; forget lines that scrolled away a while ago
        for key, n in now.items():
            self.counts[key] = n
        if len(self.counts) > 400:
            self.counts = dict(list(self.counts.items())[-200:])
        return fresh
