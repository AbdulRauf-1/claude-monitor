r"""Build and publish a new agent version.

    python release.py --build-only                       # build dist/claude-usage-agent.zip, publish nothing
    python release.py --bump patch --notes "Fix X"       # 3.0.0 -> 3.0.1, build, sign, publish
    python release.py --bump minor --notes "..."         # 3.0.x -> 3.1.0
    python release.py --version 3.2.0 --notes "..."
    python release.py --bump patch --to-dir /some/dir    # publish into that folder
    python release.py --show-public-key                  # the public half of your release key, for agent/signing.py

What it does:
1. sets agent/version.py to the new version;
2. copies agent/*.py and server/pricing.py into dist/claude-usage-agent/;
3. builds dist/claude-usage-agent.zip (never includes state/ or __pycache__);
4. signs it with your release key (see below) and writes dist/manifest.json:
   version, SHA-256, size, date, notes, signature;
5. unless --build-only: copies the zip and the manifest into the release
   folder - --to-dir, or the server's CUM_RELEASE_DIR (default: agent-release/
   next to the database, see server/app.py). Agents check the server every
   15 minutes and install a newer signed version by themselves.

The package includes dist/claude-usage-agent/config.json (your server's
address and ingest token): copy config.example.json there and fill it in
before building a package for your laptops. Never publish that file.

Release key: agents install only packages signed with the private key at
%USERPROFILE%/.claude-usage-monitor/release-key.pem (or CUM_RELEASE_KEY),
whose public half must be in agent/signing.py. --build-only signs when it can
and builds an unsigned package otherwise; publishing always needs the key.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
PKG = os.path.join(DIST, "claude-usage-agent")
ZIP = os.path.join(DIST, "claude-usage-agent.zip")
MANIFEST = os.path.join(DIST, "manifest.json")
VERSION_FILE = os.path.join(ROOT, "agent", "version.py")


def current_version():
    m = re.search(r'VERSION\s*=\s*"([0-9.]+)"', open(VERSION_FILE, encoding="utf-8").read())
    return m.group(1)


def bumped(v, part):
    major, minor, patch = (int(x) for x in v.split("."))
    if part == "major":
        return "%d.0.0" % (major + 1)
    if part == "minor":
        return "%d.%d.0" % (major, minor + 1)
    return "%d.%d.%d" % (major, minor, patch + 1)


def set_version(v):
    s = open(VERSION_FILE, encoding="utf-8").read()
    s = re.sub(r'VERSION\s*=\s*"[0-9.]+"', 'VERSION = "%s"' % v, s)
    open(VERSION_FILE, "w", encoding="utf-8", newline="\n").write(s)


def sync_package():
    """Copy the current agent code into the package folder."""
    os.makedirs(os.path.join(PKG, "agent"), exist_ok=True)
    os.makedirs(os.path.join(PKG, "server"), exist_ok=True)
    for f in os.listdir(os.path.join(ROOT, "agent")):
        if f.endswith(".py"):
            shutil.copyfile(os.path.join(ROOT, "agent", f), os.path.join(PKG, "agent", f))
    shutil.copyfile(os.path.join(ROOT, "server", "pricing.py"), os.path.join(PKG, "server", "pricing.py"))


def build_zip():
    if os.path.exists(ZIP):
        os.remove(ZIP)
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(PKG):
            dirs[:] = sorted(d for d in dirs if d not in ("state", "__pycache__", "logs"))
            for f in sorted(files):
                p = os.path.join(root, f)
                arc = os.path.relpath(p, DIST).replace(os.sep, "/")
                info = zipfile.ZipInfo.from_file(p, arc)
                info.compress_type, info.create_system = zipfile.ZIP_DEFLATED, 3
                mode = 0o755 if f.endswith(".sh") else (0o600 if f == "config.json" else 0o644)
                info.external_attr = (0o100000 | mode) << 16
                with open(p, "rb") as fh:
                    z.writestr(info, fh.read())
    data = open(ZIP, "rb").read()
    return hashlib.sha256(data).hexdigest(), len(data)


def check_package():
    """Refuse to publish a package that can't run: compile every agent file."""
    for f in os.listdir(os.path.join(PKG, "agent")):
        if f.endswith(".py"):
            subprocess.run([sys.executable, "-W", "error", "-m", "py_compile", os.path.join(PKG, "agent", f)],
                           check=True)
    with zipfile.ZipFile(ZIP) as z:
        names = z.namelist()
    bad = [n for n in names if "/state/" in n or "__pycache__" in n]
    if bad:
        raise SystemExit("package contains files it must not: %s" % bad[:5])
    for need in ("claude-usage-agent/agent/version.py", "claude-usage-agent/agent/updater.py",
                 "claude-usage-agent/config.json", "claude-usage-agent/Update.cmd"):
        if need not in names:
            raise SystemExit("package is missing %s (for config.json: copy config.example.json there and fill it in)" % need)


# The private release key: on the admin's own computer only, never on the server
# (agents install only packages signed with it - agent/signing.py holds its public half).
RELEASE_KEY = os.environ.get("CUM_RELEASE_KEY") or os.path.join(os.path.expanduser("~"), ".claude-usage-monitor",
                                                                  "release-key.pem")


def _signing():
    sys.path.insert(0, os.path.join(ROOT, "agent"))
    import signing
    return signing


def sign_zip(required=True):
    """The package's signature (base64), checked against the agent's own copy of
    the public key before anything is published. None for an unsigned build
    (--build-only without a key)."""
    import base64
    signing = _signing()
    if not os.path.exists(RELEASE_KEY):
        if required:
            raise SystemExit("NOT released: the release key %s is missing (agents only install signed packages)" % RELEASE_KEY)
        return None
    if not signing.configured():
        if required:
            raise SystemExit("NOT released: agent/signing.py has no public key yet - "
                             "run `python release.py --show-public-key` and paste its output there")
        return None
    raw = subprocess.run(["openssl", "dgst", "-sha256", "-sign", RELEASE_KEY, ZIP], capture_output=True, check=True).stdout
    sig = base64.b64encode(raw).decode("ascii")
    with open(ZIP, "rb") as fh:
        if not signing.verify(fh.read(), sig):
            if not required:
                print("note    : the release key doesn't match agent/signing.py - built unsigned", file=sys.stderr)
                return None
            raise SystemExit("NOT released: the release key doesn't match the public key in agent/signing.py")
    return sig


def show_public_key():
    """The N line for agent/signing.py, from the private key (through openssl)."""
    if not os.path.exists(RELEASE_KEY):
        raise SystemExit("no release key at %s - make one: openssl genrsa -out \"%s\" 3072" % (RELEASE_KEY, RELEASE_KEY))
    out = subprocess.run(["openssl", "rsa", "-in", RELEASE_KEY, "-noout", "-modulus"], capture_output=True, text=True,
                         check=True).stdout.strip()
    hexn = out.split("=", 1)[1].strip()
    print("# paste into agent/signing.py, replacing  N = None")
    print("N = int(")
    for i in range(0, len(hexn), 64):
        print('    "%s"' % hexn[i:i + 64])
    print("    , 16)")


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--bump", choices=("patch", "minor", "major"))
    g.add_argument("--version")
    ap.add_argument("--notes", default="")
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--to-dir", help="publish into this folder (default: CUM_RELEASE_DIR)")
    ap.add_argument("--show-public-key", action="store_true", help="print the public half of the release key")
    args = ap.parse_args()
    if args.show_public_key:
        return show_public_key()

    to_dir = args.to_dir or os.environ.get("CUM_RELEASE_DIR")
    if not args.build_only and not to_dir:
        raise SystemExit("where to publish? pass --to-dir <the server's release folder> or set CUM_RELEASE_DIR "
                         "(or use --build-only)")
    old = current_version()
    new = args.version or (bumped(old, args.bump) if args.bump else old)
    if new != old:
        set_version(new)
    try:
        sync_package()
        sha, size = build_zip()
        check_package()
        sig = sign_zip(required=not args.build_only)
    except (subprocess.CalledProcessError, SystemExit, OSError) as exc:
        # nothing was published; put the version back so a fixed retry reuses it
        set_version(old)
        sync_package()
        print("NOT released: the package failed its checks (%s)." % getattr(exc, "cmd", exc), file=sys.stderr)
        print("Fix the error above and run release.py again.", file=sys.stderr)
        sys.exit(1)
    manifest = {"version": new, "sha256": sha, "size": size, "notes": args.notes, "sig": sig,
                "released_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "min_python": "3.8"}
    with open(MANIFEST, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    print("built   : %s (%d bytes, sha256 %s...%s)" % (new, size, sha[:12], "" if sig else ", unsigned"))
    if args.build_only:
        return
    os.makedirs(to_dir, exist_ok=True)
    shutil.copyfile(ZIP, os.path.join(to_dir, "claude-usage-agent.zip"))
    shutil.copyfile(MANIFEST, os.path.join(to_dir, "manifest.json"))
    print("published to %s; agents install it within ~15 minutes" % to_dir)


if __name__ == "__main__":
    main()
