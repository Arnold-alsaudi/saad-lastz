"""Where the tool keeps its files, as a script, a built .exe, or the macOS app."""
import os
import shutil
import sys

# data the macOS app seeds into the writable home on first run
SEED_FILES = ("gamebot.db", "login.bin", "killswitch_url.txt", "client_id.txt")


def base_dir():
    home = os.environ.get("LASTZ_HOME")
    if home:
        os.makedirs(home, exist_ok=True)
        return home
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def ensure_seeded():
    home = os.environ.get("LASTZ_HOME")
    if not home:
        return
    os.makedirs(home, exist_ok=True)
    res = resource_dir()
    for fn in SEED_FILES:
        dst = os.path.join(home, fn)
        src = os.path.join(res, fn)
        if not os.path.exists(dst) and os.path.exists(src):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass
