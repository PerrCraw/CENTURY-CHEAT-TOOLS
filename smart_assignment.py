#!/usr/bin/env python3
"""
Complete a Century SMART assignment.

Smart assignments list placeholder entries ("Smart Nugget 2", "Smart Nugget 3")
whose real nuggets live in a DIFFERENT study group from the assignment. Taking
the studyGroupId from the assignment markbook makes initialise fail with 500.

This tool:
  1. reads the markbook for the assignment
  2. takes the first real (UUID) nuggetId
  3. calls /nuggets/<uuid>/next to discover the smart courseId / studyGroupId
  4. completes the current nugget with that study group, then repeats -
     each completion unlocks the next recommendation in strict order

    python smart_assignment.py <assignment-url-or-id> [--rounds 40]
"""

import argparse
import json
import sys
import time

import century


def discover_study_group(client, assignment_id, markbook, assignment_sg):
    """The smart nuggets belong to the course returned by the `next` endpoint."""
    for nid, state in markbook["nuggets"].items():
        if not re_uuid(nid):
            continue
        st, txt = client.api(
            "GET",
            "/assignment/v1/users/me/assignments/%s/nuggets/%s/next" % (assignment_id, nid))
        if st == 200:
            try:
                d = json.loads(txt)
                sg = d.get("studyGroupId")
                if sg and sg != assignment_sg:
                    return sg, d.get("courseId", ""), d.get("nugget", {}).get("name", "")
            except Exception:
                pass
    return assignment_sg, "", ""


def re_uuid(value):
    import re
    return bool(re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        str(value)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="smart_assignment.py")
    ap.add_argument("assignment")
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    aid = century.extract_assignment_id(args.assignment)
    if not aid:
        die("no assignment id in %r" % args.assignment)

    v = century.auth_from_browser(century.DEFAULT_BROWSE)
    client = century.Century(token=v["accessToken"], refresh_token=v["refreshToken"],
                             login_session_id=v["loginSessionId"])

    mb, err = client.markbook(aid)
    if err:
        print("markbook error:", err)
        return 1
    assignment_sg = mb["studyGroupId"]
    sg, course_id, next_name = discover_study_group(client, aid, mb, assignment_sg)
    print("assignment : %s" % aid)
    print("markbook SG: %s" % assignment_sg)
    print("smart SG   : %s  course %s" % (sg, course_id))
    print("next       : %s" % next_name)
    print("start      : %s/%s" % (mb["summary"]["count"], mb["summary"]["total"]))

    if args.dry_run:
        return 0

    for round_no in range(1, args.rounds + 1):
        mb, err = client.markbook(aid)
        if err:
            print("markbook error:", err)
            return 1
        summary = mb["summary"]
        if summary["count"] == summary["total"]:
            print("round %d: ALL DONE %s/%s" % (round_no, summary["count"], summary["total"]))
            break
        pending = [(nid, st) for nid, st in mb["nuggets"].items()
                   if not century.should_skip_nugget(st, mb.get("reattemptsAllowed", False))]
        if not pending:
            print("round %d: no pending nuggets in the markbook" % round_no)
            break
        nid, nstate = pending[0]        # strict order: previous before next
        name = nstate["name"]
        print("round %d: %s (%s)" % (round_no, name, nid[:12]))
        result = century.solve_nugget(client, nid, name, sg, dry=False, passes=2,
                                      diagnostic=bool(nstate.get("isDiagnostic")))
        print("         accepted=%d rejected=%d wrong=%d%s" % (
            len(result.get("accepted", [])), len(result.get("rejected", [])),
            len(result.get("wrong", [])),
            ("  ERROR " + result["error"][:120]) if result.get("error") else ""))
        sys.stdout.flush()
        time.sleep(0.8)

    mb, err = client.markbook(aid)
    if not err:
        s = mb["summary"]
        print("FINAL: %s/%s (%s%%) avg=%s" % (s["count"], s["total"], s["percentage"],
                                              mb["averageScore"]))
        for nid, st in mb["nuggets"].items():
            print("  %-46s score=%-6s comp=%-6s att=%s" % (
                st["name"][:46], st["score"], st["completion"], st["attempts"]))
    return 0


def die(msg, code=1):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(code)


if __name__ == "__main__":
    sys.exit(main())
