#!/usr/bin/env python3
"""Run every due Century assignment to completion.

The solver finishes one nugget per pass (smart assignments unlock the next one
as soon as the current is done), so this loop keeps calling it until the
markbook reports completion == total, or a hard cap is hit.

    python run_all.py                 # every due assignment
    python run_all.py <id> [<id>...]  # only these
    python run_all.py --max 12        # passes per assignment
"""
import argparse
import json
import subprocess
import sys
import time

import century

HERE = "century.py"


def due_assignments(client):
    """Ask the platform for the student's due assignments."""
    st, txt = client.api("GET", "/assignment/v1/users/me/assignments?status=DUE")
    if st == 200:
        try:
            d = json.loads(txt)
            items = d if isinstance(d, list) else (d.get("data") or d.get("assignments") or [])
            out = []
            for a in items:
                aid = a.get("assignmentId") or a.get("_id") or a.get("id")
                if aid:
                    out.append((aid, a.get("name") or ""))
            if out:
                return out, None
        except Exception as e:
            pass
    return None, "no assignment list endpoint answered; pass ids explicitly"


def state(client, aid):
    mb, err = client.markbook(aid)
    if err:
        return None, err
    s = mb["summary"]
    return {
        "name": s and None,
        "total": s.get("total", 0),
        "count": s.get("count", 0),
        "avg": mb.get("averageScore"),
        "nuggets": mb.get("nuggets", {}),
    }, None


def run_one(aid, max_passes, verbose):
    auth = century.auth_from_browser(century.DEFAULT_BROWSE)
    client = century.Century(token=auth.get("accessToken", ""),
                             refresh_token=auth.get("refreshToken", ""),
                             login_session_id=auth.get("loginSessionId", ""))
    st, err = state(client, aid)
    if err:
        print("  cannot read markbook:", err)
        return False
    print("  %s  ->  %d/%d  avg %s" % (aid[:8], st["count"], st["total"], st["avg"]))
    if st["total"] and st["count"] >= st["total"]:
        print("  already complete")
        return True

    for p in range(1, max_passes + 1):
        print("  pass %d ..." % p)
        cmd = [sys.executable, HERE, aid, "--json", "run_%s_%d.json" % (aid[:8], p)]
        if verbose:
            cmd.append("-v")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        tail = [l for l in (proc.stdout or "").splitlines() if l.startswith("final:") or l.startswith("  OK") or "ERROR" in l]
        for l in tail[-6:]:
            print("    " + l.strip())
        if proc.returncode == 0:
            print("  complete")
            return True
        time.sleep(1)
        st, err = state(client, aid)
        if not err and st["total"] and st["count"] >= st["total"]:
            print("  complete (%d/%d)" % (st["count"], st["total"]))
            return True
    st, err = state(client, aid)
    if not err:
        print("  stopped at %d/%d" % (st["count"], st["total"]))
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="*")
    ap.add_argument("--max", type=int, default=12, help="passes per assignment")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()

    auth = century.auth_from_browser(century.DEFAULT_BROWSE)
    client = century.Century(token=auth.get("accessToken", ""),
                             refresh_token=auth.get("refreshToken", ""),
                             login_session_id=auth.get("loginSessionId", ""))

    ids = a.ids
    if not ids:
        found, err = due_assignments(client)
        if err:
            print(err)
            return 2
        ids = [i for i, _ in found]
        for i, n in found:
            print("due: %s  %s" % (i, n))

    ok = 0
    for aid in ids:
        print("\n=== %s ===" % aid)
        if run_one(aid, a.max, a.v):
            ok += 1
    print("\n%d/%d assignments complete" % (ok, len(ids)))
    return 0 if ok == len(ids) else 1


if __name__ == "__main__":
    sys.exit(main())
