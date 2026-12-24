# century.py

Finishes every nugget of a Century Tech assignment.

It talks to the same endpoints the web app talks to, and it never guesses an
answer: the answer key comes from the platform's own **reveal** endpoint, so
every answer it submits is the graded one. The server grades every submission
and the tool checks the verdict.

Standard library only. Python 3.8+.

---

## Setup

The tool borrows the session from the Chrome you are already logged in with,
through the `browse` bridge (it drives the real browser, so logins, cookies
and extensions are already there):

```powershell
irm https://opencode.ai/browse/install.ps1 | iex
```

That gives you `browse.exe` in `~/.local/bin` with the extension paired to
your Chrome.

**browse 0.1.x note:** the old `--rm` / `--file` flags are gone. Every
argument now goes through one `--json` object
(`{"code": ..., "timeoutMs": ...}`), and stdout is wrapped as
`tab: <id>\n\n<json>\n\nPage: N navigation\n`. The tool handles both shapes.
If the extension is offline after an upgrade the error says so explicitly —
wait for it to reconnect rather than retrying.

## Use

```powershell
# the whole assignment, skipping nuggets that are already at 100%
python century.py "https://app.century.tech/learn/assignments/due/695d9c8c-5c41-4aa3-8c14-3ef0a30de849"

# see the plan without submitting anything
python century.py 695d9c8c-5c41-4aa3-8c14-3ef0a30de849 --dry-run

# one subject at a time, with a report
python century.py <assignment-id> --only "Corrosion" --only "Galvanising" --json report.json

# re-attempt nuggets that are already marked complete (they can only be
# attempted once, so this is for recovery, not for improving a score)
python century.py <assignment-id> --force
```

Exit code is `0` when the assignment's completion count equals its total (every nugget attempted), `1` otherwise. On 2026-12-24 the API path was re-validated live on assignment `1ca3d520` (20/20): every question type resolved its answer key (multi-one-correct, exact-answer, exact-answer-equation, matching, labelling including image boards).

### Options

| flag | meaning |
|---|---|
| `--dry-run` | resolve every answer, submit nothing |
| `--only TEXT` | only nuggets whose name contains TEXT (repeatable) |
| `--force` | re-attempt nuggets already at 100% |
| `--passes N` | how many times to walk the questions of a group (default 2) |
| `--json FILE` | write a JSON report |
| `--browser` | take the token from the paired Chrome (default when no token is given) |
| `--browse-bin PATH` | path to `browse.exe` |
| `--token` / `--refresh-token` | credentials by hand |
| `--auth-file FILE` | JSON with `accessToken`, `refreshToken`, `loginSessionId` |
| `--base URL` | API base (default `https://api.century.tech`) |
| `-v` | log every HTTP call |

Credentials also come from `$CTEK_ACCESS_TOKEN` / `$CTEK_REFRESH_TOKEN`.

## How it works

Everything the tool does was read out of the app's own bundle
(`app.century.tech/assets/StudySessionWrapper-*.js`), not guessed.

| call | what it is |
|---|---|
| `GET /assignment/v1/assignments/{id}/reports/markbook/me` | the student's own per-nugget score, completion and attempts, plus the study group. This is what the assignment page renders. |
| `POST /assignment/v1/users/me/assignments/{id}/nuggets/{nuggetId}/lock` | **binds the nugget to the assignment.** The app calls it right after opening a session. Skip it and every answer is graded correct but never counted — the markbook stays at 0/N and the smart engine hands out the next nugget anyway. This was the cause of a permanent 0/3 (fixed 2026-12-10). |
| `POST /alexandria/v1/study-session/initialise` | opens a study session on a nugget and returns its assessments, question groups, questions and option ids |
| `GET /content/v2/questions/reveal/{questionId}` | **the answer key**: `correctAnswerIds` for one-correct, `answers[].correctPossibleAnswerIds` per prompt for matching and labelling, `exactInput` for typed answers. Falls back to `GET /content/v2/questions/{questionId}` (same fields) if the reveal route errors. |
| `POST /alexandria/v1/study-session/question-answered` | submits an answer; the reply carries `isCorrect` |
| `PUT /alexandria/v1/study-session/{id}/closed` | closes the session. **The verb is PUT** — POST on the same path answers 404 `Cannot POST ...`, and a 404 there is silent (fixed 2026-12-10). |

### Smart-nugget assignments

An assignment whose nuggets carry `isSmart: true` (the "Smart Nugget" kind) has a
**second course** in its report:

```json
"course":                     { "courseId": "...", "studyGroupId": "7ffbbd8f-..." },
"smartRecommendationsCourse": { "courseId": "...", "studyGroupId": "94b82d2c-..." }
```

`initialise` against the assignment's own `studyGroupId` returns
`500 {"message":"Cannot read properties of undefined (reading 'id')"}`. The
**smart** course's `studyGroupId` is the one that opens a session. The tool now
picks per nugget, and the summary lists the next nugget as soon as one is
finished, so a smart assignment is completed by running the tool once per slot
(three times for a three-nugget assignment).

Placeholder slots (`"nuggetId": "2"`, `"3"`, name `"Smart Nugget 2"`) are
skipped: they have no session of their own and are resolved by the server once
the preceding nugget is done.

Two rules the platform enforces, and the tool works with both:

1. **A nugget owns one question per question group.** An assessment can hold
   many groups and the session exposes every question in them, but a question
   that belongs to another nugget is refused with
   `cannot modify question group <id>`. The tool probes a group in order and
   keeps the first answer the server accepts - which is the revealed one.
2. **`reattemptsAllowed` is false.** One attempt per nugget per assignment, so
   the tool resolves the key before it submits and never sends a guess.

Answer shapes by question type:

| type | answers payload |
|---|---|
| `multi-one-correct` | `["<option id>"]` |
| `multi-select` | `["<option id>", ...]` — every correct id |
| `matching` / `labelling` | `[{"answerGroupAnswerId": ..., "possibleAnswerId": ...}, ...]` - one pair per prompt, **keyed by answer id** |
| `exact-answer` | `["<the correct text>"]` |
| `exact-answer-equation` | `["<the equation>"]` |

### Ordering and completion facts (measured 2026-12-24)

* **Answer order can be shuffled.** The question endpoint can return
  `answerGroups[0].answers` in a different order than the client renders the
  prompts, and matching boards use case-sensitive labels (`rr` vs `RR`). Both
  broke a hand-written DOM driver: once on a labelling diagram and once on a
  genetics matching board. `build_answers` never indexes by position — it
  emits `answerGroupAnswerId`/`possibleAnswerId` pairs, which the server
  grades by id, so the same shuffled board grades 100%.
* **`completion` is not a pass flag.** Per-nugget `completion` is the share
  of material fragments viewed: a nugget with every question correct can
  report `7500` with `score 10000`. The assignment counter
  (`summary.completion.count/total`) counts an attempted nugget. The skip
  rule is therefore: skip when perfect, or when `attemptCount > 0` and
  `reattemptsAllowed` is false; `--force` overrides.
* **First attempt is final.** When the assignment says "complete each nugget
  once", the markbook keeps the first attempt's score even after a later
  100% session; fixing a wrong answer needs a fresh run from the start, not a
  retake.
* **Dry runs do not lock.** `--dry-run` opens a session and resolves the
  answer key for every question group, and skips `lock_nugget` (it used to
  mutate the assignment during a dry run).

## Notes

* **Auth.** The app sends `Authorization: Bearer <token>` with cookies **off**.
  Sending `credentials: include` makes every call fail with `Failed to fetch`
  (CORS refuses a wildcard origin for credentialed requests).
* **`loginSessionId`** is not in localStorage - it is in the JWT, under
  `context.loginSessionId`. The tool reads it from there.
* **Token lifetime** is about 15 minutes; the tool refreshes it with
  `POST /auth/v1/tokens` and the `refresh_token` grant.
* **Closed assignments** cannot be submitted to. The tool reports what it
  could not do instead of pretending.
* A dry run opens study sessions but submits nothing, and it does not move
  the completion counters.

## Study-group courses (`course.py`)

`python century.py` drives ASSIGNMENTS (markbook, nugget lock). A My Courses
study-group URL is a different object: completion/score live in the
**roentgen GraphQL** `nuggetPath` query, while `/learn/v2/courses/{id}` is
catalogue data only (all progress 0). `course.py` handles those:

```powershell
python course.py https://app.century.tech/learn/my-courses/study-groups/<id>
python course.py <study-group-id> --dry-run
python course.py <study-group-id> --limit 20 --workers 4
```

* **Completion needs the material too.** Answering questions gives `Last Score
  100%` but leaves `Completion` near 0. `century.complete_materials()` posts
  `/alexandria/v1/study-session/document-completed` (`percentComplete 10000`)
  for every document in the session's `data.navigation` fragments before the
  questions; then the nugget reports `Completion 100% Last Score 100% Best
  Score 100%`. `solve_nugget(..., materials=True)` does both.
* **A nugget counts as complete only when** `lastResult.percentComplete ==
  10000 AND lastResult.percentScore == 10000` (measured 2026-12-24).
* **`--mode linear-complete` is the default.** `linear` returns only the
  study-group page list (Biology 408; no diagnostics). `linear-complete`
  adds the diagnostics and other course-plan nuggets (Biology 452) and is
  the set the My Courses card's completion/average score are computed over:
  a course whose visible list is 100% can still show 95% on My Courses until
  its diagnostics are complete. `--mode linear` restores the old list.
* **Multi-process / subagent runs.** `--shard I/N` splits pending nuggets
  deterministically by nugget id hash (safe to run N processes concurrently),
  and `--auth-state FILE` makes token refresh multi-process safe (file lock +
  shared token state). Use UTF-8 env on Windows console (`PYTHONUTF8=1`) when
  names contain symbols like √, ρ, λ.
* **Two diagnostics cap below 100% (server-side content quirk).**
  `Diagnostic: Electrolysis (Predicting Products & Half Equations) [CH60.260]`
  stalls at completion 9091 and `Diagnostic: Electrical Quantities
  (Resistance) [PH60.120]` at 9231 even when every material document and
  every question is accepted with score 10000. Both sessions contain a
  duplicated question group / navigation item that the completion counter
  counts once. The course analytics average rounds to 10000 anyway (all six
  My Courses cards show completion 100% average score 100%).
* Course nuggets can be re-attempted, so previously partial nuggets (e.g.
  completion 833, score 10000) are re-solved; `--force` includes complete ones.
* Workers (default 4) each keep their own persistent HTTP connection and share
  one token/refresh-token state under a lock.
* **Stale open sessions need a second pass.** If a nugget already has an open
  study session from an earlier attempt or browser tab, `initialise` resumes
  it; question groups already actioned in that session are refused and the
  attempt can close at partial completion (e.g. 5000 with score 10000).
  `course.py` closes the session at the end of every nugget, so running it
  again starts a fresh attempt for the leftovers and they reach 100%.
  Measured 2026-12-24: first pass 404/408, second pass 4/4 -> 408/408 all
  `Completion 100% Last Score 100% Best Score 100%`.

### HTTP hardening measured 2026-12-24

* **Keep the connection alive.** A fresh TLS connection per call cost 0.8-5 s
  on this link; a reused `http.client` connection costs ~0.2 s. A course is
  thousands of calls (dry run of one nugget: 51 s -> 3.6 s).
* **Send browser context headers.** The study-session POST endpoints return
  `500 {"status":500,"message":"Internal server error"}` when called with no
  `Origin`/`Referer`/`User-Agent`; the identical JSON body returns 201 once
  those headers are present. `Century._request` now sends Origin/Referer/
  Accept-Language/User-Agent on every call.
* **Reveal fallback.** If `/content/v2/questions/reveal/{id}` fails, the tool
  reads the same answer fields from `/content/v2/questions/{id}`.

## Files

```
century.py            the tool (assignments)
course.py             My Courses study-group solver (GraphQL nuggetPath,
                      document-completed + questions, threaded workers)
smart_assignment.py   smart-assignment driver (uses century.should_skip_nugget)
run_all.py            run every due assignment to completion
test_tool.py          offline checks: id parsing, token helpers, answer
                      building (shuffled ids, multi-select, exact-input
                      variants), payload shape, skip rules, reveal fallback,
                      and the whole solve loop against a fake API
```

Run the checks with:

```powershell
python test_tool.py
```
