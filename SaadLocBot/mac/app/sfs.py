"""
Minimal SmartFoxServer 2X binary protocol (what Last Z speaks on port 8505).

Packet: header(1) + size(2, or 4 if header & 0x08) + body
        header 0x80 = binary; |0x20 = zlib-compressed body
Body:   an SFSObject {c: controller, a: action, p: params}
        handshake c=0 a=0 آ· login c=0 a=1 آ· extension request c=1 a=13 p={c:cmd, r:-1, p:{...}}
"""
import hashlib
import hmac
import socket
import struct
import threading
import time
import zlib

try:
    import zstandard as _zstd
    _zdctx = _zstd.ZstdDecompressor()
except Exception:                      # zstandard not available -> v1 packets can't be read
    _zstd = None
    _zdctx = None

# --- "v1" compression (ApsZstdV1): obfuscated zstd the game switched to in late 2026 ---
# Frame = 8-byte header/nonce + zstd frame whose first 128 bytes are XOR'd with a keystream.
# keystream block i = HMAC-SHA256(key, frame[0:4] + frame[4:8] + be32(i)); XOR min(128, len-8)
# bytes from offset 8; then the zstd magic is written at [4:8] and the zstd frame is [4:].
_V1_MAGIC = b"\xb8\x97\x08\xfb"
_V1_KEY = b"+PjMAHtF1GMfuWlXKRb6lZs6d59T9gx5UJyoXrAzSbQ="     # the base64 string itself, as UTF-8
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _decompress_v1(frame: bytes) -> bytes:
    if _zdctx is None:
        raise RuntimeError("zstandard is required to read v1-compressed packets")
    count = len(frame)
    buf = bytearray(frame)
    n0, n1 = frame[0:4], frame[4:8]
    xorlen = min(128, count - 8)
    pos, blk, done = 8, 0, 0
    while done < xorlen:
        ks = hmac.new(_V1_KEY, n0 + n1 + struct.pack(">I", blk), hashlib.sha256).digest()
        take = min(32, xorlen - done)
        for j in range(take):
            buf[pos + j] ^= ks[j]
        pos += 32
        done += take
        blk += 1
    buf[4:8] = _ZSTD_MAGIC
    zf = bytes(buf[4:count])
    try:
        return _zdctx.decompress(zf)
    except Exception:
        import io
        return _zdctx.stream_reader(io.BytesIO(zf)).read()


def _decompress(body: bytes) -> bytes:
    """Compressed packet body -> plain SFSObject bytes (handles both zlib and the new v1)."""
    if body[:4] == _V1_MAGIC:
        return _decompress_v1(body)
    return zlib.decompress(body)


NULL, BOOL, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, STRING = 0, 1, 2, 3, 4, 5, 6, 7, 8
BOOL_A, BYTE_A, SHORT_A, INT_A, LONG_A, FLOAT_A, DOUBLE_A, STRING_A, ARRAY, OBJECT = range(9, 19)


class Reader:
    def __init__(self, b):
        self.b, self.i = b, 0

    def take(self, n):
        v = self.b[self.i:self.i + n]
        if len(v) < n:
            raise ValueError("truncated")
        self.i += n
        return v

    def u16(self):
        return struct.unpack(">H", self.take(2))[0]

    def string(self):
        return self.take(self.u16()).decode("utf-8", "replace")

    def value(self):
        t = self.take(1)[0]
        if t == NULL: return None
        if t == BOOL: return self.take(1)[0] != 0
        if t == BYTE: return struct.unpack(">b", self.take(1))[0]
        if t == SHORT: return struct.unpack(">h", self.take(2))[0]
        if t == INT: return struct.unpack(">i", self.take(4))[0]
        if t == LONG: return struct.unpack(">q", self.take(8))[0]
        if t == FLOAT: return struct.unpack(">f", self.take(4))[0]
        if t == DOUBLE: return struct.unpack(">d", self.take(8))[0]
        if t == STRING: return self.string()
        if t == BOOL_A: return [self.take(1)[0] != 0 for _ in range(self.u16())]
        if t == BYTE_A:
            n = struct.unpack(">i", self.take(4))[0]
            return bytes(self.take(n))
        if t == SHORT_A: return [struct.unpack(">h", self.take(2))[0] for _ in range(self.u16())]
        if t == INT_A: return [struct.unpack(">i", self.take(4))[0] for _ in range(self.u16())]
        if t == LONG_A: return [struct.unpack(">q", self.take(8))[0] for _ in range(self.u16())]
        if t == FLOAT_A: return [struct.unpack(">f", self.take(4))[0] for _ in range(self.u16())]
        if t == DOUBLE_A: return [struct.unpack(">d", self.take(8))[0] for _ in range(self.u16())]
        if t == STRING_A: return [self.string() for _ in range(self.u16())]
        if t == ARRAY: return [self.value() for _ in range(self.u16())]
        if t == OBJECT:
            obj = {}
            for _ in range(self.u16()):
                k = self.string()
                obj[k] = self.value()
            return obj
        raise ValueError(f"unknown type {t} at {self.i - 1}")


def decode(body: bytes):
    return Reader(body).value()


class Long(int):
    """Marks an int that must be sent as a 64-bit LONG."""


class Byte(int):
    pass


class StrArray(list):
    """Sent as UTF_STRING_ARRAY (what the game uses for uid lists)."""


class Short(int):
    pass


def _enc(v):
    if v is None: return bytes([NULL])
    if isinstance(v, bool): return bytes([BOOL, 1 if v else 0])
    if isinstance(v, Byte): return bytes([BYTE]) + struct.pack(">b", v)
    if isinstance(v, Short): return bytes([SHORT]) + struct.pack(">h", v)
    if isinstance(v, Long): return bytes([LONG]) + struct.pack(">q", v)
    if isinstance(v, int): return bytes([INT]) + struct.pack(">i", v)
    if isinstance(v, float): return bytes([DOUBLE]) + struct.pack(">d", v)
    if isinstance(v, str):
        b = v.encode("utf-8")
        return bytes([STRING]) + struct.pack(">H", len(b)) + b
    if isinstance(v, (bytes, bytearray)): return bytes([BYTE_A]) + struct.pack(">i", len(v)) + bytes(v)
    if isinstance(v, StrArray):
        out = bytes([STRING_A]) + struct.pack(">H", len(v))
        for s in v:
            b = s.encode("utf-8")
            out += struct.pack(">H", len(b)) + b
        return out
    if isinstance(v, list): return bytes([ARRAY]) + struct.pack(">H", len(v)) + b"".join(_enc(x) for x in v)
    if isinstance(v, dict):
        out = bytes([OBJECT]) + struct.pack(">H", len(v))
        for k, x in v.items():
            kb = k.encode()
            out += struct.pack(">H", len(kb)) + kb + _enc(x)
        return out
    raise TypeError(type(v))


def encode(obj) -> bytes:
    return _enc(obj)


def packet(obj) -> bytes:
    body = encode(obj)
    if len(body) > 0xFFFF:
        return bytes([0x88]) + struct.pack(">I", len(body)) + body
    return bytes([0x80]) + struct.pack(">H", len(body)) + body


def extension(cmd, params):
    return {"c": Byte(1), "a": Short(13), "p": {"c": cmd, "r": -1, "p": params}}


OWN_PORTS = set()      # local ports of our own connections (so the sniffer can ignore them)


class Client:
    """Blocking SFS2X client; responses are routed by command name."""

    def __init__(self, host, port=8505, timeout=15):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(None)
        OWN_PORTS.add(self.sock.getsockname()[1])
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.waiters = {}
        self.collectors = []          # [(cmd, wanted_ids, out_dict, event)] for batched requests
        self.inbox = []
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._pinger, daemon=True).start()

    def send_raw(self, data: bytes):
        with self.lock:
            self.sock.sendall(data)

    def send(self, obj):
        self.send_raw(packet(obj))

    def _reader(self):
        try:
            while True:
                try:
                    chunk = self.sock.recv(65536)
                except OSError:
                    break                     # connection closed or reset â€” just mark it dead
                if not chunk:
                    break
                self.buf.extend(chunk)
                while len(self.buf) >= 3:
                    h = self.buf[0]
                    if h & 0x08:
                        if len(self.buf) < 5: break
                        n, off = struct.unpack(">I", self.buf[1:5])[0], 5
                    else:
                        n, off = struct.unpack(">H", self.buf[1:3])[0], 3
                    if len(self.buf) < off + n: break
                    body = bytes(self.buf[off:off + n])
                    del self.buf[:off + n]
                    if h & 0x20:
                        body = _decompress(body)
                    try:
                        msg = decode(body)
                    except Exception as e:
                        msg = {"_decode_error": str(e)}
                    self._dispatch(msg)
        finally:
            self.alive = False
            for ev in list(self.waiters.values()):
                ev[0].set()

    def _dispatch(self, msg):
        p = msg.get("p") if isinstance(msg, dict) else None
        key = None
        if isinstance(p, dict) and isinstance(p.get("c"), str):
            key = p["c"]
        elif isinstance(msg, dict):
            key = f"sys:{msg.get('a')}"
        self.inbox.append((time.time(), key, msg))
        del self.inbox[:-500]
        if self.collectors:
            payload = msg.get("p", {}).get("p") if isinstance(msg, dict) else None
            rid = payload.get("_id") if isinstance(payload, dict) else None
            for cmd, wanted, out, ev in self.collectors:
                if key == cmd and rid in wanted and rid not in out:
                    out[rid] = payload
                    if len(out) == len(wanted):
                        ev.set()
        w = self.waiters.get(key)
        if w:
            w[1].append(msg)
            w[0].set()

    def request(self, key, obj=None, timeout=10):
        ev = (threading.Event(), [])
        self.waiters[key] = ev
        if obj is not None:
            self.send(obj)
        ev[0].wait(timeout)
        self.waiters.pop(key, None)
        return ev[1][0] if ev[1] else None

    def collect(self, cmd, wanted_ids, send, timeout=20):
        """Registers a collector, runs `send()`, and waits for a reply per id."""
        out, ev = {}, threading.Event()
        entry = (cmd, set(wanted_ids), out, ev)
        self.collectors.append(entry)
        try:
            send()
            ev.wait(timeout)
        finally:
            self.collectors.remove(entry)
        return out

    def _pinger(self):
        while self.alive:
            time.sleep(15)
            try:
                self.send({"c": Byte(0), "a": Short(29), "p": {}})
            except OSError:
                break

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
