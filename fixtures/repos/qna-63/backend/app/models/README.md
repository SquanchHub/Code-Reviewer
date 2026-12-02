# `backend/app/models/`

SQLAlchemy 2.0 ORM models (declarative, `Mapped[...]` style) for the QnA board. All models inherit `Base` from `app/database.py`. The production database is **MySQL** (`mysql+asyncmy`, see `app/config.py:9`), accessed through an async session. The schema is created by Alembic migrations in `app/migrations/versions/`: `001_initial_schema.py` (the board) and `002_rag_ingestion.py` (RAG ingestion, T4). T5's `003_rag_answers` adds the AI thread model, attempts and citations (`docs/design-rag.md` §5).

`__init__.py` re-exports every model, so `from app.models import Post` works.

| File | Models |
|---|---|
| `user.py` | `User` |
| `course.py` | `Course`, `CourseRoster`, `UserCourseAccess` |
| `qa.py` | `Category`, `Question`, `QuestionCategory`, `Post` |
| `rag.py` | `RagResource`, `RagSnapshot`, `RagFile`, `RagIngestionProfile`, `RagIngestionRun`, `RagCourseSettings` |

## Models

### `User` (`users`), `user.py`
An account. A user logs in either with a NetID (SSO style) or with a username and password, so every identity field is optional.

- `id`: `String(36)` UUID string, generated in Python (`uuid.uuid4()`), **not** an integer. Every FK to users is therefore `String(36)`.
- `netid`, `email`, `username`: each is unique and nullable. `netid` and `email` are indexed.
- `display_name`, `password_hash`: nullable.
- `role`: enum `ADMIN | USER`, default `USER`. This is the **global** role, and it is separate from course roles. `ADMIN` is the platform administrator. Everyone else is `USER`, and whether they are a student or staff is decided per course.
- `created_at`, `last_login`.

### `Course` (`courses`), `course.py`
A course offering: `name`, `semester`, `created_at`. It owns its roster, access grants, categories and questions, all with `cascade="all, delete-orphan"`, so deleting a course deletes all of them.

### `CourseRoster` (`course_rosters`), `course.py`
An imported enrolment list entry: `course_id`, `netid`, `full_name`, `email`, `is_active`, `imported_at`. This is **bookkeeping keyed by NetID string, with no FK to `users`**. A roster row does not itself grant access. At login, `auth_service` (around `app/services/auth_service.py:165-185`) looks up active roster rows that match the user's NetID and creates `UserCourseAccess(role="STUDENT")` for any course the user doesn't already have. This only ever adds access. Deactivating a roster row later does not revoke anything.
- Unique on `(course_id, netid)`.

### `UserCourseAccess` (`user_course_access`), `course.py`
**The table that actually decides course membership.** Its primary key is the composite `(user_id, course_id)`, so a user has at most one role per course.
- `role`: enum `STUDENT | STAFF` (the DB enum is named `course_role`).
- Both FKs are `ondelete="CASCADE"`, and the ORM relationship on both `User` and `Course` uses `delete-orphan`.

### `Category` (`categories`), `qa.py`
A tag that staff create for a course: `course_id`, `name` (`String(100)`), `description` (defaults to `""`), `created_at`. Category names are unique per course: `(course_id, name)`.

### `Question` (`questions`), `qa.py`
The root of a thread.
- `course_id`, `author_user_id`, `title` (`String(255)`), `body` (`Text`).
- `status`: enum `OPEN | CLOSED`, default `OPEN`. Indexed together with `course_id` (`ix_questions_course_status`) for course feed filtering.
- `closed_at`, `closed_by_user_id`: set when staff close the question and cleared when they reopen it (`app/services/qa_service.py:317-342`).
- `created_at`, `updated_at` (`onupdate=func.now()`).
- Relationships: `course`, `author`, `closed_by` (no back-populate), `category_links`, and `posts`. `posts` is ordered by `Post.created_at` and cascades on delete.

### `QuestionCategory` (`question_categories`), `qa.py`
A pure join table between questions and categories (many-to-many). Its composite PK is `(question_id, category_id)`, and both FKs cascade on delete.

### `Post` (`posts`), `qa.py`
One entry in a question's thread.
- `kind`: enum `ANSWER | FOLLOWUP`. Only an `ANSWER` can be accepted.
- `author_role`: enum `STUDENT | STAFF | AI` (the DB enum is `post_author_role`). For humans it's a **snapshot** of the author's course role at posting time, so the "staff answer" badge doesn't change if the author's access changes later. `AI` posts (migration `003`) have `author_user_id = NULL`, and only they may: CHECK `ck_posts_ai_author`. The virtual column `ai_question_id` with unique key `uq_posts_one_ai_answer` allows at most one AI post per question. `is_hidden` / `hidden_by_user_id` / `hidden_at` are the staff hide flag (design-rag.md §5, §6.10).
- `body`, `created_at`.
- Acceptance: `is_accepted`, `accepted_by_user_id`, `accepted_at`. Only staff can accept a post, and anyone's `ANSWER` can be accepted.
- Indexed on `(question_id, created_at)` for thread rendering.

### RAG ingestion (`rag.py`, migration `002_rag_ingestion`)
Course materials for AI answers (`docs/design-rag.md` §8.1, §8.6). Fetching and ingesting are separate: a fetch, clone or upload makes an immutable **snapshot**, and ingestion runs read only snapshots. The chunks themselves live only in ChromaDB.

- **`RagResource`** (`rag_resources`): `course_id` (CASCADE), `type` (`syllabus | schedule | repository`), `origin` (`url | upload`), `url`, `project_path` (URL-origin repositories only), `display_name`, `current_snapshot_id`, `archived_at` (archived resources are left out of future runs; nothing is ever deleted), `created_by_user_id`, `created_at`.
- **`RagSnapshot`** (`rag_snapshots`): `resource_id`, `source_ref` (commit SHA, sha256 of the fetched page, or sha256 of an upload's sorted manifest), `fetched_at`, `file_count`, `total_bytes`, `skipped` (JSON counts by reason). Snapshots are never deleted, because posted citations may point to them.
- **`RagFile`** (`rag_files`): `snapshot_id`, `path`, `content_type`, `sha256`, `size`, `content` (`LONGBLOB`). Unique on `(snapshot_id, path)`. **`path` is `VARCHAR(512)` with the binary collation `utf8mb4_bin`**, so `README.md` and `readme.md` are different files (the default collation is case-insensitive); 512 keeps the unique key under InnoDB's index limit. Longer paths are skipped at upload or clone as `path_too_long`.
- **`RagIngestionProfile`** (`rag_ingestion_profiles`): an immutable configuration (`name`, `embedding_model`, `query_instruction`, `document_prefix`, `chunking` JSON) plus the one mutable field, `default_threshold`. Unique on `(course_id, name)`. `active_run_id` is set once a run succeeds (the profile is then *ready*).
- **`RagIngestionRun`** (`rag_ingestion_runs`): `profile_id`, `status` (`pending | running | succeeded | failed`), `collection_name` (`qna_p{profile}_r{run}`, set to NULL once the collection is dropped), `source_refs` and `counts` (JSON), `error_code`, `retired_at` (set when a newer run replaces it), timestamps.
- **`RagCourseSettings`** (`rag_course_settings`): `course_id` PK and `active_profile_id`, the profile live answers use (NULL means no AI answers).
- **Two circular foreign keys** (`current_snapshot_id`, `active_run_id`) are declared `use_alter=True` and created after both tables exist. Code inserts the resource (or profile) first and sets the pointer afterwards.
- **`002`'s `downgrade()` refuses to run while `rag_resources` has rows**, before any DDL: uploaded snapshots can't be re-fetched, so a downgrade would lose them.
- Like the rest of the schema, these use naive `DATETIME`; the RAG code stores UTC.

## Relationships

```
User 1─* UserCourseAccess *─1 Course          (membership + STUDENT/STAFF role)
                              Course 1─* CourseRoster   (joined to User only by netid string)
                              Course 1─* Category
                              Course 1─* Question
User 1─* Question (author)        Question *─1 User (closed_by, optional)
Question 1─* Post                 Post *─1 User (author), Post *─1 User (accepted_by, optional)
Question *─* Category  via QuestionCategory
Course 1─* RagResource 1─* RagSnapshot 1─* RagFile        (RagResource.current_snapshot_id → one snapshot)
Course 1─* RagIngestionProfile 1─* RagIngestionRun        (profile.active_run_id → one run)
Course 1─1 RagCourseSettings ─→ RagIngestionProfile       (the live profile)
```

The RAG models declare no ORM relationships; the services query by id.

`User` has back-populated collections only for `course_access`, `questions` (authored) and `posts` (authored). `closed_by` and `accepted_by` go in one direction only, from the question or post to the user.

## Constraints and conventions

- **Three role systems, each with its own role:** `User.role` (`ADMIN/USER`, global), `UserCourseAccess.role` (`STUDENT/STAFF`, per course), and `Post.author_role` (`STUDENT/STAFF`, a frozen snapshot). Don't confuse them.
- **Enums are string `Enum(...)` columns.** On MySQL they become inline `ENUM(...)` column types. The `name=` argument only matters on Postgres. Adding a value (such as an AI author role) needs an Alembic migration that alters that specific column.
- **Uniqueness:** `users.netid`, `users.email`, `users.username`; `(course_rosters.course_id, netid)`; `(categories.course_id, name)`; the composite PKs on `user_course_access` and `question_categories`.
- **Rules that live in the service layer, not the schema:** at most one accepted post per question (`qa_service.py:287-294`); only `ANSWER` posts can be accepted (`qa_service.py:284-285`); closed questions accept no new posts (`qa_service.py:250-251`).
- **Timestamps** are naive `DateTime` (no timezone). `created_at`-style columns use the DB server's `now()`, while `closed_at`, `accepted_at` and `last_login` are set from Python with `datetime.now(timezone.utc)`.
- Cascade deletes flow down from `Course` and `Question`. Nothing cascades down from `User` except `course_access`.

## Gotchas found while reading

1. **You can't delete a user who has authored content.** `Question.author_user_id` (`qa.py:59-61`) and `Post.author_user_id` (`qa.py:132-134`) are `NOT NULL` FKs with no `ondelete`, and `User.questions` / `User.posts` (`user.py:41-46`) have no delete cascade. So `db.delete(user)` in `app/routers/admin.py:342` makes SQLAlchemy try to null those FKs, which fails, and the bare `closed_by_user_id` / `accepted_by_user_id` FKs would also block the delete at the DB level (MySQL's default is RESTRICT). Only users with no questions, posts, closes or accepts can be deleted. **The failure is silent:** `delete_user` doesn't commit explicitly, so the error happens in `get_db`'s commit after the response. With FastAPI 0.137.1 the client still gets **204** and the user stays in the DB (see `routers/README.md` gotcha 1).
2. **~~There is nowhere in the schema for an AI author.~~ Resolved by `003_rag_answers` (T5).** `Post.author_user_id` is nullable for `author_role = 'AI'` only, enforced in the database (see `Post` above). `ai_answer_attempts` and `ai_answer_citations` are in `rag.py`. `Question.posts` is now ordered by `(created_at, id)`, because `created_at` has one-second resolution.
3. **The "one accepted answer" rule is enforced only in the service** (`qa_service.py:287-294`). No partial unique index backs it. Any other code path that writes `is_accepted` (seed scripts, a future AI feature) can produce two accepted posts, and the DB won't notice. Likewise, nothing in the schema ties `is_accepted` to `accepted_by_user_id` / `accepted_at`, or `status` to `closed_at` / `closed_by_user_id`.
4. **A category from another course can be attached to a question.** `QuestionCategory` (`qa.py:94-111`) has independent FKs and no constraint that `category.course_id == question.course_id`. Any check has to happen in the service.
5. **The model and migration disagree about where defaults live.** The model uses Python-side `default=` for `User.role` (`user.py:32-34`), `Question.status` (`qa.py:64-66`), `CourseRoster.is_active` (`course.py:63`), `Post.is_accepted` (`qa.py:142`) and `Category.description` (`qa.py:40`). The migration uses `server_default` for the first four and **no default at all** for `categories.description` (`001_initial_schema.py:99`). A raw SQL insert into `categories` without `description` will fail, and `alembic revision --autogenerate` may report spurious diffs.
6. **The migration's `downgrade()` is written for Postgres.** `DROP TYPE IF EXISTS ...` (`001_initial_schema.py:204-208`) is not valid MySQL, so `alembic downgrade base` will error after the tables are dropped.
7. **The roster index is redundant.** `ix_roster_course_netid` (`course.py:53`) indexes exactly the columns that `uq_roster_course_netid` (`course.py:52`) already covers with a unique index.
8. **`Question.updated_at` doesn't mean "last activity".** `onupdate` (`qa.py:68-70`) fires only when the question row itself is updated, so a new `Post` doesn't bump it. Don't sort a "recently active" feed by it.
9. **Timestamps come from two different clocks.** Server-default columns use MySQL's `now()` in the server's session time zone. Python-set columns use UTC-aware datetimes that are stored without a timezone. If the MySQL time zone isn't UTC, `created_at` and `closed_at` / `accepted_at` won't be comparable. Also, posts created in the same second sort ambiguously under `order_by="Post.created_at"` (`qa.py:90`).
10. **Revoking a student doesn't stick.** Since roster sync only adds access, an admin who deletes a `UserCourseAccess` row for a student whose roster row is still `is_active` will see that access recreated at the student's next login (`auth_service.py:168-185`). The roster row has to be deactivated too.
11. **Nullable unique columns allow duplicate NULLs.** `netid`, `email` and `username` (`user.py:23-30`) are each unique but nullable, and on MySQL any number of users can have `NULL` in each of them. No constraint requires a user to have at least one login identifier.
