"""
Last Z wire format (port 8505).

Frame:  flag(1) + length(2, big-endian) + body
        flag 0x80 = plain body, 0xa0 = zlib-compressed body
Body:   TLV fields â€” uint16 name length, name, type byte, value
        0x04 int32 آ· 0x05 int64 آ· 0x08 uint16-length string
        The command name sits at the end:  00 01 'c' 08 00 <len> <name>
"""
import re
import struct
import zlib

_CMD = re.compile(rb"\x00\x01c\x08\x00([\x01-\x40])")


def walk_fields(b: bytes):
    """Yields (name, value) for every readable field, re-syncing past anything it doesn't know."""
    i, n = 0, len(b)
    while i < n - 3:
        ln = (b[i] << 8) | b[i + 1]
        if 2 <= ln <= 40 and i + 2 + ln + 1 <= n:
            name = b[i + 2:i + 2 + ln]
            if all(32 <= c < 127 for c in name):
                t = b[i + 2 + ln]
                j = i + 3 + ln
                if t == 0x04 and j + 4 <= n:
                    yield name.decode(), struct.unpack_from(">i", b, j)[0]; i = j + 4; continue
                if t == 0x05 and j + 8 <= n:
                    yield name.decode(), struct.unpack_from(">q", b, j)[0]; i = j + 8; continue
                if t == 0x08 and j + 2 <= n:
                    sl = (b[j] << 8) | b[j + 1]
                    if j + 2 + sl <= n and sl < 256:
                        yield name.decode(), b[j + 2:j + 2 + sl].decode("utf-8", "replace")
                        i = j + 2 + sl; continue
        i += 1


def command_of(body: bytes):
    """The last command name in a frame body (requests and responses both end with it)."""
    name = None
    for m in _CMD.finditer(body):
        ln = m.group(1)[0]
        cmd = body[m.end():m.end() + ln]
        if len(cmd) == ln and all(32 <= c < 127 for c in cmd):
            name = cmd.decode()
    return name


def split_records(fields, start_key=None):
    """
    Splits a flat field list into records: a new record starts whenever a key repeats
    (or, if given, whenever start_key appears).
    """
    records, cur = [], {}
    for k, v in fields:
        if (start_key and k == start_key and cur) or (not start_key and k in cur):
            records.append(cur)
            cur = {}
        cur[k] = v
    if cur:
        records.append(cur)
    return records


class FrameReader:
    """Feeds raw TCP payload bytes from one direction of one connection; yields (command, body)."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes):
        self.buf.extend(data)
        out = []
        while len(self.buf) >= 3:
            flag = self.buf[0]
            if flag not in (0x80, 0xa0):
                # lost sync (a dropped packet): skip ahead to the next plausible header
                nxt = next((k for k in range(1, len(self.buf)) if self.buf[k] in (0x80, 0xa0)), None)
                if nxt is None:
                    self.buf.clear()
                    break
                del self.buf[:nxt]
                continue
            ln = (self.buf[1] << 8) | self.buf[2]
            if len(self.buf) < 3 + ln:
                break
            body = bytes(self.buf[3:3 + ln])
            del self.buf[:3 + ln]
            if flag == 0xa0:
                try:
                    body = zlib.decompress(body)
                except zlib.error:
                    continue
            out.append((command_of(body), body))
        if len(self.buf) > 4 * 1024 * 1024:  # never grow without bound
            self.buf.clear()
        return out
