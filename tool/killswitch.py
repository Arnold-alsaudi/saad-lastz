"""
Remote license / kill switch.

The tool checks a small file you control online and obeys it within a few minutes — no access
to the client's machine needed. Two formats are supported:

1) A per-client license.json (recommended), same shape used across the apps:

   {
     "clients": {
       "saad-mac": { "status": "active", "message": "" },
       "client2":  { "status": "disabled", "message": "Renew your subscription" }
     }
   }

   This copy identifies itself by its client id (LASTZ_CLIENT env, else client_id.txt next to the
   data, else "saad-mac"). status == "active" runs; anything else stops with the message shown.
   A client id that isn't listed yet is allowed, so a fresh install works until you add/stop it.

2) A plain text file that just says `on` or `off` (the older, single-switch format) still works.

Set the URL once on the first line of killswitch_url.txt (or the LICENSE_URL / KILL_URL env),
pointing at the *raw* file in your repo, e.g.
    https://raw.githubusercontent.com/<you>/<repo>/main/license.json

Safety: an explicit stop takes effect fast; if the file can't be reached the tool keeps running
only for a grace period since the last confirmed "allowed", then stops on its own.
"""
import json
import os
import time
import urllib.request

import paths

HERE = paths.base_dir()
URL_FILE = os.path.join(HERE, "killswitch_url.txt")
CLIENT_FILE = os.path.join(HERE, "client_id.txt")
STATE_FILE = os.path.join(HERE, "killswitch_state.json")

GRACE = 2 * 24 * 3600          # keep running at most this long with no confirmed "allowed"
TIMEOUT = 8
DEFAULT_CLIENT = "saad-mac"

ON_WORDS = ("on", "run", "enable", "enabled", "ok", "yes", "1", "true", "live", "active")
OFF_WORDS = ("off", "stop", "disable", "disabled", "kill", "no", "0", "false", "halt", "banned", "expired")


def _url():
    for env in ("LICENSE_URL", "KILL_URL"):
        v = os.environ.get(env, "").strip()
        if v:
            return v
    try:
        with open(URL_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
    except OSError:
        pass
    return ""


def _client_id():
    v = os.environ.get("LASTZ_CLIENT", "").strip()
    if v:
        return v
    try:
        with open(CLIENT_FILE, encoding="utf-8") as f:
            line = f.readline().strip()
            if line:
                return line
    except OSError:
        pass
    return DEFAULT_CLIENT


def _load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(st):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
    except OSError:
        pass


def _verdict_from_body(body):
    """(ok, reason) or None when the file is reachable but says nothing we understand."""
    text = body.strip()

    # license.json (per-client)
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("clients"), dict):
        cid = _client_id()
        entry = data["clients"].get(cid)
        if entry is None:
            return True, f"client '{cid}' not listed — allowed"
        status = str(entry.get("status", "")).strip().lower()
        msg = (entry.get("message") or "").strip()
        if status in ON_WORDS or status == "active":
            return True, "allowed by owner"
        return False, msg or f"disabled by owner (status: {status or 'unknown'})"

    # plain on/off
    tokens = text.lower().replace("\n", " ").replace(",", " ").split()
    if any(w in tokens for w in OFF_WORDS):
        return False, "disabled by owner"
    if any(w in tokens for w in ON_WORDS):
        return True, "allowed by owner"
    return None


def allowed():
    """(ok, reason). ok is False when the owner has disabled this copy."""
    url = _url()
    if not url:
        return True, "no license configured"

    st = _load_state()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "tool", "Cache-Control": "no-cache"})
        body = urllib.request.urlopen(req, timeout=TIMEOUT).read().decode("utf-8", "ignore")
    except Exception as e:
        last = st.get("last_ok", 0)
        if time.time() - last > GRACE:
            return False, f"owner unreachable for over {GRACE // 3600}h — stopping"
        return True, f"owner unreachable, running on grace ({e.__class__.__name__})"

    verdict = _verdict_from_body(body)
    if verdict is None:
        last = st.get("last_ok", 0)
        if time.time() - last > GRACE:
            return False, "license file unclear and grace expired — stopping"
        return True, "license file unclear, running on grace"

    ok, reason = verdict
    if ok:
        st["last_ok"] = time.time()
        _save_state(st)
    return ok, reason


if __name__ == "__main__":
    ok, why = allowed()
    print(("ALLOWED" if ok else "BLOCKED"), "-", why)
