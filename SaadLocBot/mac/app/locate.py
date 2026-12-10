"""
Player locator: scans a state's world map through the direct connection and records
every city's owner and coordinates, so a name can be turned into x/y instantly.

    python locate.py scan 390          # map one state (~3-4 min)
    python locate.py find "Grem Reaper"
    python locate.py find Banner69 390
"""
import sys
import time

import db
import direct

# one view covers about 25 tiles across X and 41 down Y, so the steps must stay under those
STEP_X, STEP_Y = 20, 34
MAP_MIN, MAP_MAX = 0, 1000


def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        if not x & 0x80:
            return r, i
        s += 7


def _fields(b):
    """Generic protobuf walk -> (field_no, wiretype, value)."""
    i = 0
    while i < len(b):
        try:
            key, i = _varint(b, i)
        except (IndexError, ValueError):
            return
        f, wt = key >> 3, key & 7
        try:
            if wt == 0:
                v, i = _varint(b, i)
            elif wt == 2:
                n, i = _varint(b, i)
                v, i = b[i:i + n], i + n
            elif wt == 5:
                v, i = b[i:i + 4], i + 4
            elif wt == 1:
                v, i = b[i:i + 8], i + 8
            else:
                return
        except (IndexError, ValueError):
            return
        yield f, wt, v


def point_owner(blob):
    """The player uid that owns this map point, or None (monsters, alliance buildings...)."""
    for f, wt, v in _fields(bytes(blob)):
        if f == 3 and wt == 2:
            for sf, swt, sv in _fields(v):
                if sf == 1 and swt == 2 and sv.isdigit() and len(sv) >= 14:
                    return sv.decode()
    return None


class Locator:
    def __init__(self, engine=None, log=print):
        self.e = engine or direct.Engine(log=log)
        self.log = log

    @staticmethod
    def _cities(reply):
        """[(uid, x, y)] from one map reply. A point id is Y*1000 + X."""
        out = []
        for blob, pid in zip(reply.get("points") or [], reply.get("pointsIds") or []):
            uid = point_owner(blob)
            if uid:
                out.append((uid, pid % 1000, pid // 1000))
        return out

    def area(self, server, x, y):
        r = self.e.req("world.get.new", {"type": 0, "x": int(x), "y": int(y), "is_portrait": 1,
                                         "timeStamp": int(time.time()), "serverId": int(server),
                                         "marchLimit": 300, "viewLvl": 0, "worldId": 0}, timeout=12)
        return self._cities(r)

    def scan(self, server, stop=lambda: False, progress=None, batch=12):
        """Walks the whole map of one state and stores every city position."""
        t0 = time.time()
        seen, buf, fails, empties = set(), [], 0, 0
        views = [(x, y)
                 for x in range(MAP_MIN + STEP_X // 2, MAP_MAX, STEP_X)
                 for y in range(MAP_MIN + STEP_Y // 2, MAP_MAX, STEP_Y)]
        total, done = len(views), 0

        pending = list(views)
        for attempt in range(3):               # any view that doesn't answer is asked again
            if not pending or stop():
                break
            missed = []
            for i in range(0, len(pending), batch):
                if stop():
                    break
                chunk = pending[i:i + batch]
                params = [{"type": 0, "x": int(x), "y": int(y), "is_portrait": 1,
                           "timeStamp": int(time.time()), "serverId": int(server),
                           "marchLimit": 300, "viewLvl": 0, "worldId": 0} for x, y in chunk]
                try:
                    replies = self.e.request_many("world.get.new", params)
                except Exception as ex:
                    fails += 1
                    missed.extend(chunk)
                    self.log(f"locate: {server} batch failed ({ex})")
                    if fails >= 5:
                        raise RuntimeError(f"state {server} aborted after {fails} failed batches")
                    time.sleep(3)
                    continue
                fails = 0
                answered = {(p["x"], p["y"]) for p, _ in replies}
                missed.extend(c for c in chunk if c not in answered)
                done += len(answered)
                # the server starts answering with empty views when pushed too hard;
                # treat a run of those as throttling, back off and ask again later
                if replies and not any(r.get("pointsIds") for _, r in replies):
                    empties += 1
                    if empties >= 2:
                        missed.extend(chunk)          # ask these again after the pause
                        self.log(f"locate: {server} throttled — pausing")
                        time.sleep(15)
                        empties = 0
                        continue
                else:
                    empties = 0
                time.sleep(0.25)
                now = time.time()
                for _, reply in replies:
                    for uid, cx, cy in self._cities(reply):
                        if (uid, cx, cy) in seen:      # keep every point a player holds
                            continue
                        seen.add((uid, cx, cy))
                        buf.append((uid, server, cx, cy, now))
                if len(buf) >= 500:
                    self._save(buf)
                    buf = []
                if progress and (i // batch) % 10 == 0:
                    progress(done, total, len(seen))
            pending = missed
            if pending:
                self.log(f"locate: {server} re-asking {len(pending)} views")
                time.sleep(2)
        self._save(buf)
        if seen:                       # an empty result means something went wrong: scan it again later
            db.set_setting(f"scanned_{server}", time.time())
        self.log(f"locate: state {server} scanned — {len(seen)} cities in {time.time() - t0:.0f}s")
        return len(seen)

    @staticmethod
    def _save(rows):
        if not rows:
            return
        db.conn().executemany(
            """INSERT INTO positions(uid, server, x, y, updated) VALUES(?,?,?,?,?)
               ON CONFLICT(uid, x, y) DO UPDATE SET updated=excluded.updated""", rows)


SCAN_MAX_AGE = 24 * 3600


def scan_range(lo, hi, engine=None, stop=lambda: False, log=print):
    """Scans every state in the range that hasn't been mapped recently."""
    loc = Locator(engine, log)
    for server in range(lo, hi + 1):
        if stop():
            return
        last = db.get_settings().get(f"scanned_{server}") or 0
        if time.time() - last < SCAN_MAX_AGE:
            continue
        try:
            found = loc.scan(server, stop=stop)
            if found < 200:             # the server throttled us: wait and take one more run at it
                log(f"locate: state {server} looked thin ({found}) — retrying")
                time.sleep(20)
                loc.scan(server, stop=stop)
        except Exception as ex:
            log(f"locate: state {server} skipped ({ex})")
            return                      # connection trouble: try again next round
        time.sleep(8)                   # breathing room so the server doesn't start refusing


SHELTER_X = 100          # players parked in a shelter all sit in this narrow strip


def _main_level(engine, uid):
    """The player's home-base (main building) level, which marks their real castle."""
    try:
        r = engine.req("get.user.info.multi", {"uids": [str(uid)]}, timeout=8)
        return (r.get("uids") or [{}])[0].get("mainBuildingLevel")
    except Exception:
        return None


def _blob_castle(blob):
    """(owner_uid, building_level, name) from one map-point blob. The home castle is the
    only point that carries the player's name (field 14) and its own level (field 4)."""
    for f, wt, v in _fields(bytes(blob)):
        if f == 3 and wt == 2:
            owner = lvl = name = None
            for sf, sw, sv in _fields(v):
                if sf == 1 and sw == 2 and sv.isdigit():
                    owner = sv.decode()
                elif sf == 4 and sw == 0:
                    lvl = sv
                elif sf == 14 and sw == 2:
                    name = sv.decode(errors="ignore")
            return owner, lvl, name
    return None, None, None


def _view(engine, server, x, y):
    return engine.req("world.get.new", {"type": 0, "x": int(x), "y": int(y), "is_portrait": 1,
                                        "timeStamp": 0, "serverId": int(server), "marchLimit": 300,
                                        "viewLvl": 0, "worldId": 0}, timeout=10)


def _tile_castle(engine, server, x, y):
    """(owner_uid, level, name) for the map point at (x, y) from the live blob.
    owner_uid lets the caller confirm the tile hasn't changed hands since the scan."""
    pid = y * 1000 + x
    try:
        r = _view(engine, server, x, y)
    except Exception:
        return None, None, None
    for blob, p in zip(r.get("points") or [], r.get("pointsIds") or []):
        if p == pid:
            return _blob_castle(blob)
    return None, None, None


SCAN_SX, SCAN_SY = 16, 28         # dense live-scan step: same overlap the thorough scan uses


def scan_for(engine, server, uid, hint_rows=None, progress=None, deadline=None, step=None, stop=None):
    """Live-scans a state for the player's home castle and returns (x, y) or None.
    Looks around the player's known tiles first (a moved castle is usually nearby), then
    sweeps the WHOLE map densely — retrying throttled views — until the castle is found or
    the map is exhausted. Calls progress(seconds) every ~15s so the asker sees it working.
    deadline is None by default, so it keeps searching the whole state until it finds it."""
    t0 = time.time()
    main = _main_level(engine, uid)
    centers, seen = [], set()

    def add(cx, cy):
        cx = max(MAP_MIN + 1, min(MAP_MAX - 1, int(cx)))
        cy = max(MAP_MIN + 1, min(MAP_MAX - 1, int(cy)))
        key = (cx // SCAN_SX, cy // SCAN_SY)
        if key not in seen:
            seen.add(key)
            centers.append((cx, cy))

    for r in (hint_rows or []):                       # the player's old spots first
        add(r["x"], r["y"])
    for x in range(MAP_MIN + SCAN_SX // 2, MAP_MAX, SCAN_SX):
        for y in range(MAP_MIN + SCAN_SY // 2, MAP_MAX, SCAN_SY):
            add(x, y)

    last = 0
    total = len(centers)
    BATCH = 12                                        # views asked in one go (same as the full scan)
    i = 0
    retry = []
    while i < total or retry:
        if deadline and time.time() - t0 > deadline:
            break
        if stop and stop():
            break
        if i < total:
            chunk = centers[i:i + BATCH]
            i += len(chunk)
        else:                                         # one more pass over views that came back empty
            chunk, retry = retry[:BATCH], retry[BATCH:]
            chunk = [c + (True,) for c in chunk]
        params = [{"type": 0, "x": int(c[0]), "y": int(c[1]), "is_portrait": 1, "timeStamp": 0,
                   "serverId": int(server), "marchLimit": 300, "viewLvl": 0, "worldId": 0}
                  for c in chunk]
        try:
            replies = engine.request_many("world.get.new", params)
        except Exception:
            replies = []
            time.sleep(2)
        got = {(p["x"], p["y"]) for p, r in replies if r and r.get("pointsIds")}
        for c in chunk:
            if (int(c[0]), int(c[1])) not in got and len(c) == 2:
                retry.append(c)
        if replies and not got:
            time.sleep(4)                             # throttled: ease off a little
        for _, r in replies:
            for blob, pid in zip((r or {}).get("points") or [], (r or {}).get("pointsIds") or []):
                owner, lvl, name = _blob_castle(blob)
                if not (owner and name):
                    continue
                x, y = pid % 1000, pid // 1000
                if str(owner) == str(uid) and (main is None or lvl == main):
                    _Locator_save(uid, server, x, y)
                    db.upsert_castle(uid, server, x, y, lvl)   # remember it so next time is instant
                    return x, y
        el = time.time() - t0
        if el - last >= 15:
            last = el
            if progress:
                progress(int(el))
            if step:                                  # same 15s beat, with how far along it is
                step(min(i, total), total, int(el))
        time.sleep(0.25)
    return None


def _Locator_save(uid, server, x, y):
    try:
        db.conn().execute(
            """INSERT INTO positions(uid, server, x, y, updated) VALUES(?,?,?,?,?)
               ON CONFLICT(uid, x, y) DO UPDATE SET updated=excluded.updated""",
            (uid, server, x, y, time.time()))
    except Exception:
        pass


def best_point(rows, engine=None, uid=None, name=None):
    """The player's HOME castle among their stored points — the only map point that carries
    the player's name (protobuf field 14). Verified against the owner uid AND, when known,
    the player's real name, so a changed-hands or mislabelled tile never returns the wrong
    castle. Returns None when the castle isn't in the stored scan, so the caller scans live."""
    if not engine:
        return None
    key = db.name_key(name) if name else None
    for r in sorted(rows, key=lambda r: (r["x"] < SHELTER_X, -r["x"]))[:12]:
        owner, lvl, nm = _tile_castle(engine, r["server"], r["x"], r["y"])
        if uid and str(owner) != str(uid):
            continue                      # tile changed hands — it's someone else now
        if not nm:
            continue                      # a command-centre/trap, not the home castle
        if key and db.name_key(nm) != key:
            continue                      # carries a name, but not this player's — skip it
        db.upsert_castle(uid, r["server"], r["x"], r["y"], lvl)   # remember it: next time is instant
        return r                          # home castle: right owner + carries the player's name
    return None


def best_structure(rows, engine=None, uid=None):
    """Last resort when the castle can't be found: the player's biggest building that is
    still theirs, so an owner at least gets coordinates even when the castle is sheltered."""
    if not engine:
        return None
    best, best_lvl = None, -1
    for r in sorted(rows, key=lambda r: (r["x"] < SHELTER_X, -r["x"]))[:12]:
        owner, lvl, name = _tile_castle(engine, r["server"], r["x"], r["y"])
        if uid and str(owner) != str(uid):
            continue
        if lvl is not None and lvl > best_lvl:
            best_lvl, best = lvl, r
    return best


def find(name, server=None, engine=None):
    """name -> [{name, server, x, y, age_hours}]. Reads the confirmed castle from the DB
    first (instant, no live request); only verifies live when it isn't stored yet."""
    out = []
    for p in db.find_players(name, server):
        # a city covers 2x2 tiles; the map lists the right-hand tile while the game
        # shares the left one, so shift back to match what players see
        c = db.get_castle(p["uid"], server) if server else None
        if c:
            out.append({"name": p["name"], "tag": p["tag"], "server": c["server"],
                        "x": c["x"] - 1, "y": c["y"],
                        "age_hours": (time.time() - c["updated"]) / 3600})
            continue
        rows = db.conn().execute("SELECT * FROM positions WHERE uid = ? ORDER BY x DESC",
                                 (p["uid"],)).fetchall()
        if not rows:
            continue
        row = best_point(rows, engine, p["uid"], p["name"])
        if row is None:
            continue
        out.append({"name": p["name"], "tag": p["tag"], "server": row["server"],
                    "x": row["x"] - 1, "y": row["y"],
                    "age_hours": (time.time() - row["updated"]) / 3600})
    return out


def reply_for(hit):
    """Same shape the game uses when a player shares a location, so it turns into a link."""
    tag = f"[{hit['tag']}]" if hit.get("tag") else ""
    return f"{tag}{hit['name']} [#:{hit['server']} X:{hit['x']} Y:{hit['y']}]"


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "scanall":
        s = db.get_settings()
        lo = int(sys.argv[2]) if len(sys.argv) > 2 else s["min_server"]
        hi = int(sys.argv[3]) if len(sys.argv) > 3 else s["max_server"]
        scan_range(lo, hi)
    elif len(sys.argv) >= 3 and sys.argv[1] == "scan":
        Locator().scan(int(sys.argv[2]),
                       progress=lambda d, t, f: print(f"  {d}/{t} views, {f} cities"))
    elif len(sys.argv) >= 3 and sys.argv[1] == "find":
        srv = int(sys.argv[3]) if len(sys.argv) > 3 else None
        hits = find(sys.argv[2], srv)
        print("\n".join(reply_for(h) for h in hits) or "not found (scan that state first)")
    else:
        print(__doc__)
