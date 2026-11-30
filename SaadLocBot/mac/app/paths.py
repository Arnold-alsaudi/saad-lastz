"""Where the tool keeps its files, working the same as a script, a built .exe, or the macOS app."""
import os
import shutil
import sys

# data the macOS app ships read-only and seeds into the writable home on first run.
# login.bin is NOT shipped (it's the owner's game session) â€” the client drops it in manually.
SEED_FILES = ("gamebot.db", "killswitch_url.txt", "client_id.txt")


def base_dir():
    """Folder for writable data (database, login, killswitch, crash log).

    - LASTZ_HOME (the macOS app sets this to ~/Library/Application Support/Saad Last z)
    - next to the .exe when built on Windows
    - otherwise the source folder
    """
    home = os.environ.get("LASTZ_HOME")
    if home:
        os.makedirs(home, exist_ok=True)
        return home
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def resource_dir():
    """Folder for bundled read-only files (ocr_server.ps1, seed data).
    PyInstaller unpacks them to _MEIPASS; as a script it's the source folder."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def ensure_seeded():
    """When LASTZ_HOME is set (the macOS app), copy the bundled seed data into the writable
    home on first run so the tool has its database and login to start from. Never overwrites."""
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
