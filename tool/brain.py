"""Finds a player in a state and builds the chat reply."""
import time

import db
import device
import screens

CACHE_SECONDS = 30 * 60          # a migration power younger than this is answered straight from the DB


def fmt(n):
    """232000000 -> '232m', 472420000 -> '472.42m', 1.5e9 -> '1.5b'."""
    if n is None:
        return "?"
    for div, suf in ((1e9, "b"), (1e6, "m"), (1e3, "k")):
        if abs(n) >= div:
            return f"{n / div:.2f}".rstrip("0").rstrip(".") + suf
    return str(n)


def ascii_only(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")          # ę -> e + accent, then the accent is dropped
    return "".join(ch for ch in s if 32 <= ord(ch) < 127).strip()


def reply_for(p):
    """One chat message; the game wraps it into a block. ADB can't type real newlines
    (Enter would send), so fields are separated with ' | '."""
    g = p.get if hasattr(p, "get") else (lambda k, d=None: p[k] if k in p.keys() else d)
    parts = [f"Player: {ascii_only(g('name')) or 'player'}",
             f"Alliance: ({ascii_only(g('tag'))})" if g("tag") else "Alliance: -",
             f"Server: #{g('server')}",
             f"Peak Power: {fmt(g('max_power') or g('power'))}",
             f"Migration Power: {fmt(g('migrate_power'))}",
             f"VIP Level: {g('vip') if g('vip') is not None else '-'}"]
    return " | ".join(parts)


def capture_alive():
    st = db.get_settings().get("capture_status")
    return bool(st) and time.time() - st["ts"] < 15


def _wait_event(kind, after_id, match, timeout):
    end = time.time() + timeout
    while time.time() < end:
        for e in db.events_since(after_id, kind):
            hit = match(e["data"])
            if hit:
                return hit
        time.sleep(0.3)
    return None


def _same_tag(a, b):
    norm = lambda t: (t or "").lower().replace("0", "o").replace("1", "i").replace("l", "i")
    return bool(a) and bool(b) and norm(a) == norm(b)


def _row_matches(key, text):
    t = text.split("]", 1)[1] if text.startswith("[") and "]" in text else text
    k = db.name_key(t)
    return bool(k) and (k == key or (len(key) >= 4 and len(k) >= 4 and (key in k or k in key)))


def lookup_personal(name, server, log=print, max_pages=14):
    """Fast path: State <server> → Rankings → Personal Power (top 100) → tap the player → profile.
    Returns a dict ready for reply_for(), or None if the player isn't on the list."""
    key = db.name_key(name)
    s = screens.goto_state_rankings(server, log=log, board="personal")
    seen = set()
    for page in range(max_pages):
        rows = [l for l in s.lines if l["text"].startswith("[") and 180 < l["y"] < 1260 and l["x"] < 420]
        hit = next((r for r in rows if _row_matches(key, r["text"])), None)
        if hit:
            log(f"  found {hit['text']} on the Personal Power list")
            before = db.last_event_id()
            screens.tap_until(450, hit["y"] + hit["h"] / 2, "profile", timeout=5)
            got = _wait_event("multi", before, lambda d: next(
                (p for p in d["players"] if _row_matches(key, p["name"])), None), timeout=6)
            prof = _wait_event("profile", before, lambda d: d if _row_matches(key, d["name"]) else None, timeout=2)
            screens.go_home(log=log)
            src = got or prof
            if not src:
                return None
            return {"name": src["name"], "tag": src.get("tag"), "server": src.get("server") or server,
                    "power": (got or {}).get("power") or (prof or {}).get("power"),
                    "migrate_power": src.get("migratePower")}
        page_key = " ".join(r["text"] for r in rows)
        if page_key in seen:
            break                       # bottom of the list
        seen.add(page_key)
        device.swipe(450, 1150, 450, 450, 700, wait=1.5)
        s = screens.look()
        if s.name != "player_power":
            raise screens.NavError(f"left the Personal Power list (on {s.name})")
    screens.go_home(log=log)
    return None


def lookup(name, server, max_alliances=15, log=print):
    """Personal Power list first; alliances only if the player isn't in the top 100."""
    if not capture_alive():
        raise RuntimeError("capture service isn't running (start_bot as Administrator)")
    cached = [r for r in db.find_players(name, server) if r["migrate_power"] is not None
              and r["migrate_updated"] and time.time() - r["migrate_updated"] < CACHE_SECONDS]
    if cached:
        log(f"  from cache: {cached[0]['name']}")
        return cached[0]
    p = lookup_personal(name, server, log=log)
    if p:
        return p
    log("  not in the top 100 — checking alliances")
    return lookup_alliances(name, server, max_alliances=max_alliances, log=log)


def lookup_alliances(name, server, max_alliances=15, log=print):
    """Returns the player's DB row (with migration power) or None."""
    if not capture_alive():
        raise RuntimeError("capture service isn't running (start_capture / start_bot as Administrator)")
    key = db.name_key(name)

    cached = [r for r in db.find_players(name, server) if r["migrate_power"] is not None
              and r["migrate_updated"] and time.time() - r["migrate_updated"] < CACHE_SECONDS]
    if cached:
        log(f"  from cache: {cached[0]['name']}")
        return cached[0]

    known = db.find_players(name, server)
    hint_tag = known[0]["tag"] if known else None
    log(f"  going to state {server}" + (f" (last seen in [{hint_tag}])" if hint_tag else ""))
    s = screens.goto_state_rankings(server, log=log)

    visited, opened = set(), 0
    for page in range(4):
        rows = screens.read_alliance_rows(s)
        # the alliance we already know about goes first
        rows.sort(key=lambda r: 0 if _same_tag(r[0], hint_tag) else 1)
        for tag, aname, y in rows:
            if tag.lower() in visited or opened >= max_alliances:
                continue
            visited.add(tag.lower())
            opened += 1
            log(f"  [{tag}] {aname}")
            before = screens.open_members(y, log=log)

            def members_match(d):
                exact = [m for m in d.get("members", []) if db.name_key(m["name"]) == key]
                if exact:
                    return exact[0]
                for m in d.get("members", []):
                    mk = db.name_key(m["name"])
                    if len(key) >= 4 and len(mk) >= 4 and (key in mk or mk in key):
                        return m
                return None

            got_list = _wait_event("members", before, lambda d: d, timeout=6)
            member = members_match(got_list) if got_list else None
            if not member:
                # the list event can arrive in pieces; check everything that came in
                member = _wait_event("members", before, members_match, timeout=1)
            if member:
                log(f"  found {member['name']} in [{tag}] — opening their card")
                pos = screens.find_member_on_screen(member["name"])
                if pos:
                    tap_id = db.last_event_id()
                    screens.open_member_details(pos)
                    card = _wait_event("multi", tap_id,
                                       lambda d: next((p for p in d["players"] if p["uid"] == member["uid"]), None),
                                       timeout=6)
                    screens.close_members()
                    if card:
                        rows = db.find_players(member["name"], server)
                        return next((r for r in rows if r["uid"] == member["uid"]), rows[0] if rows else None)
                screens.close_members()
                # couldn't open the card: still answer with power from the list
                rows = [r for r in db.find_players(member["name"], server) if r["uid"] == member["uid"]]
                return rows[0] if rows else None
            screens.close_members()
            s = screens.look()
        if opened >= max_alliances:
            break
        screens.scroll_alliance_list()
        s = screens.look()
    return None
