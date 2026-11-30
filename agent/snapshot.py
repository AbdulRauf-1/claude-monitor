r"""Record a plan-limit snapshot for this device.

Why this is a separate script instead of part of the shipper: the plan
percentages are NOT available anywhere on disk and there is no headless CLI
that prints them. I checked - ~/.claude holds credentials, caches, telemetry
spool and transcripts, but no usage or limit cache, and the model catalog
carries no rate information. The percentages come from the app's own
`get_usage` (what /usage renders), which means an agent session has to hand
them over.

So the flow is: something that CAN call get_usage pipes its JSON in here.

    # from a Claude Code session, after calling get_usage:
    echo '<the get_usage json>' | python agent\snapshot.py

    # or from a file
    python agent\snapshot.py --file usage.json

    # or type the numbers in by hand
    python agent\snapshot.py --manual "Weekly . all models=31@2026-10-20T12:59:59Z" ^
                             --manual "5-hour limit=6@2026-10-15T10:09:59Z"

Set up a scheduled task per device (see README) so this runs a few times a
day. Each snapshot is a calibration data point; the more of them that land
while one device is working alone, the sharper the per-device attribution.
"""

import argparse
import json
import os
import platform
import socket
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from shipper import load_cfg, post, state_conn, device_identity, ROOT  # noqa: E402
from statusline import current_account  # noqa: E402


def normalise(payload):
    """Accept the whole get_usage result, or just its `plan` object."""
    plan_obj = payload.get("plan") if isinstance(payload, dict) else None
    if isinstance(plan_obj, dict):
        plan_name = plan_obj.get("plan")
        windows = plan_obj.get("windows") or []
        status = plan_obj.get("status")
    else:
        plan_name = payload.get("plan") if isinstance(payload, dict) else None
        windows = (payload.get("windows") if isinstance(payload, dict) else None) or []
        status = payload.get("status") if isinstance(payload, dict) else None

    if status and status != "ok":
        raise SystemExit("get_usage reported status=%r - nothing to record" % status)

    clean = []
    for w in windows:
        if not isinstance(w, dict):
            continue
        label = w.get("label")
        pct = w.get("percentUsed", w.get("percent_used"))
        if label is None or pct is None:
            continue
        clean.append({
            "label": label,
            "percentUsed": float(pct),
            "resetsAt": w.get("resetsAt") or w.get("resets_at"),
        })
    if not clean:
        raise SystemExit("no usable windows found in the payload")
    return plan_name, clean


def parse_manual(items):
    windows = []
    for it in items:
        if "=" not in it:
            raise SystemExit("--manual wants LABEL=PERCENT@RESETS_AT, got %r" % it)
        label, rest = it.split("=", 1)
        if "@" in rest:
            pct, resets = rest.split("@", 1)
        else:
            pct, resets = rest, None
        windows.append({"label": label.strip(), "percentUsed": float(pct), "resetsAt": resets})
    return windows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--file", help="file holding the get_usage JSON ('-' for stdin)")
    ap.add_argument("--plan", help="plan name when using --manual")
    ap.add_argument("--manual", action="append", default=[],
                    help='LABEL=PERCENT@RESETS_AT, repeatable')
    ap.add_argument("--captured-at",
                    help="ISO-8601 UTC time the percentages were observed. Defaults to now; "
                         "set it when backfilling a reading you took earlier, or the fit "
                         "pairs the percentages with the wrong token total.")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_cfg(args.config)
    for k in ("server", "token"):
        if getattr(args, k):
            cfg[k] = getattr(args, k)

    if args.manual:
        plan_name, windows = args.plan, parse_manual(args.manual)
    else:
        if args.file and args.file != "-":
            with open(args.file, "r", encoding="utf-8") as fh:
                raw = fh.read()
        else:
            raw = sys.stdin.read()
        if not raw.strip():
            raise SystemExit("no input - pipe the get_usage JSON in, or use --manual")
        plan_name, windows = normalise(json.loads(raw))

    conn = state_conn()
    device_id, label, pf = device_identity(conn, cfg)
    conn.close()

    payload = {
        "device_id": device_id,
        "label": label,
        "platform": pf,
        "account": current_account(),
        "plan": plan_name,
        "captured_at": args.captured_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windows": windows,
    }

    print("device : %s (%s)" % (device_id, label))
    print("plan   : %s" % (plan_name or "?"))
    for w in windows:
        print("  %-26s %5.1f%%  resets %s" % (w["label"], w["percentUsed"], w.get("resetsAt") or "?"))

    if args.dry_run:
        print("[dry run] not sent")
        return

    url = cfg.get("server", "http://127.0.0.1:8787")
    res = post(url.rstrip("/") + "/ingest/limits", payload, cfg.get("token"))
    print("sent   : %s" % res)


if __name__ == "__main__":
    main()
