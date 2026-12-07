"""The laptop's own "My Claude usage" page (agent 3.1+).

Each run asks the server for this laptop's private link and keeps a
"My Claude usage" shortcut to it in the agent folder and on the desktop, so
the person can open their own numbers without anyone sending them a link.

    state/device_secret   random secret made on the first run; the server
                          keeps only its hash and asks for it every time,
                          so the shared token alone can't fetch this link
    state/my_link.json    the link and the shortcut files made for it

If the admin turns the link off, the shortcuts this module made are removed.
Nothing here ever stops usage from being shipped.

    python agent/shipper.py --my-usage    # open the page in the browser
"""

import json
import os
import re
import secrets
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STATE_DIR = os.path.join(ROOT, "state")
SECRET = os.path.join(STATE_DIR, "device_secret")
LINK = os.path.join(STATE_DIR, "my_link.json")
NAME = "My Claude usage"


def secret():
    """This laptop's own key (made once, kept in state/device_secret)."""
    return _secret()


def _secret():
    try:
        with open(SECRET, encoding="utf-8") as fh:
            s = fh.read().strip()
        if len(s) >= 32:
            return s
    except OSError:
        pass
    os.makedirs(STATE_DIR, exist_ok=True)
    s = secrets.token_urlsafe(32)
    with open(SECRET, "w", encoding="utf-8") as fh:
        fh.write(s)
    try:
        os.chmod(SECRET, 0o600)
    except OSError:
        pass
    return s


def _load():
    try:
        with open(LINK, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = LINK + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
    os.replace(tmp, LINK)


def desktop_dir():
    home = os.path.expanduser("~")
    for d in (os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "Desktop")):
        if os.path.isdir(d):
            return d
    return None


def _shortcut(folder, url):
    """(path, contents) of a shortcut file for this system."""
    if sys.platform == "win32":
        return os.path.join(folder, NAME + ".url"), "[InternetShortcut]\r\nURL=%s\r\n" % url
    if sys.platform == "darwin":
        return os.path.join(folder, NAME + ".webloc"), (
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict><key>URL</key>'
            '<string>%s</string></dict></plist>\n' % url)
    return os.path.join(folder, "my-claude-usage.desktop"), (
        "[Desktop Entry]\nVersion=1.0\nType=Link\nName=%s\nIcon=web-browser\nURL=%s\n" % (NAME, url))


def _write_shortcuts(url):
    made = []
    for folder in (ROOT, desktop_dir()):
        if not folder:
            continue
        path, text = _shortcut(folder, url)
        try:
            old = open(path, encoding="utf-8").read() if os.path.exists(path) else None
            if old != text:
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                if path.endswith(".desktop"):
                    os.chmod(path, 0o755)
            made.append(path)
        except OSError:
            continue
    return made


def _remove(paths):
    for p in paths or []:
        try:
            if os.path.basename(p) in (NAME + ".url", NAME + ".webloc", "my-claude-usage.desktop") and os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


def refresh(server, token, device_id, notify=None, timeout=20):
    """Fetch the link, keep the shortcuts in step. Returns a short status."""
    st = _load()
    try:
        body = json.dumps({"device_id": device_id, "device_secret": _secret()}).encode("utf-8")
        req = urllib.request.Request(server.rstrip("/") + "/ingest/my-link", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Api-Key": token or ""})
        import tls
        with tls.urlopen(req, timeout=timeout) as r:
            out = json.loads(r.read().decode("utf-8") or "{}")
    except Exception as exc:                       # offline, old server, refused: keep what we have
        st.update(error=str(exc)[:200], checked_at=time.time())
        _save(st)
        return "my page: not updated (%s)" % str(exc)[:80]
    if out.get("off") or not out.get("path"):
        _remove(st.get("shortcuts"))
        _save({"url": None, "off": True, "checked_at": time.time()})
        return "my page: turned off by the admin"
    if not re.fullmatch(r"/me/[A-Za-z0-9_-]{16,128}", str(out["path"])):
        # a shortcut only ever points at this monitor's own private page
        return "my page: refused an unexpected link"
    url = server.rstrip("/") + out["path"]
    made = _write_shortcuts(url)
    first = not st.get("url")
    _save({"url": url, "shortcuts": made, "checked_at": time.time()})
    if first and notify:
        notify("Your Claude usage page is ready",
               "Open \"%s\" on your desktop (or in the agent folder) to see this laptop's usage." % NAME)
    return "my page: %s" % ("ready - shortcut \"%s\"" % NAME if made else url)


def url():
    return _load().get("url")
