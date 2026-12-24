#!/usr/bin/env python3
"""
course.py - finish every nugget of a CENTURY study-group course (My Courses).

The course page's "Completion X% Last Score Y% Best Score Z%" comes from the
roentgen GraphQL nuggetPath query, not the /learn/v2/courses JSON (which
carries catalogue data only). A nugget is complete when lastResult reports
percentComplete 10000 and percentScore 10000. Reaching that needs BOTH:
  - document-completed (percentComplete 10000) for every material
    fragment/document in the study session, and
  - the questions answered (century.solve_nugget with materials=True).

    python course.py https://app.century.tech/learn/my-courses/study-groups/<id>
    python course.py <study-group-id> --dry-run
    python course.py <study-group-id> --limit 20 --workers 4
    python course.py <study-group-id> --only "Transpiration"

Exit code 0 when every nugget of the course is at completion 100% / score
100%, 1 otherwise.
"""

import argparse
import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import century

GRAPHQL_QUERY = (
    "query nuggetPath($input: NuggetPathInput!) { "
    "nuggetPath(input: $input) { count userId nuggets { "
    "nugget { name nuggetId labels } "
    "lastResult { percentComplete percentScore endTime } "
    "bestResult { percentComplete percentScore } "
    "activity { bestAttempt { percentScore } "
    "lastAttempt { percentScore percentComplete endTime } totalAttempts } "
    "} } }"
)


def extract_uuid(text):
    return century.extract_assignment_id(text)


def is_complete(entry):
    return (entry.get("completion") == 10000 and entry.get("score") == 10000)


class SharedAuth:
    def __init__(self, token, refresh_token="", login_session_id="", state_file=None):
        self.token = token or ""
        self.refresh_token = refresh_token or ""
        self.login_session_id = login_session_id or century.login_session_from(self.token)
        self.lock = threading.Lock()
        self.state_file = state_file
        self.lock_dir = (state_file + ".lock") if state_file else None

    # Cross-process coordination (several course.py processes / subagents):
    # an atomic lock directory protects the single refresh-token rotation; the
    # shared JSON state file carries the latest access/refresh token.
    def acquire_file_lock(self, timeout=90):
        if not self.lock_dir:
            return True
        end = time.time() + timeout
        while True:
            try:
                os.mkdir(self.lock_dir)
                return True
            except FileExistsError:
                if time.time() >= end:
                    return False
                time.sleep(0.2)
            except OSError:
                return False

    def release_file_lock(self):
        if self.lock_dir:
            try:
                os.rmdir(self.lock_dir)
            except OSError:
                pass

    def read_state(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return None
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def write_state(self):
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp.%d" % os.getpid()
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"token": self.token, "refresh_token": self.refresh_token,
                           "login_session_id": self.login_session_id,
                           "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}, f)
            os.replace(tmp, self.state_file)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass


class SharedCentury(century.Century):
    """A Century client whose token refreshes are shared across worker threads.

    Access tokens last ~15 minutes. Each worker owns its own persistent HTTP
    connection, but they share one token/refresh-token state under a lock so
    only one thread rotates the refresh token at a time; the others adopt the
    new token on their next call.
    """

    def __init__(self, auth, base=century.DEFAULT_BASE, verbose=False):
        super().__init__(base=base, token=auth.token, refresh_token=auth.refresh_token,
                         login_session_id=auth.login_session_id, verbose=verbose)
        self._auth = auth

    def _sync(self):
        if self._auth.token and self._auth.token != self.token:
            self.token = self._auth.token
            self.refresh_token = self._auth.refresh_token

    def refresh(self):
        with self._auth.lock:
            if self._auth.token and self._auth.token != self.token:
                self.token = self._auth.token
                self.refresh_token = self._auth.refresh_token
                return True
            if not self._auth.acquire_file_lock():
                return False
            try:
                # another process may have rotated the token while we waited
                st = self._auth.read_state()
                if st and st.get("token") and st["token"] != self.token:
                    self.token = st["token"]
                    self.refresh_token = st.get("refresh_token") or self.refresh_token
                    self._auth.token = self.token
                    self._auth.refresh_token = self.refresh_token
                    return True
                ok = super().refresh()
                if ok:
                    self._auth.token = self.token
                    self._auth.refresh_token = self.refresh_token
                    self._auth.write_state()
                return ok
            finally:
                self._auth.release_file_lock()

    def api(self, method, path, body=None, tries=3, auth=True):
        self._sync()
        return super().api(method, path, body=body, tries=tries, auth=auth)


def list_course(client, study_group_id, mode="linear-complete"):
    """Return (subject_id, [(name, nugget_id, completion, score, attempts)]) .

    mode="linear" is the study-group page list (no diagnostics; Biology 408).
    mode="linear-complete" adds the diagnostics and other course-plan nuggets
    (Biology 452) and matches the my-courses analytics (completion/score
    percentages). The course analytics only reaches 100% when the
    linear-complete set is complete.
    """
    st, txt = client.api("GET", "/learn/v2/courses/" + study_group_id)
    if st != 200:
        return None, "course %s: %s" % (st, txt[:160])
    try:
        subject = json.loads(txt).get("subject", "")
    except Exception as e:
        return None, "course parse: %s" % e
    user_id = century.jwt_claims(client.token).get("sub", "")
    body = {
        "query": GRAPHQL_QUERY,
        "operationName": "nuggetPath",
        "variables": {"input": {
            "userId": user_id,
            "studyGroupIdsFilter": [study_group_id],
            "subjectIds": [subject],
            "mode": mode,
            "courseTypes": ["standard"],
            "focusAndStretchInjectionEnabled": True,
            "offset": 0,
            "limit": 1200,
        }},
    }
    st, txt = client.api("POST", "/roentgen/graphql", body)
    if st != 200:
        return None, "nuggetPath %s: %s" % (st, txt[:160])
    try:
        rows = json.loads(txt)["data"]["nuggetPath"]["nuggets"]
    except Exception as e:
        return None, "nuggetPath parse: %s" % e
    out = []
    for r in rows:
        n = r.get("nugget") or {}
        lr = r.get("lastResult") or {}
        br = r.get("bestResult") or {}
        act = r.get("activity") or {}
        out.append({
            "name": n.get("name", ""),
            "nuggetId": n.get("nuggetId", ""),
            "completion": lr.get("percentComplete"),
            "score": lr.get("percentScore"),
            "bestCompletion": br.get("percentComplete"),
            "bestScore": br.get("percentScore"),
            "attempts": act.get("totalAttempts", 0),
            "endTime": lr.get("endTime"),
        })
    return out, None


def solve_chunk(auth, base, study_group_id, chunk, dry, passes, verbose,
                results, lock, counter):
    client = SharedCentury(auth, base=base, verbose=verbose)
    for entry in chunk:
        nid = entry["nuggetId"]
        name = entry["name"]
        diagnostic = name.lstrip().lower().startswith("diagnostic")
        t0 = time.time()
        try:
            res = century.solve_nugget(client, nid, name, study_group_id, dry=dry,
                                       passes=passes, diagnostic=diagnostic,
                                       materials=True)
        except Exception as e:  # keep the other workers going
            res = {"nugget": name, "error": "EXC " + str(e),
                   "accepted": [], "rejected": [], "wrong": []}
        elapsed = round(time.time() - t0, 1)
        if dry or res.get("error"):
            ok = bool(res.get("accepted"))
        else:
            ok = (not res.get("wrong") and not res.get("rejected") is None
                  and not res.get("error"))
        with lock:
            counter[0] += 1
            done_n, total_n = counter[0], counter[1]
            results.append({"nuggetId": nid, "name": name, "elapsed": elapsed, **res})
            accepted = len(res.get("accepted", []))
            correct = sum(1 for x in res.get("accepted", []) if x.get("correct") is True)
            mats = res.get("materials_done", 0)
            print("[%3d/%3d] %-58s acc=%-2d ok=%-2d mats=%-2d wrong=%-2d rej=%-2d %.1fs%s" % (
                done_n, total_n, name[:58], accepted, correct, mats,
                len(res.get("wrong", [])), len(res.get("rejected", [])), elapsed,
                ("  ERROR " + str(res.get("error"))[:80]) if res.get("error") else ""))
            sys.stdout.flush()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="course.py",
                                 description="Finish every nugget of a CENTURY study-group course.")
    ap.add_argument("course", help="study-group URL or id")
    ap.add_argument("--base", default=century.DEFAULT_BASE)
    ap.add_argument("--browser", action="store_true")
    ap.add_argument("--browse-bin", default=century.DEFAULT_BROWSE)
    ap.add_argument("--browser-timeout", type=int, default=60000)
    ap.add_argument("--token", default=os.environ.get("CTEK_ACCESS_TOKEN", ""))
    ap.add_argument("--refresh-token", default=os.environ.get("CTEK_REFRESH_TOKEN", ""))
    ap.add_argument("--auth-file", help="JSON with accessToken/refreshToken/loginSessionId")
    ap.add_argument("--dry-run", action="store_true", help="list the work, submit nothing")
    ap.add_argument("--limit", type=int, default=0, help="solve at most N nuggets")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--only", action="append", default=[], help="only nuggets matching TEXT")
    ap.add_argument("--shard", default="", help="only shard I/N (0-based, deterministic by nugget id)")
    ap.add_argument("--mode", default="linear-complete",
                    help="nuggetPath mode: linear-complete (default; includes diagnostics, matches my-courses analytics) or linear")
    ap.add_argument("--auth-state", default="", help="shared JSON token state file (multi-process safe)")
    ap.add_argument("--force", action="store_true", help="include nuggets already at 100%%")
    ap.add_argument("--passes", type=int, default=2)
    ap.add_argument("--json", dest="json_out", help="write a JSON report here")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    sg = extract_uuid(args.course)
    if not sg:
        century.die("no study-group id in %r" % args.course)

    state_data = None
    if args.auth_state and os.path.exists(args.auth_state):
        try:
            with open(args.auth_state, "r", encoding="utf-8") as f:
                state_data = json.load(f)
        except Exception:
            state_data = None
    if state_data and state_data.get("token"):
        token, refresh, lsid = state_data.get("token", ""), state_data.get("refresh_token", ""), state_data.get("login_session_id", "")
    elif args.auth_file:
        with open(args.auth_file, "r", encoding="utf-8") as f:
            d = json.load(f)
        token, refresh, lsid = d.get("accessToken", ""), d.get("refreshToken", ""), d.get("loginSessionId", "")
    elif args.token:
        token, refresh, lsid = args.token, args.refresh_token, century.login_session_from(args.token)
    elif os.environ.get("CTEK_ACCESS_TOKEN"):
        token = os.environ["CTEK_ACCESS_TOKEN"]
        refresh, lsid = os.environ.get("CTEK_REFRESH_TOKEN", ""), century.login_session_from(token)
    else:
        v = century.auth_from_browser(args.browse_bin, args.browser_timeout)
        token, refresh, lsid = v.get("accessToken", ""), v.get("refreshToken", ""), v.get("loginSessionId", "")
    if not token:
        century.die("no credentials (use --browser, --token or $CTEK_ACCESS_TOKEN)")
    auth = SharedAuth(token, refresh, lsid, state_file=args.auth_state or None)
    if args.auth_state and not os.path.exists(args.auth_state):
        auth.write_state()
    client = SharedCentury(auth, base=args.base, verbose=args.verbose)
    if century.token_expired(client.token) and client.refresh_token:
        client.refresh()
    if not client.login_session_id:
        century.die("could not read loginSessionId from the token")

    entries, err = list_course(client, sg, mode=args.mode)
    if err:
        century.die(err)
    total = len(entries)
    pending = [e for e in entries if args.force or not is_complete(e)]
    if args.only:
        pending = [e for e in pending if any(o.lower() in e["name"].lower() for o in args.only)]
    if args.shard:
        try:
            si, sn = [int(x) for x in args.shard.replace(":", "/").split("/")]
            if sn < 1 or not (0 <= si < sn):
                raise ValueError
        except Exception:
            century.die("bad --shard %r (want I/N, 0-based)" % args.shard)
        pending = [e for e in pending
                   if int(hashlib.md5(e["nuggetId"].encode()).hexdigest(), 16) % sn == si]
    complete_before = total - len([e for e in entries if not is_complete(e)])
    print("study group %s  mode %s  nuggets %d  complete %d/%d  pending %d" % (
        sg, args.mode, total, complete_before, total, len(pending)))
    if args.limit and len(pending) > args.limit:
        pending = pending[:args.limit]
    if not pending:
        print("nothing to do")
        return 0
    if args.dry_run:
        for e in pending[:50]:
            print("  %-58s comp=%s score=%s att=%s" % (
                e["name"][:58], e["completion"], e["score"], e["attempts"]))
        if len(pending) > 50:
            print("  ... %d more" % (len(pending) - 50))
        return 0

    workers = max(1, min(args.workers, len(pending)))
    chunks = [pending[i::workers] for i in range(workers)]
    results, lock, counter = [], threading.Lock(), [0, len(pending)]
    print("running %d nuggets on %d worker(s) ..." % (len(pending), workers))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(solve_chunk, auth, args.base, sg, ch, args.dry_run,
                          args.passes, args.verbose, results, lock, counter) for ch in chunks]
        for f in futs:
            f.result()

    # verify against the GraphQL progress after the run
    after, err2 = list_course(client, sg, mode=args.mode)
    if err2:
        print("post-run check failed: %s" % err2)
        return 1
    still = [e for e in after if not is_complete(e)]
    print("\nfinal: complete %d/%d (pending %d)" % (total - len(still), total, len(still)))
    for e in still[:20]:
        print("  open: %-58s comp=%s score=%s att=%s" % (
            e["name"][:58], e["completion"], e["score"], e["attempts"]))
    if len(still) > 20:
        print("  ... %d more" % (len(still) - 20))

    report = {"studyGroupId": sg, "total": total, "pendingBefore": len(results),
              "pendingAfter": len(still), "results": results, "after": after,
              "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
        print("report -> %s" % args.json_out)
    return 0 if not still else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        sys.exit(130)
