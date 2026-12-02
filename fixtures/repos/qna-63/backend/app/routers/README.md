# `backend/app/routers/`

FastAPI `APIRouter`s, the HTTP layer. Each router is mounted under the `/api` prefix (`main.py:53-56`). Routers resolve auth and course access through `common/dependencies.py`, validate input with `schemas/`, then either call a service (`qa`, roster and staff imports, auth helpers) or query the ORM directly (most of `admin`). `__init__.py` is empty.

| File | Prefix | Tag | Access |
|---|---|---|---|
| `health.py` | `/api` | `health` | public |
| `auth.py` | `/api/auth` | `auth` | public; rate limited |
| `qa.py` | `/api` | `qa` | logged in; course member or course staff |
| `admin.py` | `/api/admin` | `admin` | `require_admin` on every route |
| `rag.py` | `/api/courses/{course_id}/rag` | `rag` | `require_rag_staff` (all routes so far) |

## Endpoints

### `health.py`
| Method | Path | Notes |
|---|---|---|
| GET | `/api/health` | `{"status": "ok"}`. Doesn't touch the DB or Redis. |

### `auth.py`
| Method | Path | Notes |
|---|---|---|
| POST | `/api/auth/login` | Rate limited to `5/15minutes`. With a username and password it returns `TokenResponse` and sets the refresh cookie. With `{netid}`, which works in **development only**, it creates the user if needed and returns a `TempTokenResponse` without setting a cookie. |
| GET | `/api/auth/oauth2-callback` | Called by the SSO proxy. It requires the `X-Proxy-Shared-Secret` header to match `settings.OAUTH2_PROXY_SHARED_SECRET`, compared in constant time, and rejects every request if the secret isn't configured. It then reads `X-Auth-Request-User` / `-Email`, creates the user if needed, and returns an HTML page that redirects to `FRONTEND_URL + redirect_to` with the temp token in the URL fragment (`#oauth2_data=...`). `redirect_to` must be one of the three `/{app}/login` paths (`auth.py:97`). |
| POST | `/api/auth/exchange-temp` | Rate limited to `10/minute`. Accepts only a temp token and returns an access token, setting the refresh cookie. |
| POST | `/api/auth/refresh` | Reads the `refresh_token` cookie and checks that its type is `refresh`. Returns a new access token and **rotates** the refresh cookie. |
| POST | `/api/auth/logout` | Clears the refresh cookie and returns 204. |

The token lifetimes, defined in `services/auth_service.py:110-127`, are 2 hours for access, 7 days for refresh and 15 minutes for temp. The refresh cookie is `httponly`, `samesite=lax`, `secure` outside development, and scoped to `path=/api/auth` (`auth.py:41-50`). The access token itself is returned in the JSON body, and the frontend sends it as `Authorization: Bearer`.

### `qa.py`: course Q&A
Every path except `/courses/mine` has `{course_id}` and goes through `require_course_member`, or `require_course_staff` (★) when marked. An X-App-Surface header of `student` lowers the caller's role (see `common/README.md`).

| Method | Path | Notes |
|---|---|---|
| GET | `/api/courses/mine` | The course picker. Admins get **every** course listed as `STAFF` (`qa.py:45-56`). Everyone else gets their `UserCourseAccess` rows. |
| GET | `/api/courses/{cid}/categories` | |
| POST ★ | `/api/courses/{cid}/categories` | Returns 409 if the name already exists in the course (checked in the service). |
| PATCH ★ | `/api/courses/{cid}/categories/{cat_id}` | **No explicit commit**; see gotcha 1. |
| DELETE ★ | `/api/courses/{cid}/categories/{cat_id}` | **No explicit commit.** Deleting a category also deletes its `question_categories` links. |
| GET | `/api/courses/{cid}/questions` | Optional filters `category_id`, `status` (`OPEN`/`CLOSED`) and `q` (keyword, up to 200 characters). Returns `QuestionSummary[]`. |
| POST | `/api/courses/{cid}/questions` | Any member can post. Returns `QuestionDetail` with status 201. | Since T5 it also inserts the question's AI attempt in the same commit (`pending`, `skipped_no_profile` or `skipped_busy`), and hands a `pending` attempt to a BackgroundTask (`attempts.run_attempt`) after the response. The backlog reservation is released in the handler's single `finally` on every path that didn't hand it off (design-rag.md §6.4).
| GET | `/api/courses/{cid}/questions/{qid}` | `QuestionDetail` with every post. |
| POST | `/api/courses/{cid}/questions/{qid}/posts` | Any member can add an ANSWER or FOLLOWUP. `author_role` is taken from the caller's **effective** role (`qa.py:191-193`). Returns 409 if the question is closed. |
| PATCH ★ | `/api/courses/{cid}/questions/{qid}/posts/{pid}/accept` | `{is_accepted}`. Accepting a post un-accepts any other. |
| PATCH ★ | `/api/courses/{cid}/questions/{qid}/posts/{pid}/hide` | `{is_hidden}` (T5, design-rag.md §6.10). AI posts only, otherwise 409. Hides the post from non-staff viewers without deleting anything or touching acceptance; re-hiding keeps the original `hidden_by`/`hidden_at`. Returns the staff view. |
| POST | `/api/courses/{cid}/rag/citations/{citation_id}/ticket` | Any course member (T5, design-rag.md §9.4). Returns `{view_url}` for one cited app-served file; 404 for a citation outside the course, a non-file citation, or a hidden post's citation when the caller isn't effective staff. |
| GET | `/api/courses/{cid}/rag/view?ticket=…` | No Bearer token: the ticket is the credential. The first use sets the view-session cookie (`Secure` only over HTTPS); later uses need it. Membership is re-checked every time. Errors log the path only, and nginx logs this location without its query string. |
| POST | `/api/courses/{cid}/rag/compare` | Staff only, by effective role (T6 fixed contract, design-rag.md §10). A dry run of the shared pipeline with the request's `ingestion_profile`, `similarity_threshold`, literal `system_prompt` and `generation_model`; live defaults are never read or changed. Returns exactly `{matched, retrieved_chunks[{resource_type, source_url, similarity_score, text}], answer, metrics{embedding_time_ms, retrieval_time_ms, generation_time_ms, cpu_percent}}`; unmatched → `answer: null`, no generation. Errors: unpulled model or prompt too long 422, profile missing 404, not ready 409, a service down or the limiter busy 503, past `COMPARE_DEADLINE_S` 504. Writes nothing. |
| GET | `/api/courses/{cid}/rag/status` | Staff only, by effective role (T5, design-rag.md §11). Service up/down, served embedding models, pulled generation models, this course's profiles and `pipeline_env`. No service URLs or error text. The staff Resources page shows an "AI unavailable" banner from it. |
| POST | `/api/courses/{cid}/rag/resources/{rid}/files/ticket` | Staff only (T5, design-rag.md §9.4). `{snapshot_id, path, view}` for any snapshot of a course resource. `view` must suit the file (`text`/`original` for web pages, `lines` for markdown, `pdf`), otherwise 422; the wrong snapshot, a missing path or another course's resource gives 404. Tickets are staff-only, so every redemption re-checks the STAFF role. `original` serves the uploaded HTML under CSP `sandbox; default-src 'none'`. |
| POST ★ | `/api/courses/{cid}/questions/{qid}/close` | Returns 409 if the question is already closed. |
| POST ★ | `/api/courses/{cid}/questions/{qid}/reopen` | Returns 409 if the question is already open. |

The routes that change data and return `QuestionDetail` all do the same thing: call the service, `await db.commit()`, then `serialize_question_detail(...)`. The response is the whole thread after the change. **There are no endpoints to edit or delete a question or post.**

### `admin.py`: global administration (all routes need `require_admin`)
| Method | Path | Notes |
|---|---|---|
| GET / POST | `/api/admin/courses` | List (newest semester first) and create. |
| GET / PUT | `/api/admin/courses/{cid}` | PUT has **no explicit commit**. There's no route to delete a course. |
| GET | `/api/admin/courses/{cid}/roster` | Roster rows, ordered by name. |
| POST | `/api/admin/courses/{cid}/roster` | Upload a Canvas gradebook CSV, read through `read_upload_capped`, to `roster_service.process_roster_csv`. |
| POST | `/api/admin/courses/{cid}/roster/import` | JSON `{rows: [...]}` to `process_roster_rows`. |
| PATCH | `/api/admin/courses/{cid}/roster/{rid}` | Normalizes the values (lowercases the NetID and email). **No explicit commit.** |
| GET | `/api/admin/courses/{cid}/staff` | Users with STAFF access to the course. |
| POST | `/api/admin/courses/{cid}/staff` | Staff CSV to `staff_service.process_staff_csv`, which creates accounts and grants STAFF straight away. |
| GET / POST | `/api/admin/users` | List users, or create a local account. New accounts always get `role="USER"`, and the username is checked for uniqueness. |
| GET | `/api/admin/users/{uid}` | User plus `course_access: [{course_id, role}]`. |
| PUT | `/api/admin/users/{uid}` | Can change the username (checked for uniqueness), display name, email, password and **global role**. **No explicit commit.** |
| DELETE | `/api/admin/users/{uid}` | Returns 409 for an ADMIN. **No explicit commit.** |
| POST | `/api/admin/users/{uid}/course-access` | `{course_id, role}`. Creates the grant, or changes the role if one exists. Commits, then returns 204 (before, a member's first request could arrive before `get_db`'s commit and get a 404). |
| DELETE | `/api/admin/users/{uid}/course-access/{cid}` | Revokes the grant. **No explicit commit.** |

### `rag.py`: course materials for AI answers (T4 routes)
Every route goes through **`require_rag_member`** or **`require_rag_staff`**, never `require_course_member`/`require_course_staff` directly. The wrappers run the existing check and then `qa_service.get_course`, so a course that doesn't exist is **404 for every caller, admins included** (the plain dependency gives an admin STAFF without looking the course up). `tests/unit/test_rag_route_guards.py` fails if a route skips them; T5's ticket-redemption `view` route is the planned exception. All routes are staff-only for now, and all commit explicitly.

| Method | Path (under `/api/courses/{cid}/rag`) | Notes |
|---|---|---|
| GET | `/resources` | resources with their current snapshot and its file list (no contents), archived ones flagged |
| POST | `/resources` | `{type, url, display_name}`: fetch a web page through the SSRF guard, or clone a GitLab repository. 422 `URL_NOT_ALLOWED`; 502 `FETCH_*` / `CLONE_*` (`CLONE_TOO_LARGE` etc. are 422) |
| POST | `/resources/upload` | multipart `type`, `display_name`, and `file` (single file, or a zip if named `.zip`) or `files` (a folder, repositories only). 422 `UPLOAD_*`, 413 over the request cap |
| POST | `/resources/{rid}/upload` | new snapshot for an upload-origin resource (else 409); optional form field `profile` |
| POST | `/resources/{rid}/resync` | re-fetch or re-clone a URL-origin resource (else 409); optional JSON `{profile}` |
| POST | `/resources/{rid}/archive`, `/unarchive` | 409 if already in that state |
| GET / POST | `/profiles` | list (with ready/active and the active run's `source_refs`); create an immutable profile (422 `UNKNOWN_MODEL`, `MODEL_NOT_SERVED`, `BAD_CHUNKING`; 409 duplicate) |
| PATCH | `/profiles/{name}` | `{default_threshold}` only |
| POST | `/profiles/{name}/activate` | make a ready profile live (409 if not ready) |
| POST | `/profiles/{name}/ingest` | 202 with the queued run; 409 `RUN_ACTIVE`, `QUEUE_FULL`, `RETIRED_CAP` |
| GET | `/runs/{run_id}` | run status, `error_code`, `counts`, `source_refs` |

Re-upload and re-sync re-ingest into the named profile, or else the course's active profile. The new snapshot is committed first, so a refused run is a 409 that still leaves the snapshot current. A resource id or run id from another course is 404.

## Conventions

- **Routers are mostly thin for Q&A and thick for admin.** All `qa.py` logic lives in `services/qa_service.py`. `admin.py` queries and changes the ORM inline, except for CSV and roster processing.
- **Two commit styles exist.** Most routes that create something call `await db.commit()` before returning. Most routes that update or delete don't; they rely on `get_db` committing after the handler returns (`database.py:28-35`). New code should commit explicitly (see gotcha 1).
- **Errors** are raised as `QnaError` subclasses (`NotFoundError`, `ConflictError`, `UnauthorizedError`), never as `HTTPException`.
- **Response shaping:** `qa.py` returns dicts from the `serialize_*` helpers. `admin.py` mostly returns ORM objects through `from_attributes` schemas, but `GET /users/{uid}` builds a dict by hand.
- **New routers** need an `include_router(..., prefix="/api")` line in `main.py`. New RAG routes (such as T6's `compare`) go on `rag.router` and depend on `require_rag_staff` or `require_rag_member`; the guard test enforces it.

## Gotchas found while reading

1. **Some routes can report success even though the write failed.** The routes marked "no explicit commit" above return before `get_db` commits (`qa.py:114`, `:124`; `admin.py:96`, `:182`, `:328`, `:342`, `:400`). If that commit fails, the client still gets 200/204 and the change is rolled back.
   - **Verification status:** verified against FastAPI **0.137.1** outside the container, using a standalone script with the host Python install. An exception raised after the `yield` in a dependency left the client's 200 unchanged. **Verification inside the backend container is pending until the Docker stack is set up.** `requirements.txt` asks for `fastapi>=0.111` without a pin, and when dependency exit code runs relative to the response has changed between FastAPI versions, so the container's version decides whether this applies.
   - **Candidate fix:** this team found and fixed the same class of bug in its P2 project. The fix was `Depends(get_db, scope="function")`, so that `get_db`'s commit runs before the response is sent, plus a guard test that keeps it from coming back. It hasn't been applied or tested here. `scope=` on `Depends` only exists in recent FastAPI releases (I believe 0.121+; check the changelog), so applying it would also mean raising the `fastapi>=0.111` floor.

   Concrete cases:
   - Renaming a category to an existing name returns 200 with the new name, but nothing is saved. This **corrects `schemas/README.md` gotcha 3**, which says the result is a 500.
   - Deleting a user who has written posts returns 204, but the user isn't deleted. This **refines `models/README.md` gotcha 1**.
   - `PUT /admin/users/{uid}` with an email someone else already has (`admin.py:322-323`; there's no uniqueness check) also returns 200 without saving.
2. **The OAuth callback can log the proxy secret.** When the shared secret check passes but `X-Auth-Request-User` is missing, the handler logs `headers=dict(request.headers)` (`auth.py:137-138`). That dict includes `X-Proxy-Shared-Secret` and any cookies. In production those logs are JSON lines on stdout.
3. **Logout doesn't revoke anything.** `/logout` only clears the cookie (`auth.py:239-241`). Refresh tokens are stateless JWTs with no server-side revocation list. `/refresh` issues a new one without invalidating the old one (`auth.py:227-229`), so a stolen refresh token keeps working until it expires 7 days after it was issued. Redis is available if revocation is ever wanted.
4. **One admin can demote another and then delete them.** `delete_user` refuses ADMIN accounts (`admin.py:340-341`), but `update_user` lets an admin set any user's `role`, including their own and another admin's (`admin.py:326-327`). An admin can demote someone and then delete them, or demote the last admin. Nothing stops either.
5. **Revoking access may not last.** `revoke_course_access` (`admin.py:379-397`) deletes the grant, but the user's next login recreates a STUDENT grant if they have an active roster row (see `models/README.md` gotcha 10). Revoking a STAFF grant can turn into STUDENT access the same way.
6. **The `access_token` cookie is never set.** `_token_from_request` falls back to an `access_token` cookie (`common/dependencies.py:25`), but no router sets one (only `refresh_token` is set, at `auth.py:41-50`), and no frontend `.ts`/`.tsx` file writes `document.cookie`. The fallback is effectively unused.
7. **Dev netid login and password login return different shapes** (`auth.py:69-89`). The netid branch returns `{temp_token}` and sets no cookie, so the client has to call `/exchange-temp` next. The password branch returns `{access_token}` and sets the refresh cookie. Clients and tests have to handle both.
8. **The question list isn't paginated.** `GET /courses/{cid}/questions` returns every matching question, and the summary loads all posts per question to compute `post_count` and `has_accepted_answer` (`qa_service.py:42-54`). This is fine at seed-data scale but grows with the course.
9. **`/courses/mine` makes one query per course.** The non-admin branch (`qa.py:63-72`) calls `qa_service.get_course` once for each access row. It's minor at current scale.
10. **The answer workflow can't edit or delete posts.** No route edits or deletes a question or post, and a post can only be accepted or un-accepted. An AI answer feature that needs to regenerate, retract or hide a bad AI post needs new endpoints or new state. This is a design-doc question for T3.
11. **AI posts never come through these routes.** `create_post` takes `author_role` from `member.course_role` (`STUDENT`/`STAFF`), so no request can produce an `AI` post. The live-answer path writes them in its own service code. Every question route passes `viewer_is_staff` (the *effective* role is STAFF) to the serializers and sets `response_model_exclude_unset=True`, so staff-only keys never reach other viewers (design-rag.md §6.1).
