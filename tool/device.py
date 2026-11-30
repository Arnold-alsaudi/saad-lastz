"""BlueStacks control over ADB, screenshots, and Windows OCR."""
import io
import json
import os
import subprocess
import tempfile
import threading
import time

from PIL import Image

import paths
ADB = os.environ.get("ADB_PATH", r"C:\Program Files\BlueStacks_nxt\HD-Adb.exe")
SERIAL = "emulator-5554"
HERE = paths.resource_dir()          # ocr_server.ps1 lives here (bundled in the .exe)
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


def adb(*args, timeout=15):
    return subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, timeout=timeout,
                          creationflags=_NO_WINDOW)


def shell(cmd, timeout=15):
    return adb("shell", cmd, timeout=timeout)


def ensure_connected():
    subprocess.run([ADB, "start-server"], capture_output=True, creationflags=_NO_WINDOW)
    out = subprocess.run([ADB, "devices"], capture_output=True, text=True, creationflags=_NO_WINDOW).stdout
    return SERIAL in out


def screenshot() -> Image.Image:
    last = None
    for attempt in range(4):
        try:
            data = adb("exec-out", "screencap", "-p", timeout=20).stdout
            return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception as e:  # an empty/partial capture now and then; reconnect and retry
            last = e
            ensure_connected()
            time.sleep(1 + attempt)
    raise RuntimeError(f"can't take a screenshot from BlueStacks: {last}")


def tap(x, y, wait=1.2):
    shell(f"input tap {int(x)} {int(y)}")
    time.sleep(wait)


def press(x, y, wait=1.2):
    """A short hold — some full-screen menus (e.g. the back arrow) ignore instant taps.
    Don't use inside scrolling lists: there it counts as a drag."""
    shell(f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} 90")
    time.sleep(wait)


def swipe(x1, y1, x2, y2, ms=400, wait=1.0):
    shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")
    time.sleep(wait)


def key(code, wait=1.0):
    shell(f"input keyevent {code}")
    time.sleep(wait)


def type_text(text):
    """ASCII text into the focused field. Spaces need %s; shell specials are escaped."""
    safe = "".join(ch for ch in text if 32 <= ord(ch) < 127)
    escaped = ""
    for ch in safe:
        if ch == " ":
            escaped += "%s"
        elif ch in "\\'\"`$&|;<>()[]{}*?!#~%":
            escaped += "\\" + ch
        else:
            escaped += ch
    shell(f"input text {escaped}")


def clear_field(n=12):
    shell("input keyevent KEYCODE_MOVE_END")
    shell("input keyevent " + " ".join(["KEYCODE_DEL"] * n))


class OCR:
    """One persistent PowerShell OCR worker (Windows.Media.Ocr)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.proc = None
        self.n = 0  # rotate temp files: the worker can hold the previous one open briefly

    def _start(self):
        self.proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, "ocr_server.ps1")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", creationflags=_NO_WINDOW)
        self.proc.stdout.readline()  # {"ready":true}

    def read(self, image: Image.Image, box=None, scale=1.0):
        """OCR lines with coordinates in full-screen pixels. box=(x1,y1,x2,y2) crops first."""
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start()
            img = image.crop(box) if box else image
            if scale != 1.0:
                img = img.resize((int(img.width * scale), int(img.height * scale)))
            self.n = (self.n + 1) % 8
            path = os.path.join(tempfile.gettempdir(), f"lastz_ocr_{os.getpid()}_{self.n}.png")
            img.save(path)
            self.proc.stdin.write(path + "\n")
            self.proc.stdin.flush()
            res = json.loads(self.proc.stdout.readline() or "{}")
        ox, oy = (box[0], box[1]) if box else (0, 0)
        lines = []
        for ln in res.get("lines", []):
            lines.append({"text": ln["text"],
                          "x": ox + ln["x"] / scale, "y": oy + ln["y"] / scale,
                          "w": ln["w"] / scale, "h": ln["h"] / scale})
        return lines

    def text(self, image, box=None, scale=1.0):
        return "\n".join(l["text"] for l in self.read(image, box, scale))


ocr = OCR()
