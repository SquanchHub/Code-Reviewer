# `backend/app/schemas/`

Pydantic v2 request and response models for the FastAPI routers. These are the API contract: routers declare them as body parameters and `response_model=`, and the ORM models in `app/models/` sit underneath.

`__init__.py` is empty. Import from the submodule, for example `from app.schemas.qa import PostCreate`. This differs from `app/models/`, which re-exports everything.

| File | Used by | Covers |
|---|---|---|
| `auth.py` | `routers/auth.py` | login request and token responses |
| `qa.py` | `routers/qa.py`, `services/qa_service.py` | categories, questions, posts, accept toggle, "my courses" |
| `admin.py` | `routers/admin.py`, `services/roster_service.py`, `services/staff_service.py` | courses, roster, staff import, users, course access grants |
| `rag.py` | `routers/rag.py`, `services/rag/profiles.py` | URL resource registration, ingestion profiles and their chunking spec, the threshold PATCH, re-sync's `{profile}` |

## Conventions

- **Request models set `extra="forbid"`.** Unknown fields cause a 422 error. Response models don't set it.
- **Create and update pairs.** `XCreate` has required fields. `XUpdate` (or `XPatch`) has every field optional with a default of `None`, and the router or service applies only the fields that are `not None` (see `qa_service.py:129-132`, `routers/admin.py:313-325`). As a result, **a PATCH/PUT can't set a field to null or clear it.** Sending `null` means "leave unchanged".
- **Enums are plain `str` fields with regex patterns**, not `Literal` or `Enum` types: `PostCreate.kind` (`^(ANSWER|FOLLOWUP)$`), `UserUpdate.role` (`^(USER|ADMIN)$`), `CourseAccessGrant.role` (`^(STUDENT|STAFF)$`). Response fields such as `status`, `kind`, `author_role` and `role` are just `str`. Each value set is defined separately here and in `app/models/`. `rag.py` is the exception: it uses `Literal` types (resource types, the chunking `method`), so invalid values give a standard `literal_error`.
- **Two ways of building responses.**
  - Models with `from_attributes=True` (`CategoryResponse`, `CourseResponse`, `RosterEntryResponse`, `UserResponse`) are returned straight from ORM objects.
  - Question and post responses (`QuestionSummary`, `QuestionDetail`, `PostResponse`, `AuthorSummary`) have **no** `from_attributes`. They're built from the dicts made by the `serialize_*` helpers in `services/qa_service.py:19-71`. A field added to one of these schemas must also be added to the serializer.
- **Length limits** mostly match the DB column widths (title 255, category name 100, course name 255, semester 50, username 50). `body` fields are capped at 10,000 characters, and category `description` at 1,000.

## `rag.py`

- `RagResourceCreate`: `type` (`syllabus | schedule | repository`), `url` (≤ 2048), `display_name` (1–255). Uploads are multipart form fields, not a schema.
- `ProfileCreate`: `name` matching `^[a-z0-9][a-z0-9-]{1,48}$`, `embedding_model`, and `chunking`, a `ProfileChunking` with **all four** keys (`syllabus`, `schedule`, `repo_markdown`, `repo_pdf`), each a `ChunkingSpec` `{method: "sliding", size, overlap}`. Optional `query_instruction`, `document_prefix`, `default_threshold` (0–1). The model-dependent limit `0 <= overlap < size <= content limit` is checked in `services/rag/profiles.py`, because it depends on the model.
- `ProfileUpdate`: `default_threshold` only. Any other field is a 422, which is how "profiles are immutable" is enforced at the API.
- `ResyncRequest`: optional `profile`.
- All set `extra="forbid"`. Responses are dicts built by the service serializers.

## `auth.py`

- `LoginRequest`: either `username` + `password`, or `netid`. The `model_validator` (`auth.py:13-19`) requires at least one of the two. Logging in by `netid` is a dev-only shortcut; the router rejects it outside development (`routers/auth.py:71-73`).
- `TokenResponse` / `RefreshResponse`: `access_token` and `token_type="bearer"`.
- `TempTokenResponse`: `temp_token`. The dev netid login returns this short-lived token, which the client then exchanges for a real one (`routers/auth.py:76`).

## `qa.py`

- **Categories:** `CategoryCreate` (`name` 1–100 characters, `description` up to 1,000, default `""`), `CategoryUpdate` (all fields optional), `CategoryResponse` (ORM-backed).
- **Questions:**
  - `QuestionCreate`: `title`, `body`, and `category_ids`, which needs **at least one** category (`min_length=1`).
  - `QuestionSummary` (feed view): adds the computed `post_count` and `has_accepted_answer`.
  - `QuestionDetail` (thread view): adds the full `posts` list plus `closed_by` and `closed_at`.
- **Posts:**
  - `PostCreate`: `kind` and `body`. The client **doesn't** send `author_role`; the server sets it from the caller's course role.
  - `PostResponse`: includes `author_role`, `is_accepted`, `accepted_by` and `accepted_at`. Since T5, `author` is `null` exactly for AI posts, every post carries `citations` (empty for humans), and the staff-only `is_hidden` / `hidden_by` / `hidden_at` are optional fields. `QuestionDetail` adds `ai_pending` for everyone and the staff-only `ai_attempt` (`AttemptSummary`). Staff-only keys are left unset for other viewers, and the routes drop unset keys (`response_model_exclude_unset`).
  - `PostAcceptPatch`: `{is_accepted: bool}`, which staff use to accept or un-accept a post.
- `AuthorSummary`: `{id, display_name}`. `display_name` is required here even though `User.display_name` can be null. The serializer fills it with the first value that exists among display name, username and NetID, and falls back to `"Unknown"` (`qa_service.py:19-20`).
- `MyCourseResponse`: `{id, name, semester, role}`, used by the course picker (`GET /courses/mine`).

## `admin.py`

- **Courses:** `CourseCreate`, `CourseUpdate`, `CourseResponse`.
- **Roster:**
  - `RosterEntryResponse`
  - `RosterUploadResult`: `imported`, `updated`, `deactivated`, `errors`. This is shared by the CSV upload and the JSON import endpoints.
  - `RosterEntryPatch`: edits a single roster row.
  - `RosterRowIn` / `RosterImportPayload`: JSON bulk import, at least one row.
- **Staff:** `StaffUploadResult`. Unlike the roster, a staff import creates accounts and grants STAFF access immediately (see the comment at `admin.py:75-79`).
- **Users:** `UserCreate` and `UserUpdate`. In both, `username` must match `^[a-zA-Z0-9_-]+$` and is lowercased by a `field_validator`, and `password` must be 8–72 characters. `UserResponse` is ORM-backed. `UserWithAccessResponse` extends it with an untyped `course_access: list[dict]`.
- `CourseAccessGrant`: `{course_id, role}`.

## Gotchas found while reading

1. **Roster NetIDs can be longer than the DB column.** `RosterEntryPatch.netid` and `RosterRowIn.netid` allow up to 100 characters (`admin.py:58`, `admin.py:65`), but `course_rosters.netid` and `users.netid` are `String(50)` (`models/course.py:60`, `models/user.py:23`). A 51–100 character NetID passes validation and then fails at the DB, where MySQL 8's default strict mode rejects it with "Data too long". What the client sees depends on the route:
   - The JSON import commits explicitly (`routers/admin.py:152`), so the error comes back as a **500** through the catch-all (`common/exceptions.py:75`).
   - The single-row PATCH doesn't commit explicitly (`routers/admin.py:182`), so it returns **200** and nothing is saved (see `routers/README.md` gotcha 1).
2. **Duplicate `category_ids` cause a 500.** `QuestionCreate.category_ids` (`qa.py:42`) doesn't check for duplicates. `create_question` validates them as a set (`qa_service.py:213`) and then inserts one `QuestionCategory` per list item (`qa_service.py:228-229`). So `[3, 3]` passes validation and then collides on the composite primary key.
3. **Renaming a category to an existing name returns 200 but doesn't save.** `CategoryUpdate` passes, and `update_category` assigns the new name without checking (`qa_service.py:129-130`). The route doesn't commit explicitly (`routers/qa.py:114`), so the `(course_id, name)` unique constraint (`models/qa.py:32`) raises its `IntegrityError` in `get_db`'s commit after the response has been sent. With FastAPI 0.137.1 the client gets **200 with the new name**, but the rename is rolled back (see `routers/README.md` gotcha 1). An earlier version of this README said it caused a 500, which was wrong. `create_category`, by contrast, checks for duplicates and returns 409 (`qa_service.py:99-107`).
4. **You can't clear a field through an update.** `None` means "unchanged" in every `*Update` and `*Patch` model. An admin can't remove a user's email through `UserUpdate` (`admin.py:113`, applied at `routers/admin.py:321-322`).
5. **The 72-character password limit counts characters, not bytes** (`admin.py:98`, `admin.py:114`). bcrypt's limit is 72 bytes (`auth_service.py:19`), so a password with non-ASCII characters can pass validation but exceed it. `requirements.txt` pins `bcrypt<4.0` for passlib compatibility, and bcrypt 3.x **silently drops** everything after byte 72. Two passwords that share their first 72 bytes are therefore treated as the same password, and no error is raised.
6. **Email validation is inconsistent.** `RosterRowIn.email` is a plain `str` (`admin.py:67`), but `RosterEntryPatch.email` and the user schemas use `EmailStr`. So the JSON roster import accepts `"not-an-email"`, while editing that same row requires a valid one.
7. **Sending `netid` overrides the credentials.** If a login body includes both credentials and `netid`, the router takes the `netid` branch first (`routers/auth.py:71`). In production that means a 401 even when the username and password are valid.
8. **Timestamps are serialized without a timezone.** Every `datetime` response field comes from naive MySQL `DATETIME` columns, so the JSON looks like `"2026-10-22T14:03:00"` with no `Z` or offset. JavaScript's `new Date(...)` reads that as *local* time, so frontends will show the wrong time unless they add `Z`. This also inherits the two-clock problem described in `models/README.md` (gotcha 9).
9. **~~There's no AI-author field anywhere.~~ Resolved in T5:** `PostResponse.author` is `AuthorSummary | None` (null for `author_role == "AI"`), and AI posts carry `citations` in the design-rag.md §6.1 shape, with a discriminated `open` union (`external` / `app_file` / `thread`). The frontend types and the "QnA Assistant" badge still need updating.
10. **`UserWithAccessResponse.course_access` is `list[dict]`** (`admin.py:147`), so its shape isn't validated or documented in OpenAPI. The router decides the shape (`routers/admin.py:281-299`).
11. **The serializer must stay in sync by hand.** Question and post schemas are filled from hand-written dicts (`qa_service.py:27-71`). If you add a required field to a schema and forget the serializer, every thread response fails validation at runtime with a 500. Tests catch this only if they hit that endpoint.
