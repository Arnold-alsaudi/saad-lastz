"""
Knows the game's screens and how to move between them. Every tap is preceded by a check of
which screen is showing, so a surprise popup never gets a blind tap.
Coordinates are for BlueStacks at 900x1600 portrait.
"""
import time

import db
import device
from device import ocr

WORLD_BUTTON = (803, 1530)    # bottom-right "World"/"Headquarters" toggle
BACK_ARROW = (84, 1520)      # bottom-left back arrow on full-screen menus (on the main screen this is "Hero"!)
MAGNIFIER = (68, 1290)
STATE_FIELD = (277, 220)
X_FIELD = (442, 220)
Y_FIELD = (607, 220)
INPUT_OK = (818, 1548)
MAP_CENTER = (450, 650)
PRESIDENTIAL = (542, 1110)
PALACE_RANKINGS = (780, 1518)
ALLIANCE_POWER_TILE = (288, 280)
ALLIANCE_MEMBERS_BTN = (283, 715)
MEMBERS_CLOSE = (749, 297)
ALLIANCE_CLOSE = (749, 236)
MEMBERS_AREA = (110, 800, 790, 1400)
ALLIANCE_LIST_AREA = (40, 180, 860, 1450)


class Screen:
    def __init__(self, img, lines):
        self.img, self.lines = img, lines
        self.text = " | ".join(l["text"] for l in lines)
        self.name = self._detect()

    def has(self, word, box=None):
        for l in self.lines:
            if word.lower() in l["text"].lower():
                if box is None or (box[0] <= l["x"] <= box[2] and box[1] <= l["y"] <= box[3]):
                    return True
        return False

    def _detect(self):
        if self.has("logged in on another") or self.has("another device"):
            return "kicked"
        bottom = [l for l in self.lines if l["y"] > 1490]
        if len(bottom) <= 2 and any(l["x"] > 720 and l["text"].strip().upper().replace("0", "O") == "OK"
                                    for l in bottom):
            return "input_bar"
        # the member popup's buttons sit mid-screen; the chat's "Private Chat" tab is at the top
        low = [l["text"].lower() for l in self.lines if l["y"] > 300]
        if any("chat" in t and ("ivate" in t or "priv" in t) for t in low) or any("detail" in t for t in low):
            if not self.has("Tap to enter text") and not self.has("Private Chat", (600, 0, 900, 200)):
                return "member_popup"
        if self.has("Contact Leader"):
            return "alliance_info"
        if self.has("Their Profile") or self.has("Their Posts"):
            return "profile"
        if self.has("Members", (300, 250, 600, 340)):
            return "members"
        if self.has("Alliance Name") and self.has("Viewing Leaderboard"):
            return "alliance_power"
        if self.has("Survivor") and self.has("Viewing Leaderboard"):
            return "player_power"
        if self.has("Viewing Leaderboard"):
            return "rankings"
        if self.has("Official Positions"):
            return "palace"
        if self.has("Presidential") or self.has("Capture Points"):
            return "capital_panel"
        if self.has("Tap to enter text"):
            return "chat"
        if self.has("Kill Rewards") or self.has("Chance to Obtain") or (self.has("Special") and self.has("Enemy")) \
                or self.has("Werewolf") or self.has("Succubus") or self.has("Search", (300, 1480, 620, 1590)):
            return "search_panel"
        if self.has("Recruit") and self.has("Heroes"):
            return "heroes"
        # The busy map confuses full-screen OCR; read the bottom bar on its own, enlarged.
        bar = " ".join(l["text"] for l in ocr.read(self.img, box=(0, 1500, 900, 1600), scale=1.6)).lower()
        if "hero" in bar:
            # the bottom-right button names the *other* view: "Headquarters" = we're on the world map
            if "headq" in bar or "quarters" in bar:
                return "main"
            if "world" in bar:
                return "city"
        return "unknown"

    def __repr__(self):
        return f"<{self.name}>"


def look():
    img = device.screenshot()
    s = Screen(img, ocr.read(img))
    if s.name == "kicked":
        raise AccountInUse("the bot account was signed in on another device")
    return s


class NavError(Exception):
    pass


class AccountInUse(NavError):
    """The bot account was opened on another device; the bot must stop and wait for the owner."""


def wait_for(names, timeout=6.0, interval=0.6):
    names = [names] if isinstance(names, str) else names
    end = time.time() + timeout
    s = look()
    while s.name not in names and time.time() < end:
        time.sleep(interval)
        s = look()
    return s


def tap_until(x, y, expect, timeout=5.0, retries=1, press=False):
    """Taps, then waits (polling) for one of `expect` screens; taps once more if nothing happened."""
    s = None
    for attempt in range(retries + 1):
        (device.press if press else device.tap)(x, y, wait=0.8)
        s = wait_for(expect, timeout=timeout)
        if s.name in ([expect] if isinstance(expect, str) else expect):
            return s
    return s


def go_home(max_steps=12, log=print):
    """Backs out of whatever is open until the main screen shows."""
    last = None
    go_home._unknown = 0
    for _ in range(max_steps):
        s = look()
        if s.name == "main":
            return s
        log(f"  home: on {s.name}")
        if s.name == "city":
            device.tap(*WORLD_BUTTON, wait=2.5)   # switch from the city to the world map
        elif s.name == "members":
            device.tap(*MEMBERS_CLOSE)
        elif s.name == "alliance_info":
            device.tap(*ALLIANCE_CLOSE)
        elif s.name in ("input_bar", "chat", "search_panel", "capital_panel", "member_popup", "profile"):
            device.key(4)
        elif s.name in ("rankings", "alliance_power", "player_power", "palace", "heroes"):
            # known full-screen menus: these have the on-screen back arrow
            device.press(*BACK_ARROW, wait=1.8)
        else:
            # unknown: look once more (OCR on the busy map is flaky) before doing anything
            time.sleep(1.0)
            again = look()
            if again.name in ("main", "city") or again.name != "unknown":
                last = again
                continue
            unknown_count = getattr(go_home, "_unknown", 0) + 1
            go_home._unknown = unknown_count
            if unknown_count > 5:
                go_home._unknown = 0
                raise NavError("unknown screen — stopped instead of tapping blindly")
            # Android back dismisses most surprise popups (rewards, warnings, ads) safely;
            # it never taps a guessed spot, so it can't do anything destructive
            device.key(4, wait=1.5)
        last = s
    raise NavError("couldn't get back to the main screen")


def _type_into(field, value):
    device.tap(*field, wait=1.0)
    s = wait_for("input_bar", timeout=3)
    if s.name != "input_bar":
        raise NavError(f"input box didn't open (on {s.name})")
    device.clear_field()
    device.type_text(str(value))
    time.sleep(0.4)
    device.tap(*INPUT_OK, wait=1.5)  # OK also runs the search


def goto_state_rankings(state, log=print, board="alliance"):
    """Main screen -> State <state> capital -> Presidential Palace -> Rankings -> Alliance/Personal Power."""
    go_home(log=log)
    device.tap(*MAGNIFIER, wait=1.5)
    s = wait_for("search_panel", timeout=4)
    if s.name != "search_panel":
        raise NavError(f"search panel didn't open (on {s.name})")
    # make sure X/Y point at the capital (500,500) before the state number triggers the jump
    xy = ocr.text(s.img, box=(380, 195, 680, 250)).replace(" ", "")
    if "500" not in xy or xy.count("500") < 2:
        log(f"  setting X/Y to 500 (was {xy!r})")
        _type_into(X_FIELD, 500)
        if look().name != "search_panel":
            device.tap(*MAGNIFIER, wait=1.5)
        _type_into(Y_FIELD, 500)
        if look().name != "search_panel":
            device.tap(*MAGNIFIER, wait=1.5)
    _type_into(STATE_FIELD, state)
    time.sleep(2.5)

    for attempt in range(3):
        s = wait_for(["main", "search_panel"], timeout=8)
        if s.name == "search_panel":           # still open: run the search with the button
            device.tap(708, 220, wait=3)
            continue
        if s.name != "main":
            raise NavError(f"after search expected the map, got {s.name}")
        device.tap(MAP_CENTER[0], MAP_CENTER[1] + attempt * 60, wait=1.5)
        s = wait_for("capital_panel", timeout=3)
        if s.name == "capital_panel":
            break
        device.key(4)
    else:
        raise NavError("couldn't open the capital")

    device.tap(*PRESIDENTIAL, wait=2)
    s = wait_for("palace", timeout=5)
    if s.name != "palace":
        raise NavError(f"palace didn't open (on {s.name})")
    device.tap(*PALACE_RANKINGS, wait=2)
    s = wait_for("rankings", timeout=5)
    if s.name != "rankings":
        raise NavError(f"rankings didn't open (on {s.name})")
    if f"{state}" not in s.text:
        raise NavError(f"rankings are not for state {state}: {s.text[-80:]}")
    if board == "rankings":
        return s
    if board == "personal":
        tile = [l for l in s.lines if "personal power" in l["text"].lower()]
        if not tile:
            raise NavError("Personal Power tile not found")
        s = tap_until(tile[0]["x"] + tile[0]["w"] / 2, tile[0]["y"] + 60, "player_power", timeout=5)
        if s.name != "player_power":
            raise NavError(f"Personal Power list didn't open (on {s.name})")
        return s
    device.tap(*ALLIANCE_POWER_TILE, wait=2)
    s = wait_for("alliance_power", timeout=5)
    if s.name != "alliance_power":
        raise NavError(f"alliance list didn't open (on {s.name})")
    return s


def read_alliance_rows(s):
    """[(tag, name, y)] for the alliance rows visible on the Alliance Power list."""
    rows = []
    for l in s.lines:
        t = l["text"].strip()
        if t.startswith("[") and "]" in t and l["y"] < 1440 and l["x"] < 500:
            tag = t[1:t.index("]")]
            rows.append((tag, t[t.index("]") + 1:].strip(), l["y"] + l["h"] / 2))
    return rows


def scroll_alliance_list():
    device.swipe(450, 1300, 450, 450, 700, wait=1.5)


def open_members(row_y, log=print):
    """Taps an alliance row, then Members. Returns the event id before the tap (to wait for al.rank)."""
    before = db.last_event_id()
    s = tap_until(450, row_y, "alliance_info")
    if s.name != "alliance_info":
        raise NavError(f"alliance page didn't open (on {s.name})")
    s = tap_until(*ALLIANCE_MEMBERS_BTN, "members")
    if s.name != "members":
        raise NavError(f"members didn't open (on {s.name})")
    return before


def close_members():
    """From the member popup / members list / alliance page back to the Alliance Power list."""
    for _ in range(5):
        s = look()
        if s.name == "alliance_power":
            return s
        if s.name in ("member_popup", "profile"):
            device.key(4, wait=1.5)
        elif s.name == "members":
            tap_until(*MEMBERS_CLOSE, ["alliance_info", "alliance_power"], timeout=4)
        elif s.name == "alliance_info":
            tap_until(*ALLIANCE_CLOSE, "alliance_power", timeout=4)
        else:
            raise NavError(f"unexpected screen while closing members: {s.name}")
    return look()


def _name_matches(key, text):
    lk = db.name_key(text)
    return bool(lk) and (lk == key or (len(key) >= 4 and len(lk) >= 4 and (key in lk or lk in key)))


def _locate(key):
    lines = ocr.read(device.screenshot(), box=MEMBERS_AREA, scale=1.3)
    for l in lines:
        # skip the power/level line under each name ("35 323.7M")
        if _name_matches(key, l["text"]) and 830 <= l["y"] <= 1360:
            return l["x"] + min(l["w"], 140) / 2, l["y"] + l["h"] / 2
    return None, " ".join(l["text"] for l in lines)


def open_member_details(pos):
    """Taps a member card, then the popup's Details button (which makes the game send the full card)."""
    s = tap_until(*pos, "member_popup", timeout=4)
    if s.name != "member_popup":
        return False
    # OCR can't read the white-on-green "Details", but reads "Private Chat" next to it
    pc = [l for l in s.lines if "chat" in l["text"].lower() and l["y"] > 300]
    if pc:
        x, y = pc[0]["x"] + pc[0]["w"] / 2 - 218, pc[0]["y"] + pc[0]["h"] / 2
    else:
        x, y = max(200, pos[0] - 120), pos[1] + 96
    device.tap(x, y, wait=1.0)
    return True


def find_member_on_screen(name, max_scrolls=16):
    """Scrolls the Members grid until `name` is fully visible; returns (x, y) to tap or None."""
    key = db.name_key(name)
    seen_pages = set()
    for _ in range(max_scrolls + 1):
        found = _locate(key)
        if found[0] is not None:
            time.sleep(0.6)                      # let any scroll momentum settle, then confirm
            again = _locate(key)
            if again[0] is not None and abs(again[1] - found[1]) < 25:
                return again
            continue
        page = found[1]
        if page in seen_pages:
            return None                          # same page twice: we're at the bottom
        seen_pages.add(page)
        device.swipe(450, 1250, 450, 1000, 600, wait=1.4)
    return None
