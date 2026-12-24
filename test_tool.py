#!/usr/bin/env python3
"""
test_tool.py - offline checks for century.py.

No network, no credentials. Run:  python test_tool.py
"""

import base64
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import century  # noqa: E402

FAILURES = []


def check(name, got, want):
    if got == want:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s\n       got  %r\n       want %r" % (name, got, want))
        FAILURES.append(name)


def fake_jwt(payload):
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return "h." + body + ".s"


print("assignment id")
check("full url", century.extract_assignment_id(
    "https://app.century.tech/learn/assignments/due/695d9c8c-5c41-4aa3-8c14-3ef0a30de849"),
    "695d9c8c-5c41-4aa3-8c14-3ef0a30de849")
check("path", century.extract_assignment_id("/learn/assignments/due/695d9c8c-5c41-4aa3-8c14-3ef0a30de849"),
    "695d9c8c-5c41-4aa3-8c14-3ef0a30de849")
check("bare uuid", century.extract_assignment_id("695d9c8c-5c41-4aa3-8c14-3ef0a30de849"),
    "695d9c8c-5c41-4aa3-8c14-3ef0a30de849")
check("garbage", century.extract_assignment_id("not an id"), None)

print("token helpers")
tok = fake_jwt({"sub": "u1", "exp": int(time.time()) + 600,
                "context": {"loginSessionId": "ls-123"}})
check("loginSessionId", century.login_session_from(tok), "ls-123")
check("expired token", century.token_expired(fake_jwt({"exp": int(time.time()) - 10})), True)
check("live token", century.token_expired(fake_jwt({"exp": int(time.time()) + 600})), False)
check("no exp", century.token_expired(fake_jwt({"sub": "u"})), False)

print("answer keys")
one = {"answerGroups": [{"id": "grp-1", "correctAnswerIds": ["opt-a", "opt-b"]}]}
check("one-correct", century.build_answers(one), (["opt-a", "opt-b"], "grp-1"))

match = {"answerGroups": [{"id": "grp-2", "answers": [
    {"id": "prompt-1", "correctPossibleAnswerIds": ["opt-x"]},
    {"id": "prompt-2", "correctPossibleAnswerIds": ["opt-y"]}]}]}
check("matching", century.build_answers(match), ([
    {"answerGroupAnswerId": "prompt-1", "possibleAnswerId": "opt-x"},
    {"answerGroupAnswerId": "prompt-2", "possibleAnswerId": "opt-y"}], "grp-2"))

exact = {"answerGroups": [{"id": "grp-3", "answers": [
    {"id": "prompt-1", "exactInput": ["iron + copper sulfate"]}]}]}
check("exact-answer", century.build_answers(exact), (["iron + copper sulfate"], "grp-3"))

exact2 = {"answerGroups": [{"id": "grp-4", "answers": [
    {"id": "prompt-1", "exactInput": []},
    {"id": "prompt-2", "exactInput": ["20 ", "twenty "]}]}]}
check("exact-answer in a later answer entry", century.build_answers(exact2), (["20 "], "grp-4"))

multi = {"answerGroups": [{"id": "grp-5", "correctAnswerIds": ["opt-1", "opt-3"]}]}
check("multi-select keeps every correct id", century.build_answers(multi),
      (["opt-1", "opt-3"], "grp-5"))

shuffled = {"answerGroups": [{"id": "grp-6", "answers": [
    {"id": "aaa", "correctPossibleAnswerIds": ["opt-z"]},
    {"id": "bbb", "correctPossibleAnswerIds": ["opt-a"]}]}]}
check("matching pairs are keyed by answer id, not position",
      century.build_answers(shuffled),
      ([{"answerGroupAnswerId": "aaa", "possibleAnswerId": "opt-z"},
        {"answerGroupAnswerId": "bbb", "possibleAnswerId": "opt-a"}], "grp-6"))

check("no key", century.build_answers({"answerGroups": [{"id": "g"}]}), (None, "reveal has no correctAnswerIds"))
check("no possible answers", century.build_answers(
    {"answerGroups": [{"id": "g", "answers": [{"id": "p"}]}]}),
    (None, "reveal has no correctPossibleAnswerIds"))
check("empty reveal", century.build_answers({}), (None, "reveal has no correctAnswerIds"))

print("submit payload")
captured = {
    "action": "answer",
    "answerId": "5e9eae1d02d19bafa6a8163e",
    "answerGroupId": "ceb8154a-8182-4511-a55d-8d4c7ded599b",
    "answers": ["5e9eae1d02d19bafa6a8163e"],
    "assessmentId": "e7a56a63-6760-4704-a3aa-27d8068426b2",
    "courseId": "5af46593-b1ac-4f06-b83f-ec124b289435",
    "locale": "en-GB",
    "loginSessionId": "b8a28820783f3e8a6ed57b80615db5531e61ac01d1a38e130720c86d802711b9",
    "nuggetId": "47a89161-77fe-4fa8-840c-0580ca4ff68c",
    "questionGroupId": "f754bfd2-62f3-4197-be8e-20b6f1a831f7",
    "questionId": "f6df3a1c-4850-4553-b7ab-c06ddef1ba17",
    "strandId": "e82a2f51-ca23-4577-b34a-4c47db5f7483",
    "studySessionId": "6af7db9021f4b51ce45e81f9",
}
KEYS = sorted(captured.keys())
check("payload key set", KEYS, sorted([
    "action", "answerId", "answerGroupId", "answers", "assessmentId", "courseId",
    "locale", "loginSessionId", "nuggetId", "questionGroupId", "questionId",
    "strandId", "studySessionId"]))

# the tool builds the same body from the same inputs
answers, gid = century.build_answers({"answerGroups": [
    {"id": captured["answerGroupId"], "correctAnswerIds": [captured["answerId"]]}]})
check("built answers", answers, [captured["answerId"]])
check("built answerGroupId", gid, captured["answerGroupId"])

print("tool surface")
flags = set()
for action in century.build_parser()._actions:
    flags.update(action.option_strings)
for flag in ["--dry-run", "--force", "--only", "--json", "--browser", "--auth-file",
             "--token", "--refresh-token", "--passes", "--base", "--verbose",
             "--browse-bin", "--browser-timeout"]:
    check("flag %s" % flag, flag in flags, True)
check("module exposes main", callable(century.main), True)
check("module exposes solve_nugget", callable(century.solve_nugget), True)
check("module exposes build_answers", callable(century.build_answers), True)
check("module exposes should_skip_nugget", callable(century.should_skip_nugget), True)

print("markbook skip rules")
check("skip perfect", century.should_skip_nugget(
    {"completion": 10000, "score": 10000, "attempts": 1}, False), True)
check("skip attempted locked (completion below 100%)", century.should_skip_nugget(
    {"completion": 7500, "score": 10000, "attempts": 1}, False), True)
check("skip attempted locked (score below 100%)", century.should_skip_nugget(
    {"completion": 9200, "score": 8400, "attempts": 1}, False), True)
check("run fresh nugget", century.should_skip_nugget(
    {"completion": 0, "score": 0, "attempts": 0}, False), False)
check("run attempted nugget when reattempts allowed", century.should_skip_nugget(
    {"completion": 9200, "score": 8400, "attempts": 1}, True), False)
check("--force overrides a perfect skip", century.should_skip_nugget(
    {"completion": 10000, "score": 10000, "attempts": 1}, False, True), False)

# ------------------------------------------------------------------ live loop
# A fake Century API on localhost. The tool's own solve loop runs against it:
# session -> reveal -> submit -> close, with the real request bodies.
print("solve loop against a fake API")
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

OWNED = "q-owned"
REFUSED = "q-refused"
GRID = "grp-grid"
SESSION = {"studySessionId": "ss-1", "courseId": "course-1", "strandId": "strand-1"}
SEEN = {"submits": [], "reveals": [], "closed": 0, "init": 0}


def fake_session():
    return {
        "nugget": {"_id": "nugget-1", "name": "Fake Nugget"},
        "activity": {"studySession": SESSION, "questions": [], "overallResult": None},
        "assessments": [{
            "_id": "assess-1",
            "name": "Fake Assessment",
            "questionGroups": [{
                "_id": GRID,
                "name": "Grid",
                "questions": [
                    # the owned question is not always the first one in the group
                    {"_id": REFUSED, "answerType": "multi-one-correct"},
                    {"_id": OWNED, "answerType": "multi-one-correct"},
                ],
            }],
        }],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/content/v2/questions/FALLBACK":
            self._send(200, {"_id": "FALLBACK", "answerType": "multi-one-correct",
                             "answerGroups": [{"id": "grp-f", "correctAnswerIds": ["opt-f"]}]})
            return
        if self.path.startswith("/content/v2/questions/reveal/"):
            qid = self.path.rsplit("/", 1)[-1]
            SEEN["reveals"].append(qid)
            if qid == "FALLBACK":
                self._send(404, {"status": 404, "message": "no reveal route"})
            elif qid == OWNED:
                self._send(200, {"_id": qid, "answerType": "multi-one-correct",
                                 "answerGroups": [{"id": GRID, "correctAnswerIds": ["opt-right"]}]})
            else:
                self._send(200, {"_id": qid, "answerType": "multi-one-correct",
                                 "answerGroups": [{"id": GRID, "correctAnswerIds": ["opt-wrong"]}]})
            return
        self._send(404, {"error": "nope"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode() or "{}")
        if self.path == "/alexandria/v1/study-session/initialise":
            SEEN["init"] += 1
            self._send(201, fake_session())
            return
        if self.path == "/alexandria/v1/study-session/question-answered":
            SEEN["submits"].append(body)
            if body.get("questionId") == OWNED:
                self._send(201, {"isCorrect": True, "answerId": body.get("answerId")})
            else:
                self._send(400, {"status": 400,
                                 "message": "cannot modify question group %s" % GRID})
            return
        if self.path == "/alexandria/v1/study-session/document-completed":
            SEEN["doc_completed"] = SEEN.get("doc_completed", 0) + 1
            SEEN.setdefault("doc_bodies", []).append(body)
            self._send(201, {"ok": True})
            return
        if self.path.endswith("/closed"):
            # the real API answers 404 for POST here; mirror that so the test
            # would catch a regression back to the wrong verb
            self._send(404, {"status": 404,
                             "message": "Cannot POST " + self.path})
            return
        self._send(404, {"error": "nope"})

    def do_PUT(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if self.path.endswith("/closed"):
            SEEN["closed"] += 1
            self._send(200, [])
            return
        self._send(404, {"error": "nope"})


server = HTTPServer(("127.0.0.1", 0), Handler)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

client = century.Century(base="http://127.0.0.1:%d" % port,
                         token="tok", refresh_token="", login_session_id="ls-1")

rev, rerr = client.reveal("FALLBACK")
check("reveal falls back to /content/v2/questions/{id}", rerr, None)
check("fallback reveal builds the answer", century.build_answers(rev)[0], ["opt-f"])
SEEN["reveals"].clear()

print("course materials completion")
mat_sess = {
    "activity": {"studySession": {"studySessionId": "ss-1", "userId": "u-1",
                                  "courseId": "c-1", "strandId": "st-1",
                                  "nuggetId": "n-1"}},
    "data": {"navigation": [
        {"type": "fragment", "content": {"fragmentId": "frag-1", "documents": [
            {"id": "doc-1"}, {"id": "doc-2"}]}},
        {"type": "assessment", "content": {"questionGroups": []}},
    ]},
}
mats = century.complete_materials(client, mat_sess)
check("complete_materials count", mats, (2, 0))
check("document-completed called per document", SEEN.get("doc_completed"), 2)
check("document-completed percentComplete", SEEN["doc_bodies"][0].get("percentComplete"), 10000)
check("document-completed fragmentId", SEEN["doc_bodies"][0].get("fragmentId"), "frag-1")
check("document-completed documentId", SEEN["doc_bodies"][1].get("documentId"), "doc-2")
check("document-completed courseId", SEEN["doc_bodies"][0].get("courseId"), "c-1")
check("document-completed studySessionId", SEEN["doc_bodies"][0].get("studySessionId"), "ss-1")

result = century.solve_nugget(client, "nugget-1", "Fake Nugget", "sg-1", dry=False, passes=2)

check("initialise called", SEEN["init"] >= 1, True)
check("session closed", SEEN["closed"], 1)
check("reveal tried for both questions", sorted(set(SEEN["reveals"])), sorted([OWNED, REFUSED]))
check("refused question retried on the second pass", SEEN["reveals"].count(REFUSED) >= 2, True)
check("one accepted answer", len(result["accepted"]), 1)
check("accepted question is the owned one", result["accepted"][0]["q"], OWNED)
check("accepted answer graded correct", result["accepted"][0]["correct"], True)
check("the other question was refused", len(result["rejected"]) + len(result["wrong"]), 1)
check("no wrong answers", len(result["wrong"]), 0)

owned_submit = [s for s in SEEN["submits"] if s.get("questionId") == OWNED][0]
check("submit action", owned_submit["action"], "answer")
check("submit answerId", owned_submit["answerId"], "opt-right")
check("submit answers array", owned_submit["answers"], ["opt-right"])
check("submit answerGroupId", owned_submit["answerGroupId"], GRID)
check("submit assessmentId", owned_submit["assessmentId"], "assess-1")
check("submit questionGroupId", owned_submit["questionGroupId"], GRID)
check("submit loginSessionId", owned_submit["loginSessionId"], "ls-1")
check("submit courseId", owned_submit["courseId"], "course-1")
check("submit strandId", owned_submit["strandId"], "strand-1")
check("submit studySessionId", owned_submit["studySessionId"], "ss-1")
check("submit locale", owned_submit["locale"], "en-GB")
check("submit nuggetId", owned_submit["nuggetId"], "nugget-1")
check("submit payload key count", len(owned_submit), 13)

# dry run must not submit anything
SEEN["submits"] = []
result_dry = century.solve_nugget(client, "nugget-1", "Fake Nugget", "sg-1", dry=True, passes=2)
check("dry run submits nothing", len(SEEN["submits"]), 0)
check("dry run still finds the answers", len(result_dry["accepted"]), 1)
check("dry run does not close the session", SEEN["closed"], 1)

print("course helpers")
import course as course_mod
check("course complete", course_mod.is_complete({"completion": 10000, "score": 10000}), True)
check("course incomplete (low completion)", course_mod.is_complete(
    {"completion": 833, "score": 10000}), False)
check("course incomplete (low score)", course_mod.is_complete(
    {"completion": 10000, "score": 8077}), False)
check("course study-group id from url", course_mod.extract_uuid(
    "https://app.century.tech/learn/my-courses/study-groups/128e1b5b-2fc7-4e8a-93d2-13d3055d8759"),
    "128e1b5b-2fc7-4e8a-93d2-13d3055d8759")

server.shutdown()

print("")
if FAILURES:
    print("%d FAILED: %s" % (len(FAILURES), ", ".join(FAILURES)))
    sys.exit(1)
print("all checks passed")
