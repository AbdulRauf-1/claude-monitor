"""Release signatures: an update installs only when it is signed with the
monitor's release key (agent 3.3.15).

The update's checksum comes from the same server as the update, so on its own
it proves nothing if the server is ever taken over. The private release key
never leaves the admin's own computer (release.py signs each package with it,
through openssl); every agent carries the public half below and checks the
signature - RSA PKCS#1 v1.5 with SHA-256, in plain Python. Python 3.8+
standard library only.

NO KEY IS CONFIGURED in this copy: until you put your own public key in N
below, agents refuse every update (they keep running the version installed).
Make your own key pair once (see README.md, "Release signing"):

    openssl genrsa -out ~/.claude-usage-monitor/release-key.pem 3072
    python release.py --show-public-key      # prints the N = int(...) lines for this file

then paste the printed lines here, run `python release.py --build-only` and
install that package on your laptops. Keep the private key off the server and
back it up: without it no laptop accepts another update.
"""

import base64
import hashlib
import hmac
import os

# Your release key (public half, RSA 3072): replace None with
#     N = int("<the modulus in hex>", 16)
# as printed by `python release.py --show-public-key`.
N = None
E = 65537
_SHA256_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _key():
    # tests only: a test key, never set on a real laptop
    k = os.environ.get("CUM_RELEASE_PUBKEY")
    if k:
        n, e = k.split(":")
        return int(n, 16), int(e)
    if N is None:
        return None
    return N, E


def configured():
    """Is there a public key to check updates against?"""
    return _key() is not None


def _encoded(data, k):
    t = _SHA256_INFO + hashlib.sha256(data).digest()
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def verify(data, sig_b64):
    """True only when sig_b64 is the release key's signature of data
    (always False while no key is configured)."""
    if not sig_b64 or not isinstance(sig_b64, str):
        return False
    key = _key()
    if key is None:
        return False
    try:
        sig = base64.b64decode(sig_b64, validate=True)
    except (ValueError, TypeError):
        return False
    n, e = key
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    return hmac.compare_digest(pow(s, e, n).to_bytes(k, "big"), _encoded(data, k))


def sign(data, n, d):
    """A signature with a raw key (tests; release.py signs with openssl)."""
    k = (n.bit_length() + 7) // 8
    return base64.b64encode(pow(int.from_bytes(_encoded(data, k), "big"), d, n).to_bytes(k, "big")).decode("ascii")
