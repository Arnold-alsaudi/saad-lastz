"""Starts everything: traffic capture, the bot, and the dashboard (http://127.0.0.1:8765)."""
import threading
import time
import webbrowser

import paths
paths.ensure_seeded()                      # macOS app: copy bundled db/login into the writable home first

import bot
import capture
import dashboard
import db
import killswitch
import locate


def main():
    db.set_setting("enabled", False)       # always start paused; switch on from the dashboard

    def guard():
        # the owner's remote kill switch: forces the bot off whenever the online flag says so
        while True:
            try:
                ok, why = killswitch.allowed()
                if not ok:
                    if db.get_settings().get("enabled"):
                        db.set_setting("enabled", False)
                    bot.set_state("error", f"disabled by owner: {why}")
                    bot.log(f"killswitch: {why}")
            except Exception as e:
                bot.log(f"killswitch check failed: {e}")
            time.sleep(180)
    threading.Thread(target=guard, daemon=True, name="killswitch").start()

    threading.Thread(target=capture.run, daemon=True, name="capture").start()
    bot.Bot().start()

    # NOTE: the background map scanner (mapper) is intentionally OFF. It shared the one game
    # connection with live !loc lookups and throttled/dropped them. Map data now comes from the
    # standalone thorough_scan.py, and each castle is remembered in the DB the first time it's
    # located, so lookups stay instant without a background scanner fighting for the socket.

    def indexer():
        # keeps every state in the allowed range indexed (names -> player ids), gently, in the background
        time.sleep(20)
        while True:
            s = db.get_settings()
            try:
                bot.ENGINE.index_range(s["min_server"], s["max_server"])
            except Exception as e:
                bot.log(f"indexer: {e}")
            time.sleep(600)
    threading.Thread(target=indexer, daemon=True, name="indexer").start()
    threading.Thread(target=dashboard.serve, daemon=True, name="dashboard").start()
    time.sleep(1.5)
    url = f"http://127.0.0.1:{dashboard.PORT}"
    print(f"[*] Dashboard: {url}")
    import os
    if not os.environ.get("LASTZ_NO_BROWSER"):   # the Mac/exe app opens its own window
        webbrowser.open(url)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import os
        import traceback
        import paths
        with open(os.path.join(paths.base_dir(), "crash.log"), "a", encoding="utf-8") as f:
            f.write("\n" + time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            traceback.print_exc(file=f)
        traceback.print_exc()
        try:
            input("\n[crashed — full details saved to crash.log. Press Enter to close]")
        except EOFError:
            pass
