# Ben Zhang (jzhang2789)

My part of Viva was the backend core: the database, the ingestion pipeline that turns an uploaded zip
into a stored, scrubbed repo, the Feature Graph extractor, the repo API, and the security work (eval
cases s01-s04, the threat model, the history scan). I also own the spec's *Changes since the first
version* and the Dec 8 checklist.

## What I built

| Task | What | MR | State (Dec 6) |
|---|---|---|---|
| B-1 | `app/db.py`, `app/models.py`: the 16 must-have tables, enums, cascades, and Alembic `0001_initial`, tested on SQLite and checked against MySQL DDL (F8) | !8 | merged |
| B-2 | `get_lines` and `verify_citation` (§4.2), the check every model citation must pass, with edge cases: out of range, a symbol only inside a comment, a missing file | !9 | merged |
| B-4 | Safe unzip (no extraction to disk; limits on files, entries and total size, F9 and F16) and the `detect-secrets` scrub | !11 | merged |
| B-4 | The worker: claims a queued repo with `FOR UPDATE SKIP LOCKED` (F7), scrubs every file, stores only scrubbed text, deletes the zip | !14 | merged |
| B-3 | `POST /repos`, `GET /repos`, `GET /repos/{id}`: upload limits checked while the body streams, ownership through `get_owned_repo` | !21, !27 | merged |
| B-6 | Feature list, graph, file lines, repo delete (status checked on a locked row) and the assignment spec upload (scrubbed like the zip) | !25 | merged |
| B-3 | Mount the repos router in `app/main.py`, with a test against the real app | !35 | open |
| B-5 | The Feature Graph extractor with `ast`: symbols, entry points, call edges, features by BFS | !10 | open |
| B-7 | Security eval cases s01-s04: prompt injection through a repo file, the spec and an answer, and planted secrets | !26 | open (on Arjun's !20) |
| B-7 | Fixes for misses found by the answer keys | none yet | Vincent's key needed no fixes; waiting for Saeed's key |
| B-8 | `docs/threat-model.md` | !28 | open |
| B-9 | Spec *Changes since*; full-history secret scan (results in threat model section 5.1); this document | !33, this MR | open |

I also reviewed teammates' MRs, including V-2 auth (!30), V-4 mastery (!31) and Vincent's answer key
(!34). For !34 I ran his key against my extractor before approving.

## AI sessions

I used Claude Code for all of my work. A hook records every session in `ai_log/` (one file per
exchange, named by date and session id). The Dec 2 and Dec 3 logs are on `main`; the Dec 4-6 logs go
in through a separate ai-logs MR.

| Day | What the sessions covered |
|---|---|
| Dec 2 | Reading the spec and workplan, B-1 models and migration, B-2 citations, the first parts of B-4 and B-5 that did not depend on anyone else's code, and setting up the local commands I used for the rest of the project (`/ship`, `/address`, `/review`) |
| Dec 2 evening | Addressing the first review comments, in stack order across db-models, citations, graph-extract and ingest-core |
| Dec 3 | The worker (B-4 part 2) and a CI secret-detection finding on !11: test keys written as literal strings. They were fakes, so I rebuilt them from fragments at run time (F10) |
| Dec 4-6 | Upload, graph and spec endpoints, the chunked-upload fix, the security cases, the threat model, the history scan, the spec changes, reviews, and this document |

I used no other AI tool, so there are no exported logs in `docs/`.

## How I checked the AI's work

I treated what Claude wrote as a draft from a fast colleague: nothing went into an MR before I had
read the diff, and I relied on checks that would fail if the code were wrong, not on how it read.

- **Tests that fail when the defence fails.** Each security case has a test that makes its attack
  succeed (a feature name that obeys the injected comment, a skipped scrub, a leak in the model log)
  and checks that the case then fails. A check that cannot fail proves nothing.
- **Answer keys written by people.** The extractor is tested against keys my teammates wrote by hand
  from their own code (`tests/test_answer_keys.py`): every entry point, every edge, and no wrong
  edges. Vincent's 35 entry points and 126 edges all match.
- **Testing the real thing.** Several times a passing test turned out to test the wrong thing, and I
  changed it:
  - The chunked-upload test passed through `TestClient`, which reads the whole body before the app
    runs, so it could not show the early cut-off. The test now drives the ASGI app directly.
  - The repos routes were tested on a separate app, so nobody noticed they were never mounted in the
    real one (!35).
  - Vincent found that s04 searched a model log shared by every past run, so an old leak would fail it
    forever and old lines would hide an empty run. It now reads only its own run's part.
- **MySQL, not just SQLite.** The row lock for repo delete is checked by compiling the query for
  MySQL, since SQLite ignores `FOR UPDATE` (F8).
- **Secrets.** Before every push: a scan of every commit on the branch, a check that all commit emails
  are mine, and my own read of the diff. CI secret detection and SAST run on every push, every SAST
  finding on `main` is explained in the threat model, and a full-history scan found no real secret.
- **Review.** Every MR goes through a teammate's review, and I answered every comment with either a
  fix and the commit, or the reason it would not change.
