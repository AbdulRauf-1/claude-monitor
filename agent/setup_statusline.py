r"""Point Claude Code's status line (and a Stop hook) at agent/statusline.py, or undo that.

    python agent/setup_statusline.py install
    python agent/setup_statusline.py uninstall

Edits ~/.claude/settings.json in place, keeping every other setting. A
status line the user already had is saved to config.json as
`chain_statusline` and still runs (statusline.py calls it), and uninstall
puts it back.

The Stop hook records which account is signed in after every reply. It is
what makes account switches precise in the Claude desktop app, which runs
hooks but not the status line. Other hooks are left untouched.

Used by both installers.
"""

import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SETTINGS = os.path.expanduser("~/.claude/settings.json")
CONFIG = os.path.join(ROOT, "config.json")
MARK = "statusline.py"
# (3.3.18) ours = statusline.py inside an "agent" folder (every install of ours), not a person's own statusline.py
OURS = re.compile(r"[\\/]agent[\\/]statusline\.py", re.I)


def _ours_cmd(cmd):
    return bool(cmd) and bool(OURS.search(cmd))


def _load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    return json.loads(text) if text.strip() else {}


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def our_command(*extra):
    py = sys.executable.replace("\\", "/")
    script = os.path.join(HERE, "statusline.py").replace("\\", "/")
    return " ".join(['"%s" "%s"' % (py, script)] + list(extra))


def _is_ours(entry):
    return any(_ours_cmd(h.get("command") or "") for h in (entry or {}).get("hooks", []))


def _set_hook(settings, on):
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
    stop = [e for e in (hooks.get("Stop") or []) if not _is_ours(e)]
    if on:
        stop.append({"hooks": [{"type": "command", "command": our_command("--hook")}]})
    if stop:
        hooks["Stop"] = stop
    else:
        hooks.pop("Stop", None)
    if hooks:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)


def install():
    try:
        settings = _load(SETTINGS)
    except ValueError:
        print("~/.claude/settings.json is not valid JSON - left it alone. "
              "Limit capture is not set up.", file=sys.stderr)
        return 1
    cfg = _load(CONFIG)
    current = settings.get("statusLine") or {}
    cmd = current.get("command") if isinstance(current, dict) else None
    if cmd and not _ours_cmd(cmd):
        cfg["chain_statusline"] = cmd
        _save(CONFIG, cfg)
        print("Kept your existing status line; it still shows, with limits recorded alongside.")
    settings["statusLine"] = {"type": "command", "command": our_command()}
    _set_hook(settings, True)
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    _save(SETTINGS, settings)
    print("Limit capture: status line set in %s" % SETTINGS)
    return 0


def uninstall():
    try:
        settings = _load(SETTINGS)
    except ValueError:
        return 0
    cur = settings.get("statusLine") or {}
    if isinstance(cur, dict) and _ours_cmd(cur.get("command") or ""):
        cfg = _load(CONFIG)
        prev = cfg.pop("chain_statusline", None)
        if prev:
            settings["statusLine"] = {"type": "command", "command": prev}
            _save(CONFIG, cfg)
        else:
            settings.pop("statusLine", None)
    _set_hook(settings, False)
    _save(SETTINGS, settings)
    print("Limit capture removed from %s" % SETTINGS)
    return 0


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "install":
        sys.exit(install())
    if action == "uninstall":
        sys.exit(uninstall())
    print(__doc__)
    sys.exit(2)
