# `backend/app/common/`

Cross-cutting plumbing that the routers share: authentication and course-access dependencies, the application error hierarchy and its HTTP handlers, logging setup, rate limiting, and capped file uploads. `__init__.py` is empty, so import from the submodule.

| File | What it provides | Wired up in |
|---|---|---|
| `dependencies.py` | FastAPI dependencies: `get_current_user`, `require_admin`, `get_refresh_token`, `require_course_member`, `require_course_staff`, `CourseMember` | `Depends(...)` in `routers/*.py` |
| `exceptions.py` | `QnaError` and its subclasses, `register_exception_handlers(app)` | `main.py:51` |
| `logging.py` | `configure_logging()` (structlog) | `main.py:18`, at import time |
| `rate_limit.py` | `limiter` (slowapi) | `main.py:40-41`; decorators in `routers/auth.py:63`, `:176` |
| `uploads.py` | `read_upload_capped()`, `MAX_UPLOAD_BYTES` (2 MB) | roster/staff CSV endpoints in `routers/admin.py` |

## `dependencies.py`: authentication and course access

**Getting the token** (`_token_from_request`, `dependencies.py:23-30`). It uses the `Authorization: Bearer` header if one is present, and the `access_token` cookie otherwise.

**`get_current_user`** (`dependencies.py:33-51`). It decodes the JWT, accepts `token_type` `"access"` **or `"temp"`**, then loads the `User` from the DB on every request. Role changes and user deletion therefore take effect immediately, because the role claim in the token is ignored. Every failure is a 401 `UnauthorizedError`.

**`require_admin`**: a 403 unless `User.role == "ADMIN"`.

**`get_refresh_token`**: reads the `refresh_token` cookie only, and gives a 401 if it's missing. It doesn't decode or type-check the token; that's left to the refresh endpoint.

**Course-scoped access** is the core of the permission model. The design is explained in the comment at `dependencies.py:70-83`.
- **`require_course_member(course_id, ...)`** works out a role for the course:
  - A global `ADMIN` gets `STAFF` in **every** course, with no `UserCourseAccess` lookup.
  - Everyone else needs a `UserCourseAccess` row for `(user_id, course_id)`. Without one, the result is **404 "Course not found"**, not 403, so outsiders can't tell whether a course exists.
  - The **`X-App-Surface` header** can then lower the role: if it is `"student"`, the effective role is `STUDENT` whatever the real role is. Any other value, or no header, leaves the real role unchanged. The header can only restrict access, never grant it. The student app always sends `"student"` and the staff app sends `"staff"` (`frontend/*/src/lib/api.ts`). The admin app sends nothing.
  - It returns `CourseMember(user, course_role)`. Routers read `member.course_role`, which `qa_service.create_post` stores as `Post.author_role`.
- **`require_course_staff`**: `require_course_member` followed by a 403 unless the effective role is `STAFF`. Staff permissions viewed through the student app are therefore refused.
- Every route that uses these dependencies currently has `{course_id}` in its path (`routers/qa.py:81-242`), so FastAPI takes `course_id` from the path.

## `exceptions.py`: errors and HTTP responses

- **`QnaError(code, message, status_code=400)`** is the base class. Its subclasses:

  | Class | Status | `code` |
  |---|---|---|
  | `NotFoundError` | 404 | `NOT_FOUND` |
  | `ForbiddenError` | 403 | `FORBIDDEN` |
  | `UnauthorizedError` | 401 | `UNAUTHORIZED` |
  | `ConflictError` | 409 | `CONFLICT` |
  | `PayloadTooLargeError` | 413 | `PAYLOAD_TOO_LARGE` |

  Services and dependencies raise these directly; they never raise FastAPI's `HTTPException`.
- **`register_exception_handlers`** installs three handlers:
  - **`QnaError`**: responds `{"error": code, "message": message}` and logs at warning level.
  - **`RequestValidationError`**: responds 422 `{"error": "VALIDATION_ERROR", "detail": [...]}` with the errors passed through `redact_validation_errors` (F1, `docs/design-rag.md` §4). The client's `input` is never sent back or logged; `msg` and a few `ctx` keys are kept only for an allowlist of built-in error types whose text comes from the schema; every other type becomes "Invalid value"; and an unexpected key in `extra_forbidden` errors is shown as `<extra>`. The same redacted list is what gets logged.
  - **`Exception`** (catch-all): responds 500 `{"error": "INTERNAL_ERROR", "message": ...}` and logs at error level with the traceback. Database errors such as `IntegrityError` and `DataError` end up here, but **only if they're raised while the handler is running**, for example during a flush or an explicit `db.commit()`. Errors from `get_db`'s commit after the handler returns don't reach the client (see `routers/README.md` gotcha 1).
- **Transactions:** `get_db` (`database.py:28-35`) commits after the handler returns and rolls back if anything raises, so a `QnaError` raised partway through a service function discards that request's writes.

## `logging.py`

- `configure_logging()` sets up structlog on top of the standard library `logging` module. In development it logs at DEBUG level with the readable console renderer. In production it logs at INFO level as one JSON object per line on stdout, and turns `uvicorn.access` down to WARNING.
- The rest of the code base logs with `structlog.get_logger()` and keyword fields, e.g. `logger.info("post_created", question_id=..., post_id=...)`. Event names are snake_case strings.

## `rate_limit.py`

- A slowapi `Limiter` keyed by client IP (`get_remote_address`). In development every request gets a random UUID as its key, so limits never trigger.
- Only two endpoints are limited: login at `5/15minutes` (`routers/auth.py:63`) and `exchange-temp` at `10/minute` (`routers/auth.py:176`).

## `uploads.py`

- `read_upload_capped(file, max_bytes=2 MB)` reads an `UploadFile` 64 KB at a time and raises `PayloadTooLargeError` (413) once the total goes over the cap. It returns the bytes. Use it rather than `await file.read()` for any user-supplied upload. The RAG upload routes call it with `UPLOAD_MAX_REQUEST_BYTES` per part and hold the parts together to the same total (`routers/rag.py`).

## Gotchas found while reading

1. **A temp token works as a full access token.** `get_current_user` accepts `token_type == "temp"` (`dependencies.py:45`). That's the 15-minute token handed out by the OAuth callback page and the dev netid login (`services/auth_service.py:126-127`, `routers/auth.py:76`, `:148-152`). The exchange step at `POST /auth/exchange-temp` (`routers/auth.py:175-200`) checks for `"temp"` on its own and doesn't rely on this dependency. As a result, for 15 minutes the temp token is accepted everywhere an access token is, including admin endpoints when the user is an admin. This may be deliberate, so the frontends can make calls before the exchange, but nothing documents it. Any new RAG endpoint inherits the same behaviour.
2. **In production every client may share a single rate-limit bucket. *(Inferred, unverified; verify during T9 deployment work.)*** This is reasoned from config and uvicorn's documented defaults. It hasn't been observed or tested. `get_remote_address` returns `request.client.host`. The backend sits behind nginx (`nginx/nginx.prod.conf:31` sets `X-Forwarded-For`). The only uvicorn command in the repo (`docker-compose.yml:39`) doesn't set `--forwarded-allow-ips`, and uvicorn trusts forwarded headers only from `127.0.0.1` by default. So the client IP would be the nginx container's IP for every user. In that case, five failed logins from anyone lock password login for everyone for 15 minutes, and SSO is capped at 10 logins per minute across the whole class. This depends on the production run command, which isn't in the repo; check it during T9.
3. **The rate limits are in memory and per process.** `Limiter(key_func=...)` has no `storage_uri` (`rate_limit.py:17`), even though Redis is already in the stack (`config.py:10`). Limits reset on every restart (`--reload` in dev) and are counted separately in each worker. Also, because dev uses a random-UUID key (`rate_limit.py:12-13`), the limits can't be exercised locally at all. Keep this in mind if you add a rate limit to an Ollama-backed endpoint.
4. **An admin can enter a course that doesn't exist.** For an ADMIN, `require_course_member` skips the DB lookup entirely (`dependencies.py:100-101`). `/courses/999/...` therefore passes the dependency, and whatever happens next depends on each service. For example, `list_questions` just filters by `course_id` (`qa_service.py:179-184`), so it returns `[]` rather than a 404.
5. **Without the header, an admin or staff member keeps their real role.** Only the exact string `"student"` lowers the role (`dependencies.py:114`). A STAFF user calling the API from curl, a test, or a new frontend with no `X-App-Surface` header acts as STAFF. That's correct, but keep it in mind when testing student-only behaviour from scripts, and when an AI service makes calls on someone's behalf.
6. **Rejected passwords can end up in the logs.** The validation handler logs `jsonable_encoder(exc.errors())` (`exceptions.py:68-69`). Pydantic v2's `errors()` includes each failing field's `input`, so a `UserCreate` or `UserUpdate` request with a password that's too short or too long writes the plaintext attempt to the logs.
7. **The error response shape varies.** `QnaError` responses use `message`, validation responses use `detail` (`exceptions.py:55` vs `:72`), and FastAPI's own `HTTPException`s, such as a 404 for an unknown route or a 405, aren't handled here and keep FastAPI's default `{"detail": "..."}`. Frontend error handling has to cope with all three.
8. **The bearer header always beats the cookie.** If a request sends a stale `Authorization` header and a valid `access_token` cookie, the result is a 401, because the cookie is never tried (`dependencies.py:28-30`).
9. **The upload cap limits memory, not disk.** By the time an endpoint receives an `UploadFile`, Starlette has already parsed the whole multipart body into a spooled temp file, which moves to disk above about 1 MB. `read_upload_capped` limits how much is read into Python memory (`uploads.py:26-35`), but the full request body has already been accepted and written to disk. The only real request-size limit is nginx's `client_max_body_size 50m` (`nginx/nginx.prod.conf:28`), which is 25× the 2 MB cap. T4 document uploads will need their own limit, and probably a different one.
10. **A token with no `sub` claim causes a 500.** `payload["sub"]` (`dependencies.py:48`) raises `KeyError` instead of returning a 401. Our own tokens always include `sub`, so this only affects a token that was signed correctly but built differently.
