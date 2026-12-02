# Student App (`frontend/student/`)

React + TypeScript + Vite single-page app where students browse a course's
questions, ask new ones, and reply in threads. It has no staff actions: no
accepting answers, no closing threads, no category management.

Requests through the shared API client carry `X-App-Surface: student`; the
token-exchange exception is documented below. The backend uses this header to
treat the caller as a `STUDENT` in the course, even when the account is staff
or admin (see [Authentication and course access](#authentication-and-course-access)).

## Running

From the repo root (scripts in the root [package.json](../../package.json)):

```bash
npm run dev:student   # runs this app's `dev` script (Vite, port 5173)
npm run build         # builds all three apps, student first
```

From `frontend/student/` (scripts in [package.json](package.json)):

```bash
npm install
npm run dev           # vite
npm run build         # tsc -b && vite build (this app only)
npx tsc --noEmit      # the type check CI runs
```

- In dev, [vite.config.ts](vite.config.ts) proxies `/api` to `http://localhost:8000`.
- Production builds use the base path `/student/`. nginx serves the built
  files there and proxies `/api/` to the backend ([nginx/](../../nginx/)).
- CI runs `npx tsc --noEmit` inside `frontend/student/`
  ([.gitlab-ci.yml](../../.gitlab-ci.yml)). There are no frontend tests.

## Directory structure

```
src/
├── components/ui/   Styled, logic-free primitives: Button, Badge, Card, Input, Textarea
├── lib/
│   ├── api.ts            The only HTTP client (auth + surface headers, error handling)
│   ├── CourseContext.tsx Course list and selected course, shared via React context
│   ├── types.ts          Hand-written copies of the backend response shapes
│   └── utils.ts          cn(): clsx + tailwind-merge for class names
├── pages/           One component per route (see below)
├── App.tsx          Router, RequireAuth guard, Layout (header, course picker, logout)
├── main.tsx         Mounts <App/> in StrictMode
└── index.css        Tailwind layers and the dark page background
```

[types.ts](src/lib/types.ts) is not generated from the backend. Keep it in sync
with [backend/app/schemas/qa.py](../../backend/app/schemas/qa.py) by hand.

## Routes and pages

Routes are defined in [App.tsx](src/App.tsx).

| Path | Guard | Page | Purpose |
|---|---|---|---|
| `/login` | none | [LoginPage](src/pages/LoginPage.tsx) | Password login, plus a development-only NetID login |
| `/questions` | `RequireAuth` + `Layout` | [QuestionsPage](src/pages/QuestionsPage.tsx) | List questions; search, filter by category and status |
| `/questions/new` | `RequireAuth` + `Layout` | [AskQuestionPage](src/pages/AskQuestionPage.tsx) | Post a new question |
| `/questions/:questionId` | `RequireAuth` + `Layout` | [QuestionDetailPage](src/pages/QuestionDetailPage.tsx) | View a thread and reply |
| `*` | — | — | Redirects to `/questions` |

The selected course is not part of the URL. Pages read it from `CourseContext`.

## Authentication and course access

### Login ([LoginPage.tsx](src/pages/LoginPage.tsx))

- **Password login:** `POST /auth/login {username, password}` returns an
  `access_token`.
- **Dev NetID login:** `POST /auth/login {netid}` returns a `temp_token`, which
  is exchanged at `POST /auth/exchange-temp` for an `access_token`. The backend
  allows this only in development mode.

In both cases the access token is saved to `localStorage.token`, then
`refresh()` reloads the course list and the app navigates to `/questions`.

### Frontend checks (UI only)

- `RequireAuth` ([App.tsx](src/App.tsx)) redirects to `/login` when
  `localStorage.token` is missing. It does not check whether the token is valid
  or expired.
- The course picker lists only courses returned by `/courses/mine`.
- The reply form is hidden on closed threads, and the question form requires at
  least one category.

### Backend enforcement

See [backend/app/common/dependencies.py](../../backend/app/common/dependencies.py).

- `get_current_user` validates the JWT on every API call.
- `require_course_member` runs on every `/courses/{course_id}/...` route. The
  caller needs a `UserCourseAccess` row for that course, or must be a global
  admin. Otherwise the response is **404**.
- `X-App-Surface: student` sets the effective course role to `STUDENT`. As a
  result, posts made from this app are stored with `author_role = STUDENT`, and
  staff-only operations (accepting answers, closing/reopening threads, and
  creating/updating/deleting categories) return 403. Students can still read
  categories. The header can only reduce a role, never raise it.
- Request bodies are validated by Pydantic schemas in
  [backend/app/schemas/qa.py](../../backend/app/schemas/qa.py). Posting to a
  closed thread returns **409**.

### Course selection ([CourseContext.tsx](src/lib/CourseContext.tsx))

- `CourseProvider` wraps all routes and stays mounted across login and logout,
  so `LoginPage` and `logout()` call `refresh()` themselves.
- `refresh()` fetches `GET /courses/mine`. It keeps the current `courseId` if
  it is still in the list, and otherwise picks the first course (or `null`).
- The selected course is read from `localStorage.course_id` on startup.
  Choosing a course in the header dropdown calls `setCourseId`, which saves it.
  The dropdown appears only when the user has more than one course.
- Pages list `courseId` as an effect dependency, so changing the course
  re-fetches their data.
- `logout()` ([App.tsx](src/App.tsx)) removes the token, calls `refresh()` to
  clear the course list, and navigates to `/login`.

## API requests ([api.ts](src/lib/api.ts))

`api.get / post / put / patch / delete` all call `apiFetch`, which:

- prefixes the path with `/api`;
- sends `Content-Type: application/json`, `X-App-Surface: student` and
  `Authorization: Bearer <localStorage.token>`;
- throws `Error(body.message ?? "HTTP <status>")` for any non-2xx response;
- returns the parsed JSON body, or `{}` when the body is empty.

**Exception:** the `POST /api/auth/exchange-temp` call in
[LoginPage.tsx](src/pages/LoginPage.tsx) uses `fetch` directly, not `api`,
because it must send the temp token instead of `localStorage.token`. It sends
only the `Authorization` header (no `X-App-Surface`), and on failure throws the
fixed message "Failed to exchange temp token" instead of the backend's
`message`.

## Student workflows

### Browsing questions ([QuestionsPage.tsx](src/pages/QuestionsPage.tsx))

- Loads `GET /courses/{id}/categories` for the category filter.
- Loads `GET /courses/{id}/questions?category_id=&status=&q=`, and loads it
  again whenever the search text or a filter changes.
- Each row links to its thread and shows a check icon when the question has an
  accepted answer.

### Creating a question ([AskQuestionPage.tsx](src/pages/AskQuestionPage.tsx))

1. Loads the course's categories to show as toggle buttons.
2. In the browser, the title and body are `required` and at least one category
   must be selected. If the course has no categories, submitting is disabled.
3. Sends `POST /courses/{id}/questions {title, body, category_ids}`.
4. On success, navigates to `/questions/{question.id}` using the returned
   `QuestionDetail`. On failure, shows the error message.

### Loading a thread and replying ([QuestionDetailPage.tsx](src/pages/QuestionDetailPage.tsx))

1. Reads `questionId` from the URL and `courseId` from context.
2. Loads `GET /courses/{id}/questions/{questionId}`. One response contains the
   question and all its posts.
3. Shows the posts as a flat list. Each post has:
   - a role badge: "Course Staff" for `STAFF`, "Student" otherwise;
   - a kind badge: Answer or Follow-up;
   - a green border and "Verified by staff" when `is_accepted` is true.

   Post bodies are rendered as plain text.
4. If the thread is `OPEN`, a form lets the student choose Follow-up (default)
   or Answer and write a body. If it is `CLOSED`, a lock notice is shown instead.
5. Sends `POST /courses/{id}/questions/{questionId}/posts {kind, body}`. The
   response is the full updated thread, which replaces the page state.

## Current limitations

These were confirmed in the code as of this README:

- **No token validation in the UI.** `RequireAuth` only checks that a token
  exists. Nothing calls `/auth/refresh`, and a 401 does not clear the token or
  redirect. If `CourseContext.refresh()` fails, its `catch` does nothing, so
  the existing `courses` and `courseId` stay as they were. The comment there
  saying that RequireAuth redirects is inaccurate. What the user sees depends
  on that leftover state and the current page: for example, a request error
  message, "You aren't enrolled in any course yet." when no course is
  selected, or "Loading…" on a thread page.
- **Logout is local only.** It does not call `/auth/logout`, so the refresh
  cookie is not cleared, and it leaves `localStorage.course_id` in place.
- **Validation errors are not readable.** For 422 responses the backend sends
  `detail`, not `message`, so the user sees only "HTTP 422".
- **The thread page has no load error handling.** If the thread request fails
  (for example, 404 or 401), the page shows "Loading…" forever.
- **Some requests have no error handling at all.** The category requests in
  `QuestionsPage` and `AskQuestionPage` have no `.catch`.
- **Search is not debounced.** Every keystroke sends a new list request.
- **Thread links don't include the course.** `/questions/:id` only works if the
  viewer has that question's course selected.
- **Role badges have two values.** Any `author_role` other than `STAFF` is
  labeled "Student".
