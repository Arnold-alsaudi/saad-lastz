"""Saad Last z (loc-bot) for Mac: a small window that watches the Last Z chat and answers
!loc / player lookups automatically. Reuses the macOS automation layer and the game-server
lookups; the heavy loop lives in engine.py."""
import hashlib
import json
import os
import sys
import threading
import time

# the game login + scan database live here; set before importing the lookup stack
CONFIG_DIR = (os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Saad Last z")
              if sys.platform == "win32" else os.path.expanduser("~/Library/Application Support/Saad Last z"))
os.makedirs(CONFIG_DIR, exist_ok=True)
os.environ.setdefault("LASTZ_HOME", CONFIG_DIR)

import webview

import engine
import osapi as macos
import self_update
import net

VERSION = 1  # bumped by the release workflow tag mac-v<N>
CLIENT_ID = "saad-win" if macos.PLATFORM == "win" else "saad-mac"
LICENSE_EVERY = 10 * 60
OFFLINE_GRACE = 48 * 3600


def resource(path):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, path)


class Api:
    """Functions the HTML page calls through window.pywebview.api."""

    def __init__(self):
        self._window = None
        self._js_lock = threading.Lock()
        self._js_pending = {}
        self._js_busy = False
        self._engine = engine.Engine(self._push)
        self._lic = {"status": "active", "message": ""}
        threading.Thread(target=self._license_loop, daemon=True).start()

    # ---- license (owner can disable or lock this copy remotely via license.json)
    def _license_now(self):
        c = self._engine.cfg
        now = time.time()
        remote = net.fetch_license(CLIENT_ID)
        if remote is not None:
            c["lic"] = remote
            c["lic_checked"] = now
            c.save()
        elif now - float(c.get("lic_checked") or 0) > OFFLINE_GRACE:
            return {"status": "offline", "message": "لازم تتصل بالإنترنت عشان التطبيق يتأكد من الترخيص."}
        lic = c.get("lic") or {}
        status = str(lic.get("status") or "active").lower()
        msg = str(lic.get("message") or "")
        if status in ("disabled", "stop", "banned"):
            return {"status": "disabled", "message": msg or "النسخة دي موقوفة. تواصل مع المطوّر."}
        if status == "locked":
            want = str(lic.get("pass_sha256") or "").lower()
            if want and c.get("unlock_hash") == want:
                return {"status": "active", "message": ""}
            return {"status": "locked", "message": msg or "التطبيق مقفول. اكتب الباسورد من المطوّر."}
        return {"status": "active", "message": ""}

    def _license_loop(self):
        while True:
            try:
                self._apply_license(self._license_now())
            except Exception:
                pass
            time.sleep(LICENSE_EVERY)

    def _apply_license(self, lic):
        self._lic = lic
        if lic["status"] != "active" and self._engine.running:
            self._engine.stop()
        self._js("window.onLicense && onLicense(%s)" % json.dumps(lic, ensure_ascii=False))

    def _js(self, code):
        if not self._window:
            return
        key = code.split("(", 1)[0]
        with self._js_lock:
            self._js_pending[key] = code
            if self._js_busy:
                return
            self._js_busy = True
        threading.Thread(target=self._js_flush, daemon=True).start()

    def _js_flush(self):
        while True:
            with self._js_lock:
                if not self._js_pending:
                    self._js_busy = False
                    return
                _, code = self._js_pending.popitem()
            try:
                self._window.evaluate_js(code)
            except Exception:
                pass

    def license(self):
        try:
            self._lic = self._license_now()
        except Exception:
            pass
        if self._lic["status"] != "active" and self._engine.running:
            self._engine.stop()
        return self._lic

    def unlock(self, password):
        lic = self._engine.cfg.get("lic") or {}
        want = str(lic.get("pass_sha256") or "").lower()
        got = hashlib.sha256(str(password).strip().encode("utf-8")).hexdigest()
        if want and got == want:
            self._engine.cfg["unlock_hash"] = got
            self._engine.cfg.save()
            self._apply_license({"status": "active", "message": ""})
            return True
        return False

    def _push(self, state):
        self._js("window.onState && onState(%s)" % json.dumps(state, ensure_ascii=False))

    # ---- state & settings
    def get_all(self):
        c = self._engine.cfg
        keys = ("ai_provider", "claude_key", "gemini_key", "gemini_model",
                "conversation", "prefix", "server_from", "server_to", "interval", "window_id")
        return {
            "version": VERSION,
            "platform": macos.PLATFORM,
            "state": self._engine.snapshot(),
            "config": {k: c[k] for k in keys},
            "data_dir": CONFIG_DIR,
            "has_login": os.path.exists(os.path.join(CONFIG_DIR, "login.bin")),
        }

    def save_config(self, values):
        c = self._engine.cfg
        for k in ("ai_provider", "claude_key", "gemini_key", "gemini_model", "conversation", "prefix"):
            if k in values:
                c[k] = str(values[k]).strip()
        for k in ("server_from", "server_to", "interval", "window_id"):
            if k in values:
                try:
                    c[k] = int(values[k])
                except (TypeError, ValueError):
                    pass
        if not c["prefix"]:
            c["prefix"] = "!"
        c["interval"] = max(1, int(c["interval"] or 3))
        c.save()
        return True

    # ---- windows
    def list_windows(self):
        return [{"id": w["id"], "label": w["label"], "score": w["score"]} for w in macos.list_windows()]

    # ---- run
    def start(self):
        if self._lic.get("status") != "active":
            self._apply_license(self._lic)
            return self._engine.snapshot()
        self._engine.start()
        return self._engine.snapshot()

    def stop(self):
        self._engine.stop()
        return self._engine.snapshot()

    # ---- permissions
    def permissions(self):
        return {"screen": macos.has_screen_recording(), "ax": macos.has_accessibility()}

    def ask_screen(self):
        macos.ask_screen_recording()

    def ask_ax(self):
        macos.ask_accessibility()

    # ---- calibration: capture screenshot + OCR for the developer to tune the Mac UI
    def capture_diag(self):
        e = self._engine
        win = e.resolve_window()
        if not win:
            return "مفيش نافذة لعبة مختارة"
        jpeg = macos.capture_jpeg(win["id"], max_width=1400)
        if not jpeg:
            return "مش قادر يصوّر — راجع إذن تسجيل الشاشة"
        folder = os.path.join(CONFIG_DIR, "calibration")
        os.makedirs(folder, exist_ok=True)
        ts = time.strftime("%H%M%S")
        try:
            with open(os.path.join(folder, "shot_%s.jpg" % ts), "wb") as f:
                f.write(jpeg)
            ocr = macos.ocr(jpeg)
            data = {"window": {k: win.get(k) for k in ("w", "h", "x", "y")},
                    "ocr": [{"text": t, "x": round(x), "y": round(y)} for (t, x, y) in ocr]}
            with open(os.path.join(folder, "ocr_%s.json" % ts), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception as ex:
            return "فشل الحفظ: " + str(ex)
        macos.open_url(folder)
        return "ok:" + str(len(ocr)) + " سطر"

    # ---- map scan (fill the database for a server)
    def scan_server(self, server):
        return self._engine.scan_server(server)

    def scan_stop(self):
        return self._engine.scan_stop()

    # ---- tests & updates
    def test_ai(self):
        e = self._engine
        if not e._key():
            return "حط المفتاح الأول"
        try:
            if e._provider() == "claude":
                import anthropic
                client = anthropic.Anthropic(api_key=e.cfg["claude_key"], timeout=30.0)
                r = client.messages.create(model=e.cfg.get("claude_model") or net.CLAUDE_MODEL, max_tokens=64,
                                           output_config={"effort": "low"},
                                           messages=[{"role": "user", "content": "Reply with the word OK."}])
                return "ok:Claude (%s)" % r.model
            net.pick_flash_model(e.cfg["gemini_key"])
            return "ok:Gemini"
        except Exception as ex:
            return net.short_error(str(getattr(ex, "message", ex)))

    def check_update(self):
        try:
            r = net.newer_release(VERSION, macos.PLATFORM + "-v")
        except Exception:
            r = None
        if not r:
            return None
        self._update = r
        if self._engine.running:
            self._engine.stop()
        asset = self_update.pick_asset(r[2], macos.PLATFORM)
        return {"version": r[0], "url": r[1], "auto": bool(asset and self_update.frozen())}

    def do_update(self):
        r = getattr(self, "_update", None)
        if not r:
            return "مفيش تحديث"
        url = self_update.pick_asset(r[2], macos.PLATFORM)
        if not url or not self_update.frozen():
            macos.open_url(r[1])
            return "open"
        try:
            self_update.install(url, macos.PLATFORM)
        except Exception as e:
            return "فشل التحديث: " + net.short_error(str(e))
        threading.Timer(0.8, lambda: os._exit(0)).start()
        return "ok"

    def open_url(self, url):
        macos.open_url(url)

    # ---- import a data pack from a .zip the owner sends (or the gamebot.db file directly)
    def import_data(self):
        # no file-type filter: on macOS a bad filter can grey out the .zip so nothing is selectable
        try:
            picked = self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False)
        except Exception as e:
            return "فشل فتح النافذة: " + str(e)
        if not picked:
            return "اتلغى"
        path = picked[0] if isinstance(picked, (list, tuple)) else picked

        # stop the bot and release every db/game handle before we overwrite the files
        try:
            self._engine.stop()
        except Exception:
            pass
        t = getattr(self._engine, "_thread", None)
        if t is not None and t.is_alive():
            t.join(timeout=10)
        try:
            import db
            db.close()
        except Exception:
            pass
        self._engine._game = None

        got = []
        try:
            if path.lower().endswith(".zip"):
                import zipfile
                with zipfile.ZipFile(path) as z:
                    members = {os.path.basename(n): n for n in z.namelist() if not n.endswith("/")}
                    for base in ("gamebot.db", "login.bin"):
                        if base in members:
                            with open(os.path.join(CONFIG_DIR, base), "wb") as f:
                                f.write(z.read(members[base]))
                            got.append(base)
            else:
                # they picked a file directly: take gamebot.db (and login.bin if it's beside it)
                import shutil
                base = os.path.basename(path).lower()
                folder = os.path.dirname(path)
                if base == "gamebot.db":
                    shutil.copyfile(path, os.path.join(CONFIG_DIR, "gamebot.db"))
                    got.append("gamebot.db")
                    lb = os.path.join(folder, "login.bin")
                    if os.path.exists(lb):
                        shutil.copyfile(lb, os.path.join(CONFIG_DIR, "login.bin"))
                        got.append("login.bin")
                elif base == "login.bin":
                    shutil.copyfile(path, os.path.join(CONFIG_DIR, "login.bin"))
                    got.append("login.bin")
        except Exception as e:
            return "فشل فك الملف: " + str(e)
        if "gamebot.db" not in got:
            return "اختار ملف data.zip (أو gamebot.db) — الملف ده مفيهوش قاعدة البيانات"
        # wipe any stale WAL/journal so the fresh database is read cleanly
        for ext in ("-wal", "-shm", "-journal"):
            p = os.path.join(CONFIG_DIR, "gamebot.db" + ext)
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        return "ok:" + " + ".join(got)


def main():
    if "--selftest" in sys.argv:
        print("ui:", os.path.exists(resource(os.path.join("ui", "index.html"))))
        print("windows:", len(macos.list_windows()))
        print("screen:", macos.has_screen_recording(), "ax:", macos.has_accessibility())
        print("license:", net.fetch_license(CLIENT_ID))
        print("selftest ok")
        return
    if macos.PLATFORM == "mac" and self_update.frozen():
        if macos.fix_install_location():
            sys.exit(0)
    api = Api()
    if macos.PLATFORM == "mac":
        c = api._engine.cfg
        wipe = int(c.get("perm_version") or 0) != VERSION
        if wipe:
            c["perm_version"] = VERSION
            c.save()
        threading.Timer(1.0, lambda: macos.reset_and_request_permissions(True, wipe)).start()
    win = webview.create_window(
        "Saad Last z", resource(os.path.join("ui", "index.html")), js_api=api,
        width=430, height=780, min_size=(390, 580), background_color="#0c1118", text_select=False)
    api._window = win
    webview.start(debug=False)


if __name__ == "__main__":
    main()
