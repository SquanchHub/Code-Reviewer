# `backend/app/services/`

The business logic that sits between the routers and the ORM. Services take an `AsyncSession` and return ORM objects or result schemas. They raise `QnaError` subclasses (`common/exceptions.py`), and they **flush but never commit**: the calling router commits, or `get_db` does (see `routers/README.md` gotcha 1). The exceptions are `bootstrap.py`, which runs outside any request, opens its own sessions and commits them itself, and RAG ingestion (`rag/ingestion.py`), whose background runs do the same and whose `start_run` commits the run row before queueing it. `__init__.py` is empty.

`scripts/seed_demo.py` uses the HTTP API through `httpx`, so it doesn't import these modules. It goes through the same routers and services as real traffic.

| File | Responsibility | Called from |
|---|---|---|
| `qa_service.py` | categories, questions, posts, accept, close/reopen, response serializers | `routers/qa.py` |
| `auth_service.py` | password hashing, RS256 JWTs, user lookup, NetID user creation, roster to access sync | `routers/auth.py`, `common/dependencies.py`, `routers/admin.py` (`hash_password`), `bootstrap.py` |
| `roster_service.py` | Canvas CSV roster parsing and JSON row import: upserts plus deactivating anyone absent | `routers/admin.py` roster endpoints |
| `staff_service.py` | staff CSV: create accounts and grant STAFF immediately | `routers/admin.py` staff upload |
| `bootstrap.py` | create the first admin from env vars; keep the `grader` admin account in sync | `main.py` lifespan (`main.py:24`) |
| `rag/` | RAG course materials: resources and snapshots, ingestion profiles and runs (T4), see below | `routers/rag.py`, `main.py` lifespan |

## `qa_service.py`

- **Serializers** (`qa_service.py:19-71`): `display_name()` (display name, then username, then NetID, then `"Unknown"`), `author_summary`, `serialize_post`, `serialize_question_summary` and `serialize_question_detail`. These dicts are what the `QuestionSummary`/`QuestionDetail`/`PostResponse` schemas validate. Since T5 they take a keyword-only `viewer_is_staff`. They are null-safe for AI posts (`author: null`), add citations, `ai_pending` and, for staff only, the hide fields and `ai_attempt`, and omit hidden posts for everyone else, including from `post_count` and `has_accepted_answer` (design-rag.md §6.1, §6.10). A question with no attempt row is not pending.
- **Loading:** `_question_load_options()` (`:74-81`) eager-loads the author, `closed_by`, categories, and posts together with each post's author and `accepted_by`, using `selectinload`. `_get_question()` (`:153-170`) adds `populate_existing=True`, because several write paths fetch the same question twice in one request, and the comment there explains why the second fetch must not reuse the stale `posts` collection. Every query is scoped by **both** `question_id` and `course_id`, so a question ID from another course returns 404.
- **Categories:** `list_categories` sorts by name. `create_category` returns 409 on a duplicate name (`:99-107`). `update_category` has **no** duplicate check (`:129-132`; see `schemas/README.md` gotcha 3). `delete_category`.
- **Questions:** `create_question` checks that every `category_id` belongs to the course and returns 404 listing any that don't (`:206-216`). It then inserts the question and its category links. `list_questions` (`:172-196`) filters by category through a join, by `status`, and by `q` using `LIKE '%q%'` on the title or body, newest first, with no pagination.
- **Posts:** `create_post` returns 409 if the question is closed, and stores whatever `author_role` the router passes in (`:241-269`). `set_post_accepted` (`:272-309`) only accepts `ANSWER` posts and allows at most one accepted post per question, un-accepting any other. Un-accepting clears `accepted_by` and `accepted_at`.
- **Close/reopen** (`:317-342`): returns 409 if the question is already in that state. It sets or clears `status`, `closed_at` and `closed_by_user_id`.
- **The state machine:** a question is `OPEN` or `CLOSED`, and each post is accepted or not. **Accepting and closing are independent.** Accepting doesn't close the question, closing doesn't require an accepted answer, and a post can still be accepted or un-accepted on a `CLOSED` question, because `set_post_accepted` doesn't check `status`. Only *new posts* are blocked when a question is closed.

## `auth_service.py`

- **Passwords:** passlib `CryptContext` with bcrypt at 12 rounds (`:19`), and `bcrypt<4.0` pinned in `requirements.txt`.
- **Keys:** RS256. `JWT_PRIVATE_KEY` and `JWT_PUBLIC_KEY` are **base64-encoded PEM** strings. If one is missing or can't be decoded, the code falls back to an RSA keypair generated in memory, with a warning log (`:41-91`).
- **Tokens:** `_make_token` sets `sub`, `token_type`, `iat` and `exp`. Access tokens add a `role` claim, but nothing reads it, since `get_current_user` reloads the user from the DB. Lifetimes are 2 hours for access, 7 days for refresh and 15 minutes for temp (`:110-127`). `decode_token` verifies RS256 and raises `JWTError`.
- **Users:**
  - `get_user_by_username` lowercases the input before comparing.
  - `get_or_create_user_by_netid` (`:188-217`) is used by the OAuth callback and the dev login. It updates `last_login` or creates a `USER` with the NetID and the email from the proxy header, then runs `_sync_roster_course_access`.
  - `authenticate_local` (`:220-232`) handles username and password login.
- **Roster sync** (`:154-185`): adds a `STUDENT` grant for each course where an *active* roster row matches the user's NetID and the user has no grant yet. It only ever adds access (see `models/README.md` gotcha 10).

## `roster_service.py`

- **Two entry points share the same upsert-and-deactivate logic:**
  - `process_roster_csv` (`:52-192`): parses a Canvas gradebook export. It needs the `Student` (`"Last, First"`) and `SIS Login ID` (`"NETID@WISC.EDU"`) columns, matched case-insensitively. It skips the `Points Possible` row and blank rows. It tries UTF-8 with BOM first and falls back to Latin-1.
  - `process_roster_rows` (`:195-275`): takes JSON rows that the frontend's column-mapping wizard has already mapped.
- **Per row:** it lowercases the NetID and email, then updates the existing `(course_id, netid)` roster row (setting it active again) or inserts a new one. Problems are collected into `errors` instead of stopping the import.
- **After the loop:** **every active roster row whose NetID wasn't in this upload is deactivated** (`:168-179`, `:251-262`). An upload is treated as the complete roster.
- At most `MAX_ROWS = 1000` NetIDs are processed per upload (`:19`).
- `_parse_display_name` keeps **only the given names** ("Abboud, Masa" becomes "Masa"), and that's what is stored in `CourseRoster.full_name`.

## `staff_service.py`

- `process_staff_csv` (`:24-158`) needs the `netid`, `full_name` and `email` columns, case-insensitively, and allows at most `MAX_ROWS = 200`. It rejects duplicate NetIDs within a file.
- For each row it creates a `USER` account for the NetID if there isn't one, and fills in `email`/`display_name` only where they're empty. It then grants `STAFF`, **upgrading** an existing `STUDENT` grant. It never downgrades anyone, and it doesn't remove staff who are missing from the file. This is unlike roster uploads.

## `bootstrap.py`

- `bootstrap_admin()` runs in the lifespan startup hook (`main.py:24`) and **blocks startup** until it finishes. It retries every 5 seconds on `ProgrammingError` (taken to mean "no schema yet") or `OperationalError` (`:68-84`).
- **First admin:** created from `ADMIN_USERNAME` / `ADMIN_PASSWORD` only if no ADMIN other than `grader` exists (`:87-107`). After that the env vars are ignored.
- **The grader account:** an ADMIN named `grader` whose password hash comes from `GRADER_PASSWORD_HASH`, base64 of a bcrypt hash published by course staff in `.env.template`. This is **re-applied on every startup** (`:110-132`), so any change to its password or role reverts on the next restart. Course staff use it for grading. Don't remove it or rename it.

## `rag/`: course materials for AI answers (T4)

The ingestion half of `docs/design-rag.md` (§8, §9.1–9.2). T5 adds the answer pipeline, attempts, prompts and tickets to the same package (§18.1).

| Module | Responsibility |
|---|---|
| `resources.py` | resources and snapshots: create, add a snapshot and make it current, archive, serialize (never file contents); `fetch_web_snapshot` |
| `uploads.py` | pure parsing of the upload fallback: single file, zip (any type) or folder; zip safety; the manifest `source_ref`; `UploadRejected(code)` |
| `net_safety.py` | the SSRF guard: URL shape, and every resolved address must be public |
| `fetch.py` | fetch a web page by validated IP (Host header and SNI keep TLS checking), with redirects re-validated and size/time caps; `FetchError(code)` |
| `repo.py` | shallow clone of a GitLab project: project-path parsing, the token only via `GIT_ASKPASS` and the child's environment, hardened git config, size/time caps with a process-group kill, an lstat walk; `CloneError(code)` |
| `historical_qa.py` | historical Q&A pairs from closed or accepted threads (human answers only, never AI or follow-ups) |
| `chunking.py` | visible text and sections for web pages, Text Fragment snippets, markdown and PDF splitting, the sliding-window fallback |
| `tokenization.py` | embedding-model registry, the MiniLM reference tokenizer (chunk sizes), the fit check, the Qwen2.5 generator count |
| `citations.py` | per-chunk Chroma metadata (§9.1) and `build_citation` (§9.2) |
| `profiles.py` | immutable profiles: creation checks (registry, Infinity's `/models`, chunking limits), activation, serialization |
| `ingestion.py` | the in-process run queue, run execution into a staged collection `qna_p{p}_r{run}`, the version switch, garbage collection, startup recovery |
| `limiter.py` | the one-slot priority limiter for heavy work (ingestion batches now; generation in T5) |
| `clients/infinity.py`, `clients/chroma.py` | async wrappers (T5 adds the read-only `chroma.query`, via `get_collection` only); every failure becomes `InfinityError` / `ChromaError` without the service's own error text |
| `clients/ollama.py` (T5) | `list_models` / `is_model_pulled` (`GET /api/tags`, exact tag match) and non-streaming `chat` with the fixed §7.2 options; every call is bounded by `asyncio.timeout` around the whole request, so a timeout closes the connection before `OllamaTimeout` propagates; never pulls |
| `pipeline.py` (T5) | `answer(course_id, question, cfg, mode)`, shared by live answers and compare (§7): model check, fixed-prompt check, course-scoped profile, query embedding with the profile's own model, one Chroma query, Q&A pair collapse, threshold gate, de-duplicated context, generation under the heavy-work limiter. Reads MySQL in short sessions closed before any service call; never writes. Errors are `PipelineError` subclasses whose `code` is the live `error_code` |
| `prompt.py` (T5) | resource-type tags with escaping (§7.1), the Qwen2.5 chat template, and the whole-prompt budget (§7.4): sources whole or skipped, never cut; the full rendered prompt is re-counted on every acceptance; `check_startup_budget` runs in the lifespan |
| `metrics.py` (T5) | machine-wide `cpu_percent` from two `psutil.cpu_times()` snapshots (§10.3) |
| `backlog.py` (T5) | the per-process live-answer backlog (`AI_BACKLOG_MAX`): `try_reserve` without awaiting, idempotent `Reservation.release`, `bind`/`release_for` so the sweeper can free a reservation whose background task never started (§6.4) |
| `attempts.py` (T5) | live answers (§6.4–§6.7): `initial_status`, `run_attempt` (atomic claim, work under `AI_ATTEMPT_TIMEOUT_S` with no transaction open, a single token-checked finalize that locks question then attempt `FOR UPDATE` and writes the AI post, citations and status together, retrying once on 1213/1205 and then recording `db_error`), `recover_at_startup`, `sweep_once` and `sweeper_loop`. Every phase uses its own session with `innodb_lock_wait_timeout = AI_LOCK_WAIT_S`, and all times come from the database's `NOW()` |
| `file_tickets.py` (T5) | citation tickets and view sessions (§9.4). Tickets are minted only from an `app_file` citation on a visible AI post in the caller's course, pinned to the cited snapshot, and kept in Redis for `FILE_TICKET_TTL_S`. First use (GETDEL) opens a session bound to a `qna_fv_…` cookie for `FILE_VIEW_SESSION_S`; Redis stores only hashes of the ticket and the cookie. `still_member` re-checks the user, the course and membership on every view (plus the STAFF role for staff-route tickets). `mint_file_ticket` is the staff Resources-page route: any snapshot, with the view checked against the file kind. Every failure is the same 404 |
| `viewer.py` (T5) | the server-rendered views, plus the staff-only `original` (the uploaded HTML as-is under CSP `sandbox; default-src 'none'`): escaped visible text (`text`, the same extraction as chunking, so Text Fragments match), numbered and highlighted markdown lines (`lines`, `#L{n}` anchors), and whole inline PDFs (`Accept-Ranges: none`). The HTML views run under CSP `sandbox`; every response sends `nosniff`, `no-referrer` and `no-store` |
| `status.py` (T5) | `GET …/rag/status` (§11): pings Infinity, Chroma (`heartbeat`) and Ollama concurrently with a 2 s bound; reports `up`/`down`, the served and pulled models, this course's profiles (ready/active) and `pipeline_env`. Never returns URLs, error text or credentials |
| `keepwarm.py` | keeps Infinity's models warm (§10.3, v0.13): a pass at startup, then every `RAG_KEEPWARM_INTERVAL_S`, embedding one short text with each served model that has no embed in flight (`infinity.in_flight`) and hasn't embedded for an interval (`infinity.last_embedded`), under `RAG_KEEPWARM_TIMEOUT_S`; started and cancelled by the lifespan in `main.py`, like the sweeper |

- **Errors are codes, not echoes.** Upload, fetch and clone failures carry a stable code that the router maps to an HTTP error (`UPLOAD_*` 422, `URL_NOT_ALLOWED` 422, `FETCH_*` 502, `CLONE_*` 422/502). No message repeats a submitted path or URL, git's stderr or a remote server's error text. Only codes are logged.
- **`GITLAB_TOKEN`** is read only in `repo.clone_snapshot`, from settings, and goes only into the git child's environment. Startup logs just `gitlab_token_configured`.
- **Runs** execute one at a time in the backend process (at most `INGEST_QUEUE_MAX` waiting, one per profile). Success switches `active_run_id` in one transaction; failure drops the staging collection. Garbage collection runs at startup and at the start of every run. All of this assumes a single backend process, like the rest of the RAG design (§6.7).
- **Two Infinity facts the code depends on** (§17.1): it answers an unknown model name with 200 when it serves one model, so only `GET /models` proves a model is served; and MiniLM's `tokenizer.json` truncates and pads at 128 unless told not to (`tokenization.load_tokenizer`).

## Gotchas found while reading

1. **An upload over the row limit deactivates students.** When `MAX_ROWS` is reached the loop `break`s (`roster_service.py:133-137`, `:216-220`). The deactivation step then turns off every active roster row that wasn't seen (`:169-179`), and that includes existing students in the rows that were never processed. Rows skipped because of errors (an empty name, for example) also never make it into `seen_netids` (`:115-124`), so a student's existing row is deactivated because of a typo in their row. Deactivation doesn't revoke existing grants, but it does stop *new* students in those rows from getting access at their first login.
2. **Student display names are never set.** `get_or_create_user_by_netid` creates users without a `display_name` (`auth_service.py:206-211`), and the roster's `full_name` is never copied to `User`. Only staff CSV imports and local accounts set one (`staff_service.py:122-123`). Students therefore show up in threads by their NetID, which is the `display_name()` fallback (`qa_service.py:19-20`). Even if the name were copied, the roster only stores given names (`roster_service.py:28-42`). *(Confirmed by reading the code. Runtime check against seeded data pending until the Docker stack is up.)*
3. **A duplicate email can make a whole import or login fail.** `users.email` is unique, but neither `staff_service` (`:116`, `:120-121`) nor `get_or_create_user_by_netid` (`auth_service.py:206-213`) checks it. If a staff CSV row has an email that's already on another account (a local account, say), or the SSO proxy sends one, the flush raises `IntegrityError`. The staff upload route commits explicitly, so the **whole file** is rolled back with a 500. For the OAuth callback, that user can't log in at all.
4. **A schema mistake can hang the backend at startup with a misleading message.** `bootstrap.py:75-81` treats *every* `ProgrammingError` as "schema not created yet" and retries forever, logging `admin_bootstrap_waiting_for_schema`. If a model column is added (in T4, say) and the migration is forgotten, the `select(User)` fails with a `ProgrammingError` for the unknown column. The backend then never finishes starting, and `/health` never answers because the lifespan hook is still blocked. This only happens if the `User` model changes, since bootstrap only queries `users`.
5. **A bad JWT key silently falls back to in-memory keys.** If `JWT_PRIVATE_KEY` or `JWT_PUBLIC_KEY` isn't valid base64, the `except Exception: pass` (`auth_service.py:76-79`, `:86-89`) uses the in-memory keypair, with only a warning in the logs. If just *one* of them is bad, the signing and verification keys don't match and every token fails as "Invalid or expired". If there are several worker processes, each one generates its own keypair, so tokens issued by one worker are rejected by the others. And every dev `--reload` logs everyone out.
6. **A NetID that appears twice in a roster upload is silently merged.** The CSV and JSON roster paths don't check for duplicates, unlike `staff_service.py:101-105`. The session autoflushes the pending insert before the next `select` (`roster_service.py:141-147`), so the second occurrence finds the first and **updates** it. The last row wins, and `updated` is overcounted, with no error reported.
7. **NetID case matching depends on the DB collation.** The roster and staff paths lowercase NetIDs, but the OAuth and dev paths store the NetID exactly as received (`auth_service.py:195`, `:208`). The `CourseRoster.netid == user.netid` match in roster sync (`:170`) still works only because MySQL's default collation is case-insensitive. *(Unverified. Collation check (`SHOW CREATE TABLE users`) pending until the Docker stack is up.)*
8. **The password login reveals which usernames exist.** For an unknown username, `authenticate_local` returns before running bcrypt (`auth_service.py:225-226`). An unknown username therefore responds much faster than a known one with the wrong password, and only the wrong-password case is logged (`:228`). The 5-per-15-minutes rate limit reduces this, but see `common/README.md` gotcha 2.
9. **Keyword search treats `%` and `_` as wildcards** and can't use an index. `list_questions` puts `q` into a `LIKE '%q%'` pattern without escaping (`qa_service.py:191-193`), so `_` and `%` in a search match any character. Every search is a full scan of title and body. For a RAG feature this only matters as a contrast: don't build retrieval on top of it.
10. **For T3, the AI-answer write path belongs here.** `create_post` (`qa_service.py:241-269`) is the only place posts are created. It needs an `author: User` and an `author_role` from the router. An AI-answer service would either reuse it with a sentinel user and a new role, or add a sibling function. Either way, AI posts become acceptable through the existing `set_post_accepted`, because acceptance is only gated on `kind == "ANSWER"` and the caller being staff. Whether an AI post should also be allowed on a `CLOSED` question (`create_post` blocks this at `:250-251`) is a design-doc decision.
