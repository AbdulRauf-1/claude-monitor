"""Who is signed in, and what they see.

This edition has one admin: the sign-in made with CUM_ADMIN_BOOTSTRAP or
`python server/auth.py set-password admin`. Whoever signs in sees every page,
every Claude account and every laptop, and may change everything the server
allows (CUM_DASHBOARD_WRITES=1). The only personal choice is hiding the
weekly Fable limit (Setup -> "Weekly Fable limit", POST /api/v3/admin/prefs).
"""


def viewer(conn, username):
    """{username, role, active, full_name, hide_fable} for a signed-in admin, or None."""
    if not username:
        return None
    r = conn.execute("SELECT * FROM admins WHERE username=?", (username,)).fetchone()
    if not r:
        return None
    keys = r.keys()
    active = r["active"] if "active" in keys else None
    return {"username": username, "role": "owner", "active": active is None or bool(active),
            "full_name": r["full_name"] if "full_name" in keys else None,
            "hide_fable": bool(r["hide_fable"]) if "hide_fable" in keys and r["hide_fable"] else False}


def sees_fable(v):
    """Does the admin see the weekly Fable limit? Yes, unless they hid it."""
    return bool(v) and not v.get("hide_fable")
