"""
Capture service: reads the game's server traffic and keeps the players database up to date.
Needs Administrator (Npcap). Run by itself:  python capture.py   (or through start_bot.bat)
"""
import argparse
import threading
import time

import db
from proto import FrameReader, split_records, walk_fields

GAME_PORT = 8505


class Stream:
    """In-order reassembly for one server->client TCP stream."""

    def __init__(self):
        self.next_seq = None
        self.reader = FrameReader()

    def feed(self, seq, payload):
        if self.next_seq is not None:
            if seq + len(payload) <= self.next_seq:
                return []                       # retransmission of data we already have
            if seq < self.next_seq:              # partial overlap
                payload = payload[self.next_seq - seq:]
                seq = self.next_seq
            elif seq > self.next_seq:            # gap: we missed data, start over cleanly
                self.reader = FrameReader()
        self.next_seq = (seq + len(payload)) & 0xFFFFFFFF
        return self.reader.feed(payload)


class Handler:
    def __init__(self):
        self.last_alliance = {}
        self.stats = {"frames": 0, "players": 0, "started": time.time()}

    def handle(self, cmd, body):
        self.stats["frames"] += 1
        fields = list(walk_fields(body))
        if cmd == "get.al.info":
            info = dict(fields)
            self.last_alliance = {"tag": info.get("abbr"), "name": info.get("name"), "id": info.get("uid")}
        elif cmd == "al.rank":
            self._members(fields)
        elif cmd == "get.user.info.multi":
            self._multi(fields)
        elif cmd == "get.new.user.info":
            self._profile(fields)
        else:
            self._any_list(fields)

    # Opening an alliance's Members screen: every member with power (no migration power).
    def _members(self, fields):
        recs = [r for r in split_records(fields) if "name" in r and "uid" in r]
        if not recs:
            return
        tag = self.last_alliance.get("tag")
        server = recs[0].get("curServerId") or recs[0].get("serverId")
        for r in recs:
            db.upsert_player(r["uid"], r["name"], r.get("curServerId") or r.get("serverId"),
                             tag, self.last_alliance.get("name"), r.get("power"))
        db.upsert_alliance(server, tag, self.last_alliance.get("name"), self.last_alliance.get("id"), len(recs))
        self.stats["players"] += len(recs)
        db.add_event("members", {"tag": tag, "server": server, "count": len(recs),
                                 "members": [{"uid": r["uid"], "name": r["name"], "rank": r.get("rank"),
                                              "power": r.get("power")} for r in recs]})

    # Tapping a player: full card including migration power.
    def _multi(self, fields):
        recs = [r for r in split_records(fields) if "name" in r and "uid" in r]
        for r in recs:
            db.upsert_player(r["uid"], r["name"], r.get("currentServer") or r.get("serverId"),
                             r.get("allianceAbbrName"), r.get("allianceName"), r.get("power"), r.get("migratePower"))
        if recs:
            self.stats["players"] += len(recs)
            db.add_event("multi", {"players": [{"uid": r["uid"], "name": r["name"],
                                                "migratePower": r.get("migratePower"), "power": r.get("power"),
                                                "tag": r.get("allianceAbbrName"),
                                                "server": r.get("currentServer") or r.get("serverId")}
                                               for r in recs]})

    def _profile(self, fields):
        info = dict(fields)
        if "name" in info:
            db.add_event("profile", {"name": info.get("name"), "tag": info.get("abbr") or info.get("allianceAbbrName"),
                                     "server": info.get("serverId"), "power": info.get("playerMaxPower"),
                                     "migratePower": info.get("migratePower")})

    # Any other list that carries players (arena, rankings...): remember who they are and where.
    # Their "power" there can mean squad/hero power, so it's never stored from these lists.
    def _any_list(self, fields):
        for r in split_records(fields):
            server = r.get("serverId") or r.get("curServerId") or r.get("currentServer")
            if "uid" in r and "name" in r and server:
                db.upsert_player(r["uid"], r["name"], server, r.get("abbr") or r.get("allianceAbbrName"),
                                 r.get("alName") or r.get("allianceName"), None)


def run(iface=None, port=GAME_PORT, stop_event=None):
    from scapy.all import IP, TCP, Raw, sniff

    handler = Handler()
    streams = {}
    outgoing = {}      # game -> server, only the first bytes of each connection (to grab the login)

    def save_login(conn_key, data):
        import direct
        buf = outgoing.setdefault(conn_key, bytearray())
        if len(buf) > 65536:
            return
        buf.extend(data)
        # only save once the FULL handshake + login packets have arrived (they span several TCP packets)
        if b"loginSessionToken" in buf and direct.has_complete_login(buf):
            try:
                direct.save_login_from_bytes(bytes(buf))
                print("[*] saved a fresh game login for the direct client")
            except Exception as e:
                print(f"[!] couldn't save login: {e}")
            outgoing[conn_key] = bytearray(b"x" * 70000)   # done with this connection

    def on_packet(pkt):
        if not (pkt.haslayer(IP) and pkt.haslayer(TCP) and pkt.haslayer(Raw)):
            return
        tcp = pkt[TCP]
        if tcp.dport == port:
            import sfs
            if tcp.sport not in sfs.OWN_PORTS:           # only the game's own login, never ours
                save_login((pkt[IP].src, tcp.sport), bytes(pkt[Raw].load))
            return
        if tcp.dport in __import__("sfs").OWN_PORTS:
            return                                        # replies to our direct client
        key = (pkt[IP].src, tcp.sport, pkt[IP].dst, tcp.dport)
        stream = streams.setdefault(key, Stream())
        for cmd, body in stream.feed(tcp.seq, bytes(pkt[Raw].load)):
            try:
                handler.handle(cmd, body)
            except Exception as e:  # one bad frame must never stop the service
                print(f"[!] {cmd}: {e}")

    def heartbeat():
        while not (stop_event and stop_event.is_set()):
            db.set_setting("capture_status", {"ts": time.time(), **handler.stats})
            time.sleep(2)

    threading.Thread(target=heartbeat, daemon=True).start()
    print(f"[*] Capturing tcp src port {port} — players go into {db.DB_PATH}")
    sniff(iface=iface, filter=f"tcp port {port}", prn=on_packet, store=False,
          stop_filter=lambda _: bool(stop_event and stop_event.is_set()))


def replay(path):
    """Feeds a recorded s2c.bin through the same pipeline (for testing without Admin)."""
    handler = Handler()
    reader = FrameReader()
    data = open(path, "rb").read()
    for cmd, body in reader.feed(data):
        handler.handle(cmd, body)
    return handler.stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface")
    ap.add_argument("--port", type=int, default=GAME_PORT)
    ap.add_argument("--replay", help="test with a recorded s2c.bin instead of live capture")
    a = ap.parse_args()
    if a.replay:
        print(replay(a.replay), db.counts())
    else:
        run(a.iface, a.port)
