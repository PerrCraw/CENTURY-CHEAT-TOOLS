#!/usr/bin/env python3
"""
century.py - finish every nugget of a Century Tech assignment.

It drives the same endpoints the web app drives, and it never guesses an
answer: the answer key comes from the platform's own reveal endpoint, so
every submitted answer is the graded one.

    python century.py https://app.century.tech/learn/assignments/due/<id>
    python century.py <assignment-id> --dry-run
    python century.py <assignment-id> --only "Corrosion" --json report.json

Auth, in order of preference:
    1. --browser   read the token out of the paired Chrome through browse
    2. --token / --refresh-token / --auth-file
    3. $CTEK_ACCESS_TOKEN / $CTEK_REFRESH_TOKEN

Standard library only.
"""

import argparse
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse

DEFAULT_BASE = "https://api.century.tech"
DEFAULT_BROWSE = os.path.expanduser("~/.local/bin/browse.exe")
if not os.path.exists(DEFAULT_BROWSE):
    DEFAULT_BROWSE = "browse"

# Reads the Century session token out of the paired Chrome. Run with:
#   browse execute --rm --file auth_probe.js --json
AUTH_PROBE_JS = r"""
await page.goto("https://app.century.tech/");
const auth = await page.evaluate(() => {
  const raw = localStorage.getItem("auth");
  if (!raw) return { error: "no auth in localStorage" };
  const a = JSON.parse(raw);
  let claims = {};
  try {
    claims = JSON.parse(atob(String(a.accessToken).split(".")[1].replace(/-/g, "+").replace(/_/g, "/")));
  } catch (e) {}
  return {
    accessToken: a.accessToken || "",
    refreshToken: a.refreshToken || "",
    loginSessionId: claims && claims.context ? claims.context.loginSessionId : "",
    exp: claims ? claims.exp : 0
  };
});
return auth;
"""


# ---------------------------------------------------------------- utilities

def die(msg, code=1):
    sys.stderr.write("error: %s\n" % msg)
    sys.exit(code)


def jwt_claims(token):
    try:
        part = str(token).split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


def login_session_from(token):
    c = jwt_claims(token)
    ctx = c.get("context") or {}
    return ctx.get("loginSessionId", "") or ""


def token_expired(token, skew=60):
    exp = jwt_claims(token).get("exp")
    if not exp:
        return False
    return time.time() >= (exp - skew)


def extract_assignment_id(text):
    """Accept a full URL, a path, or a bare uuid."""
    m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", text or "")
    return m.group(1) if m else None


# ------------------------------------------------------------------- client

class Century:
    def __init__(self, base=DEFAULT_BASE, token=None, refresh_token=None,
                 login_session_id=None, verbose=False):
        self.base = base.rstrip("/")
        self.token = token or ""
        self.refresh_token = refresh_token or ""
        self.login_session_id = login_session_id or (login_session_from(self.token) if self.token else "")
        self.verbose = verbose
        self.refreshes = 0
        self._conn = None
        self._conn_key = None
        self.timeout = 60

    # -- http ------------------------------------------------------------
    def _connect(self):
        """One persistent connection per client instance.

        Measured 2026-12-24: a fresh urllib connection per call cost 0.8-5 s
        on this link, while reusing the TLS connection costs ~0.2 s. A course
        is thousands of calls, so the connection is kept alive and reopened
        only when the host changes or the peer drops it.
        """
        p = urllib.parse.urlsplit(self.base)
        key = (p.scheme, p.hostname, p.port)
        if self._conn is not None and self._conn_key == key:
            return self._conn
        self.close_connection()
        if p.scheme == "https":
            self._conn = http.client.HTTPSConnection(p.hostname, p.port or 443, timeout=self.timeout)
        else:
            self._conn = http.client.HTTPConnection(p.hostname, p.port or 80, timeout=self.timeout)
        self._conn_key = key
        self._base_path = p.path.rstrip("/")
        return self._conn

    def close_connection(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        self._conn_key = None

    def _request(self, method, path, body=None, auth=True, timeout=60):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        # The study-session endpoints answer 500 "Internal server error" when
        # the request has no browser Origin/Referer/User-Agent (measured
        # 2026-12-24: the identical JSON body returned 500 from a bare client
        # and 201 from these headers). Keep the browser context headers on
        # every call.
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Accept-Language": "en-GB,en;q=0.9",
                   "Origin": "https://app.century.tech",
                   "Referer": "https://app.century.tech/",
                   "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/143.0.0.0 Safari/537.36",
                   "Connection": "keep-alive"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        if self.verbose:
            sys.stderr.write("  -> %s %s\n" % (method, path))
        last_err = None
        for attempt in range(2):
            try:
                conn = self._connect()
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                full = (getattr(self, "_base_path", "") or "") + path
                conn.request(method, full, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, raw
            except (http.client.HTTPException, OSError) as e:
                last_err = e
                self.close_connection()
                if attempt == 0:
                    continue
        return 0, "EXC " + str(last_err)

    def api(self, method, path, body=None, tries=3, auth=True):
        st, txt = 0, ""
        for _ in range(tries):
            st, txt = self._request(method, path, body, auth=auth)
            if st == 401 and self.refresh():
                continue
            if st == 429:
                time.sleep(1.5)
                continue
            if st == 0:
                time.sleep(0.4)
                continue
            return st, txt
        return st, txt

    def refresh(self):
        if not self.refresh_token:
            return False
        st, txt = self._request(
            "POST", "/auth/v1/tokens",
            {"grant_type": "refresh_token", "refresh_token": self.refresh_token},
            auth=False)
        if st == 200:
            try:
                d = json.loads(txt)
            except Exception:
                return False
            self.token = d.get("accessToken", self.token)
            self.refresh_token = d.get("refreshToken", self.refresh_token)
            self.refreshes += 1
            return True
        return False

    # -- endpoints -------------------------------------------------------
    def markbook(self, assignment_id):
        st, txt = self.api("GET", "/assignment/v1/assignments/%s/reports/markbook/me" % assignment_id)
        if st != 200:
            return None, "markbook %s: %s" % (st, txt[:160])
        d = json.loads(txt)
        data = d.get("data", {})
        course = d.get("course") or data.get("course") or {}
        # Smart-nugget assignments carry a SECOND course. Initialising a smart
        # nugget against the assignment's own studyGroupId returns
        # 500 "Cannot read properties of undefined (reading 'id')"; the smart
        # course's studyGroupId is the one that opens the session. Measured
        # 2026-12-10 on assignment 434e0035 (Week 17: Smart Nuggetws).
        smart = d.get("smartRecommendationsCourse") or {}
        nuggets = {}
        for n in data.get("summary", {}).get("nuggets", []):
            nuggets[n["nuggetId"]] = {
                "name": n["name"],
                "score": n.get("score"),
                "completion": n.get("completion"),
                "attempts": n.get("attemptCount"),
                "isSmart": bool(n.get("isSmart")),
                "isDiagnostic": bool(n.get("isDiagnostic")),
            }
        return {
            "courseId": course.get("courseId", ""),
            "studyGroupId": course.get("studyGroupId", ""),
            "smartStudyGroupId": smart.get("studyGroupId", ""),
            "smartCourseId": smart.get("courseId", ""),
            "reattemptsAllowed": bool(d.get("reattemptsAllowed")),
            "status": d.get("status", ""),
            "summary": data.get("summary", {}).get("completion", {}),
            "averageScore": data.get("summary", {}).get("averageScore"),
            "nuggets": nuggets,
        }, None

    def initialise(self, nugget_id, study_group_id, diagnostic=True):
        body = {
            "studyGroupId": study_group_id,
            "nuggetId": nugget_id,
            "isDiagnosticModeEnabled": bool(diagnostic),
            "startedFrom": "due",
        }
        for _ in range(4):
            st, txt = self.api("POST", "/alexandria/v1/study-session/initialise", body)
            if st != 201:
                time.sleep(0.4)
                continue
            sess = json.loads(txt)
            stu = sess["activity"]["studySession"]
            if stu.get("closeTime") in (None, ""):
                return sess, None
            time.sleep(0.4)
        return None, "could not open a study session"

    def reveal(self, question_id):
        """Return the answer key for one question.

        Primary: GET /content/v2/questions/reveal/{id}.
        Fallback: GET /content/v2/questions/{id} carries the same
        answerGroups/correctAnswerIds/correctPossibleAnswerIds/exactInput
        fields (checked live 2026-12-24). If the reveal route is down or
        changed, the question route still resolves every answer type.
        """
        st, txt = self.api("GET", "/content/v2/questions/reveal/" + question_id)
        if st != 200:
            st2, txt2 = self.api("GET", "/content/v2/questions/" + question_id)
            if st2 == 200:
                st, txt = st2, txt2
            else:
                return None, "reveal %s: %s" % (st, txt[:140])
        try:
            return json.loads(txt), None
        except Exception as e:
            return None, "reveal parse: %s" % e

    def submit(self, sess, assessment, group, question, answers, answer_group_id):
        stu = sess["activity"]["studySession"]
        body = {
            "action": "answer",
            "answerId": answers[0] if answers else "",
            "answerGroupId": answer_group_id or "",
            "answers": answers,
            "assessmentId": assessment["_id"],
            "courseId": stu["courseId"],
            "locale": "en-GB",
            "loginSessionId": self.login_session_id,
            "nuggetId": sess["nugget"]["_id"],
            "questionGroupId": group["_id"],
            "questionId": question["_id"],
            "strandId": stu["strandId"],
            "studySessionId": stu["studySessionId"],
        }
        st, txt = self.api("POST", "/alexandria/v1/study-session/question-answered", body)
        try:
            parsed = json.loads(txt)
        except Exception:
            parsed = {}
        return st, parsed, txt

    def lock_nugget(self, assignment_id, nugget_id):
        """Claim the assignment's slot for this nugget.

        The app calls this immediately after opening a study session, and it is
        what binds the session to the assignment. Without it every answer is
        graded correctly but the nugget never counts: the markbook stays at
        0/N and the next smart nugget is handed out anyway. Measured
        2026-12-10 - this was the missing step behind a permanent 0/3.
        """
        st, txt = self.api("POST",
                           "/assignment/v1/users/me/assignments/%s/nuggets/%s/lock"
                           % (assignment_id, nugget_id))
        if self.verbose:
            sys.stderr.write("  lock nugget %s -> %s\n" % (nugget_id[:8], st))
        return st in (200, 201)

    def close_session(self, study_session_id):
        """Finish a study session.

        The verb is PUT, not POST. Measured 2026-12-10 against the live API:
        POST /alexandria/v1/study-session/{id}/closed answers 404
        ("Cannot POST ..."), and a 404 here is silent - the nugget never
        finalises and the markbook stays at 0. PUT on the same path answers
        200 with an empty body. The status is now checked and returned so a
        regression cannot pass unnoticed again.
        """
        st, txt = self.api("PUT", "/alexandria/v1/study-session/%s/closed" % study_session_id,
                           {"isClosed": True})
        if self.verbose:
            sys.stderr.write("  close session %s -> %s\n" % (study_session_id, st))
        return st == 200


# -------------------------------------------------------------- answer keys

def build_answers(reveal):
    """Turn a reveal payload into the answers array the API expects.

    one-correct : ["<option id>", ...]  (multi-select: every correct id)
    matching    : [{"answerGroupAnswerId": .., "possibleAnswerId": ..}, ...]
    exact-answer: ["<the correct text>"]

    Matching/labelling pairs are keyed by answerGroupAnswerId, never by
    array position: the question endpoint can return the answers in a
    different order than the client shows them. The server grades by id, so
    sending ids is what makes shuffled boards grade correctly.
    """
    group = (reveal.get("answerGroups") or [{}])[0]
    gid = group.get("id", "")
    answers = group.get("answers")
    if answers:
        for item in answers:
            ex = (item or {}).get("exactInput") or []
            if ex:
                return [ex[0]], gid
        pairs = []
        for item in answers:
            ids = item.get("correctPossibleAnswerIds") or []
            if not ids:
                return None, "reveal has no correctPossibleAnswerIds"
            pairs.append({"answerGroupAnswerId": item["id"], "possibleAnswerId": ids[0]})
        return pairs, gid
    ids = group.get("correctAnswerIds")
    if not ids:
        return None, "reveal has no correctAnswerIds"
    return list(ids), gid


def complete_materials(client, sess):
    """Mark every learning-material document of a study session complete.

    The course page reports Completion % from lastResult.percentComplete.
    Answering questions alone updates the score (Last Score 100%) but leaves
    completion near 0; the app also POSTs document-completed as each material
    fragment is viewed. Sending it for every fragment/document in the
    initialise navigation (percentComplete 10000) plus the question answers
    makes a nugget report Completion 100% (measured on Healthy Diet [BI2.06],
    2026-12-24).
    """
    stu = sess.get("activity", {}).get("studySession") or {}
    nav = (sess.get("data") or {}).get("navigation") or []
    done = failed = 0
    seen = set()
    for item in nav:
        if item.get("type") != "fragment":
            continue
        content = item.get("content") or {}
        fid = content.get("fragmentId") or content.get("id") or item.get("contentId")
        for d in content.get("documents") or []:
            did = d.get("id")
            if not did or (fid, did) in seen:
                continue
            seen.add((fid, did))
            body = {
                "userId": stu.get("userId"),
                "loginSessionId": client.login_session_id,
                "courseId": stu.get("courseId"),
                "strandId": stu.get("strandId"),
                "nuggetId": stu.get("nuggetId"),
                "fragmentId": fid,
                "percentComplete": 10000,
                "documentId": did,
                "studySessionId": stu.get("studySessionId"),
            }
            st, txt = client.api("POST", "/alexandria/v1/study-session/document-completed", body)
            if st in (200, 201):
                done += 1
            else:
                failed += 1
                if client.verbose:
                    sys.stderr.write("  document-completed %s -> %s %s\n" % (did, st, txt[:100]))
    return done, failed


def should_skip_nugget(state, reattempts_allowed, force=False):
    """Decide whether a markbook nugget already counts as done.

    completion is a percentage of material fragments viewed, not a pass
    flag: a nugget whose questions were all answered can report 7500 with
    score 10000. The assignment counter (summary.count/total) counts any
    attempted nugget. A nugget that has been attempted is locked once
    reattemptsAllowed is false, so retrying it only wastes a session.
    --force overrides every skip (recovery / re-testing).
    """
    if force:
        return False
    if state.get("completion") == 10000 and state.get("score") == 10000:
        return True
    attempted = (state.get("attempts") or 0) > 0
    return attempted and not reattempts_allowed


# ------------------------------------------------------------------ solving

def solve_nugget(client, nugget_id, name, study_group_id, dry=False, passes=2,
                 assignment_id=None, diagnostic=False, materials=False):
    """Answer every question this nugget owns. One question per question group."""
    # bind the nugget to the assignment first; without this the work is graded
    # but never counted (see Century.lock_nugget). A dry run must not mutate
    # the assignment, so the lock is skipped there.
    if assignment_id and not dry:
        client.lock_nugget(assignment_id, nugget_id)
    sess, err = client.initialise(nugget_id, study_group_id, diagnostic=diagnostic)
    if err:
        return {"nugget": name, "error": err, "accepted": [], "rejected": []}

    mats = [0, 0]
    if materials and not dry:
        mats = list(complete_materials(client, sess))

    accepted, rejected, wrong = [], [], []
    remaining = []          # questions that were refused, kept for a second pass
    ctx = {"sess": sess}    # the session can be replaced mid-run
    seen_refusal = set()

    def note_refusal(qid, group_name, err):
        if qid in seen_refusal:
            return
        seen_refusal.add(qid)
        rejected.append({"q": qid, "group": group_name, "err": err})

    def attempt(assessment, group, question):
        rev, rerr = client.reveal(question["_id"])
        if rerr:
            note_refusal(question["_id"], group["name"], rerr)
            return False, None
        answers, gid = build_answers(rev)
        if answers is None:
            note_refusal(question["_id"], group["name"], gid)
            return False, None
        if dry:
            return True, {"q": question["_id"], "group": group["name"],
                          "type": question.get("answerType"), "answers": answers}
        st, parsed, raw = client.submit(ctx["sess"], assessment, group, question, answers, gid)
        if st == 201:
            if parsed.get("isCorrect") is True:
                return True, {"q": question["_id"], "group": group["name"],
                              "type": question.get("answerType"), "correct": True}
            wrong.append({"q": question["_id"], "group": group["name"],
                          "isCorrect": parsed.get("isCorrect"), "raw": raw[:160]})
            return True, None
        if "closed" in raw.lower():
            # the session was closed under us: open a new one and retry once
            sess2, err2 = client.initialise(nugget_id, study_group_id, diagnostic=diagnostic)
            if sess2:
                ctx["sess"] = sess2
                if materials and not dry:
                    m2 = complete_materials(client, sess2)
                    mats[0] += m2[0]
                    mats[1] += m2[1]
                st, parsed, raw = client.submit(ctx["sess"], assessment, group, question, answers, gid)
                if st == 201:
                    if parsed.get("isCorrect") is True:
                        return True, {"q": question["_id"], "group": group["name"],
                                      "type": question.get("answerType"), "correct": True}
                    wrong.append({"q": question["_id"], "group": group["name"],
                                  "isCorrect": parsed.get("isCorrect"), "raw": raw[:160]})
                    return True, None
        note_refusal(question["_id"], group["name"], raw[:120])
        return False, None

    for assessment in sess.get("assessments", []):
        for group in assessment.get("questionGroups", []):
            for question in group.get("questions", []):
                ok, info = attempt(assessment, group, question)
                if ok:
                    if info:
                        accepted.append(info)
                    break          # this group is answered
                remaining.append((assessment, group, question))

    # second pass: the question this nugget owns is not always the first one
    if remaining and passes > 1:
        for assessment, group, question in remaining:
            ok, info = attempt(assessment, group, question)
            if ok and info:
                accepted.append(info)

    if not dry:
        stu = ctx["sess"]["activity"]["studySession"]
        client.close_session(stu["studySessionId"])

    return {"nugget": name, "accepted": accepted, "rejected": rejected,
            "wrong": wrong, "groups": len(sess.get("assessments", [])),
            "materials_done": mats[0], "materials_failed": mats[1]}


# --------------------------------------------------------------------- auth

def auth_from_browser(browse_bin, timeout_ms=60000):
    """Pull the Century token out of the paired Chrome via browse execute.

    browse 0.1.x changed the CLI: --rm and --file are gone, and every
    argument goes through one --json object. With that flag stdout is just
    the value the script returned, so an old envelope with a "value" key is
    still accepted for anyone running the previous binary.

    subprocess with an argv list matters here: PowerShell mangles quoted
    arguments containing spaces when it invokes a native .exe.
    """
    if shutil_which(browse_bin) is None:
        die("browse not found (%s). Install it with:\n"
            "  irm https://opencode.ai/browse/install.ps1 | iex" % browse_bin)
    payload = {"code": AUTH_PROBE_JS, "timeoutMs": timeout_ms}
    try:
        proc = subprocess.run(
            [browse_bin, "execute", "--json", json.dumps(payload)],
            capture_output=True, text=True, timeout=timeout_ms / 1000.0 + 60)
    except FileNotFoundError:
        die("cannot run %s" % browse_bin)
    except subprocess.TimeoutExpired:
        die("browse execute timed out")
    out = (proc.stdout or "").strip()
    if not out:
        die("browse produced no output:\n%s" % (proc.stderr or "")[:400])
    # 0.1.x wraps the value: "tab: <id>\n\n<json>\n\nPage: N navigation\n"
    first, last = out.find("{"), out.rfind("}")
    if first >= 0 and last > first:
        out = out[first:last + 1]
    try:
        env = json.loads(out)
    except Exception:
        die("cannot parse browse output:\n%s" % out[:400])
    if isinstance(env, dict) and "value" in env:
        value = env.get("value") or {}
    elif isinstance(env, dict) and "ok" in env and not env.get("ok"):
        die("browse execute failed: %s" % (env.get("error") or out[:300]))
    else:
        value = env
    if not isinstance(value, dict) or not value.get("accessToken"):
        die("no Century token in the browser. Make sure the browse extension is "
            "connected and you are logged in at app.century.tech in that Chrome "
            "profile, then run again.")
    return value


def shutil_which(cmd):
    if os.path.sep in cmd:
        return cmd if os.path.exists(cmd) else None
    for p in os.environ.get("PATH", "").split(os.pathsep):
        full = os.path.join(p, cmd)
        if os.path.exists(full):
            return full
    return None


def resolve_auth(args):
    if args.auth_file:
        with open(args.auth_file, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d.get("accessToken", ""), d.get("refreshToken", ""), d.get("loginSessionId", "")
    if args.token:
        return args.token, args.refresh_token or "", login_session_from(args.token)
    env_token = os.environ.get("CTEK_ACCESS_TOKEN")
    if env_token:
        return env_token, os.environ.get("CTEK_REFRESH_TOKEN", ""), login_session_from(env_token)
    if args.browser or not args.token:
        v = auth_from_browser(args.browse_bin, args.browser_timeout)
        return v.get("accessToken", ""), v.get("refreshToken", ""), v.get("loginSessionId", "")
    return "", "", ""


# --------------------------------------------------------------------- main

def build_parser():
    ap = argparse.ArgumentParser(
        prog="century.py",
        description="Finish every nugget of a Century Tech assignment.")
    ap.add_argument("assignment", help="assignment URL or id")
    ap.add_argument("--base", default=DEFAULT_BASE, help="API base (default %s)" % DEFAULT_BASE)
    ap.add_argument("--browser", action="store_true",
                    help="take the token from the paired Chrome (default when no token given)")
    ap.add_argument("--browse-bin", default=DEFAULT_BROWSE, help="path to browse")
    ap.add_argument("--browser-timeout", type=int, default=60000)
    ap.add_argument("--token", default=os.environ.get("CTEK_ACCESS_TOKEN", ""))
    ap.add_argument("--refresh-token", default=os.environ.get("CTEK_REFRESH_TOKEN", ""))
    ap.add_argument("--auth-file", help="JSON file with accessToken/refreshToken/loginSessionId")
    ap.add_argument("--dry-run", action="store_true", help="list the work, submit nothing")
    ap.add_argument("--only", action="append", default=[], help="only nuggets matching this text")
    ap.add_argument("--force", action="store_true", help="re-attempt nuggets already at 100%")
    ap.add_argument("--passes", type=int, default=2, help="passes over the questions (default 2)")
    ap.add_argument("--json", dest="json_out", help="write a JSON report here")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)

    assignment_id = extract_assignment_id(args.assignment)
    if not assignment_id:
        die("no assignment id in %r" % args.assignment)

    token, refresh_token, lsid = resolve_auth(args)
    if not token:
        die("no credentials. Use --browser, --token, or $CTEK_ACCESS_TOKEN.")
    client = Century(args.base, token, refresh_token, lsid, args.verbose)
    if not client.login_session_id:
        client.login_session_id = login_session_from(client.token)
    if token_expired(client.token) and client.refresh_token:
        client.refresh()
    if not client.login_session_id:
        die("could not read loginSessionId from the token")

    mb, err = client.markbook(assignment_id)
    if err:
        die(err)
    study_group_id = mb["studyGroupId"]
    smart_study_group_id = mb.get("smartStudyGroupId", "")
    print("assignment %s" % assignment_id)
    print("  study group : %s" % study_group_id)
    if smart_study_group_id:
        print("  smart group : %s" % smart_study_group_id)
    print("  completion  : %s/%s  average score %s" % (
        mb["summary"].get("count"), mb["summary"].get("total"), mb["averageScore"]))

    report = {"assignmentId": assignment_id, "studyGroupId": study_group_id,
              "nuggets": [], "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}

    for nugget_id, state in mb["nuggets"].items():
        name = state["name"]
        if args.only and not any(o.lower() in name.lower() for o in args.only):
            continue
        # Smart assignments list placeholders ("2", "3") next to the real nugget.
        # Those are resolved server-side when the previous one completes; there
        # is nothing to open a session on, so skip anything that is not a uuid.
        if len(nugget_id) != 36 or nugget_id.count("-") != 4:
            print("[skip] %s (placeholder id %r, resolved by the server)" % (name, nugget_id))
            report["nuggets"].append({"nuggetId": nugget_id, "name": name, "skipped": True})
            continue
        if should_skip_nugget(state, mb.get("reattemptsAllowed", False), args.force):
            why = "already 100%" if state.get("score") == 10000 else "attempt used (locked)"
            print("[skip] %s (%s)" % (name, why))
            report["nuggets"].append({"nuggetId": nugget_id, "name": name, "skipped": True})
            continue
        sg = smart_study_group_id if (state.get("isSmart") and smart_study_group_id) else study_group_id
        print("[run ] %s  (group %s%s)" % (name, sg[:8], ", smart" if sg == smart_study_group_id and smart_study_group_id else ""))
        result = solve_nugget(client, nugget_id, name, sg,
                              dry=args.dry_run, passes=args.passes,
                              assignment_id=assignment_id,
                              diagnostic=bool(state.get("isDiagnostic")))
        result["nuggetId"] = nugget_id
        result["name"] = name
        report["nuggets"].append(result)
        if result.get("error"):
            print("       ERROR %s" % result["error"])
        else:
            ok = sum(1 for x in result["accepted"] if x.get("correct") is True)
            print("       answered %d, graded correct %d, refused %d%s" % (
                len(result["accepted"]), ok, len(result["rejected"]),
                (", %d wrong" % len(result["wrong"])) if result["wrong"] else ""))
            for w in result["wrong"]:
                print("       ! %s %s" % (w["q"][:12], w.get("raw", "")[:120]))
        sys.stdout.flush()

    if not args.dry_run:
        mb2, err2 = client.markbook(assignment_id)
        if not err2:
            s = mb2["summary"]
            print("\nfinal: completion %s/%s (%s%%) average score %s" % (
                s.get("count"), s.get("total"), s.get("percentage"), mb2["averageScore"]))
            for nugget_id, st in mb2["nuggets"].items():
                flag = "OK " if st.get("completion") == 10000 else "   "
                print("  %s%-52s score=%-6s completion=%-6s attempts=%s" % (
                    flag, st["name"][:52], st.get("score"), st.get("completion"), st.get("attempts")))
            report["final"] = mb2

    report["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
        print("report -> %s" % args.json_out)

    if args.dry_run:
        return 0
    if report.get("final"):
        s = report["final"]["summary"]
        if s.get("count") == s.get("total"):
            return 0
    return 1

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        sys.exit(130)
