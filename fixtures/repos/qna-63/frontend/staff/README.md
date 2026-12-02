# Staff App (`frontend/staff/`)

React + TypeScript + Vite single-page app for course staff. Staff can do
everything a student can (browse, ask, reply) and also:

- mark an answer as accepted ("verified") or remove that mark;
- close and reopen threads;
- create and delete categories.

The app is a copy of [frontend/student/](../student/) with staff features added.
The UI primitives, types, course context and question list are the same code.

Requests through the shared API client carry `X-App-Surface: staff`; the
token-exchange exception is documented below. Unlike `student`, this value does
not lower the caller's role, and it never grants a role either (see
[Authentication and course permissions](#authentication-and-course-permissions)).

## Running

From the repo root (scripts in the root [package.json](../../package.json)):

```bash
npm run dev:staff     # runs this app's `dev` script (Vite, port 5174)
npm run build         # builds all three apps
```

From `frontend/staff/` (scripts in [package.json](package.json)):

```bash
npm install
npm run dev           # vite
npm run build         # tsc -b && vite build (this app only)
npx tsc --noEmit      # the type check CI runs
```

- In dev, [vite.config.ts](vite.config.ts) proxies `/api` to `http://localhost:8000`.
- Production builds use the base path `/staff/`. nginx serves the built files
  there and proxies `/api/` to the backend ([nginx/](../../nginx/)).
- CI runs `npx tsc --noEmit` inside `frontend/staff/`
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
├── App.tsx          Router, RequireAuth guard, Layout (header nav, course picker, logout)
├── main.tsx         Mounts <App/> in StrictMode
└── index.css        Tailwind layers and the dark page background
```

[types.ts](src/lib/types.ts) is not generated from the backend. Keep it in sync
with [backend/app/schemas/qa.py](../../backend/app/schemas/qa.py) by hand.

## Routes and pages

Routes are defined in [App.tsx](src/App.tsx). The header shows
"Course Q&A — Staff", links to Questions and Categories, a course picker (only
when the user has more than one course), and Logout.

| Path | Guard | Page | Purpose |
|---|---|---|---|
| `/login` | none | [LoginPage](src/pages/LoginPage.tsx) | Password login, plus a development-only NetID login |
| `/questions` | `RequireAuth` + `Layout` | [QuestionsPage](src/pages/QuestionsPage.tsx) | List questions; search, filter by category and status |
| `/questions/new` | `RequireAuth` + `Layout` | [AskQuestionPage](src/pages/AskQuestionPage.tsx) | Post a new question |
| `/questions/:questionId` | `RequireAuth` + `Layout` | [QuestionDetailPage](src/pages/QuestionDetailPage.tsx) | View a thread, reply, accept answers, close/reopen |
| `/categories` | `RequireAuth` + `Layout` | [CategoriesPage](src/pages/CategoriesPage.tsx) | List, create and delete categories |
| `*` | — | — | Redirects to `/questions` |

The selected course is not part of the URL. Pages read it from `CourseContext`.

## Authentication and course permissions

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
- **The app does not check whether the user is staff.**
  [CourseContext.tsx](src/lib/CourseContext.tsx) lists every course returned by
  `/courses/mine`, including courses where the user's role is `STUDENT`. Staff
  buttons are shown in those courses too.
- The reply form is hidden on closed threads, accept buttons appear only on
  `ANSWER` posts, and the question form requires at least one category.

### Backend enforcement

See [backend/app/common/dependencies.py](../../backend/app/common/dependencies.py).

- `get_current_user` validates the JWT on every API call.
- `require_course_member` runs on every `/courses/{course_id}/...` route. The
  caller needs a `UserCourseAccess` row for that course, or must be a global
  admin (treated as `STAFF` in every course). Otherwise the response is **404**.
- With `X-App-Surface: staff`, the effective role is the user's real course
  role. Posts made from this app are stored with that role, so staff posts get
  `author_role = STAFF`.
- `require_course_staff` protects accepting answers, closing/reopening threads,
  and creating/updating/deleting categories. A user whose real role in the
  course is `STUDENT` gets **403** for these, even from this app.
- Request bodies are validated by Pydantic schemas in
  [backend/app/schemas/qa.py](../../backend/app/schemas/qa.py).

### Course selection ([CourseContext.tsx](src/lib/CourseContext.tsx))

- `CourseProvider` wraps all routes and stays mounted across login and logout,
  so `LoginPage` and `logout()` call `refresh()` themselves.
- `refresh()` fetches `GET /courses/mine`. It keeps the current `courseId` if
  it is still in the list, and otherwise picks the first course (or `null`).
- The selected course is read from `localStorage.course_id` once, when the
  provider mounts. Choosing a course in the header dropdown calls
  `setCourseId`, which saves it.
- Pages list `courseId` as an effect dependency, so changing the course
  re-fetches their data.
- `logout()` ([App.tsx](src/App.tsx)) removes the token, calls `refresh()` to
  clear the course list, and navigates to `/login`.

### Shared `localStorage` in production

In production, nginx serves the student, staff and admin apps from the same
origin (`/student/`, `/staff/`, `/admin/`), so they share `localStorage`:

- All three apps use the `token` key. Logging in or out in one app changes the
  stored credentials for the others.
- The student and staff apps also share `course_id`.

None of the apps listen for the browser's `storage` event, so changes made in
another tab are not synchronized into React state. In an already-open tab:

- the **next API request** uses whatever token is stored at that moment,
  because `apiFetch` reads `localStorage.token` on every call;
- `RequireAuth` reads the token only when it renders, so it notices a removed
  token only on a later render (for example, after navigating);
- **course state does not follow.** `courses` and `courseId` live in React
  state. `course_id` is read from storage only when `CourseProvider` mounts,
  and the course list changes only when `refresh()` runs. A re-render alone
  does not update them; they need a `refresh()` call, a remount, or a page
  reload. Page data likewise stays as loaded until that page fetches again.

In dev, each app runs on its own port, which is a separate origin, so nothing
is shared.

## API requests ([api.ts](src/lib/api.ts))

`api.get / post / put / patch / delete` all call `apiFetch`, which:

- prefixes the path with `/api`;
- sends `Content-Type: application/json`, `X-App-Surface: staff` and
  `Authorization: Bearer <localStorage.token>`;
- throws `Error(body.message ?? "HTTP <status>")` for any non-2xx response;
- returns the parsed JSON body, or `{}` when the body is empty.

**Exception:** the `POST /api/auth/exchange-temp` call in
[LoginPage.tsx](src/pages/LoginPage.tsx) uses `fetch` directly, not `api`,
because it must send the temp token instead of `localStorage.token`. It sends
only the `Authorization` header (no `X-App-Surface`), and on failure throws the
fixed message "Failed to exchange temp token" instead of the backend's
`message`.

## Staff workflows

### Browsing and asking questions

These work as in the student app:

- [QuestionsPage](src/pages/QuestionsPage.tsx) loads categories and
  `GET /courses/{id}/questions?category_id=&status=&q=`, re-fetching when a
  filter changes.
- [AskQuestionPage](src/pages/AskQuestionPage.tsx) sends
  `POST /courses/{id}/questions {title, body, category_ids}` and navigates to
  the new thread. If the course has no categories, it points staff to the
  Categories page.

### Viewing a thread and replying ([QuestionDetailPage.tsx](src/pages/QuestionDetailPage.tsx))

1. Loads `GET /courses/{id}/questions/{questionId}`. One response contains the
   question and all its posts.
2. Shows the posts as a flat list with a role badge ("Course Staff" for
   `STAFF`, "Student" otherwise), a kind badge (Answer or Follow-up), and a
   green border on the accepted post. Post bodies are plain text.
3. If the thread is `OPEN`, the reply form defaults to **Answer**; staff can
   switch to Follow-up. It sends
   `POST /courses/{id}/questions/{questionId}/posts {kind, body}`. If the thread
   is `CLOSED`, the form is replaced with a notice to reopen it.
4. Every action on this page returns the full updated thread, which replaces
   the page state. Errors from replying, accepting and closing appear in one
   shared message area.

The backend returns **409** for a post to a closed thread, whatever the role.

### Accepting an answer

- Each `ANSWER` post has a toggle button ("Mark verified" / "Verified"). It
  sends `PATCH .../posts/{postId}/accept {is_accepted: true | false}`.
- In the backend (`set_post_accepted` in
  [qa_service.py](../../backend/app/services/qa_service.py)):
  - the post must belong to that question (otherwise **404**) and have
    `kind = ANSWER` (otherwise **409**);
  - accepting a post first clears any other accepted post in the same thread,
    then records `accepted_by` and `accepted_at` on the new one;
  - unaccepting clears those fields on that post only.
- This is how the application code keeps one accepted answer per thread. It is
  not described here as a database or concurrency guarantee.
- Acceptance is independent of thread status: answers on a closed thread can
  still be accepted or unaccepted.

### Closing and reopening a thread

- A button next to the status badge reads "Close thread" or "Reopen". It sends
  `POST .../close` or `POST .../reopen`, chosen from the status currently shown
  on the page.
- Closing sets `status = CLOSED`, `closed_at` and `closed_by`. Reopening sets
  `status = OPEN` and clears `closed_at` and `closed_by`. The service also
  writes `question_closed` / `question_reopened` log events.
- Closing an already-closed thread, or reopening an open one, returns **409**.
  This can happen if the page is out of date; the page is not re-fetched.
- `closed_by` and `closed_at` are in the response but not shown in the UI.

### Managing categories ([CategoriesPage.tsx](src/pages/CategoriesPage.tsx))

- **List:** `GET /courses/{id}/categories`. Any course member can read this.
- **Create:** `POST /courses/{id}/categories {name, description}`, then the list
  is re-fetched.
  - The name is required (1–100 characters) and the description is optional
    (up to 1000).
  - A duplicate name in the same course returns **409**. The model also has a
    database unique constraint on `(course_id, name)`
    ([models/qa.py](../../backend/app/models/qa.py)).
- **Delete:** the trash button sends
  `DELETE /courses/{id}/categories/{categoryId}`, then the list is re-fetched.
  - The backend only deletes a category that belongs to that course
    (otherwise **404**).
  - Deleting removes the category's question links. The questions remain, but
    lose that tag, and a question can end up with no categories.
- **Update:** the backend has `PATCH /courses/{id}/categories/{categoryId}`,
  but this app has no UI for it.

## Current limitations

These were confirmed in the code as of this README:

- **No staff check in the UI.** Courses where the user is a `STUDENT` are
  listed and show staff buttons; the backend rejects those actions with 403.
- **No token validation in the UI.** `RequireAuth` only checks that a token
  exists. Nothing calls `/auth/refresh`, and a 401 does not clear the token or
  redirect. If `CourseContext.refresh()` fails, its `catch` does nothing, so
  the existing course state stays as it was. What the user sees then depends
  on that state and the current page.
- **Logout is local only.** It does not call `/auth/logout`, and it leaves
  `localStorage.course_id` in place.
- **Validation errors are not readable.** For 422 responses the backend sends
  `detail`, not `message`, so the user sees only "HTTP 422".
- **Some requests have no error handling.** The thread load in
  `QuestionDetailPage` (a failure leaves "Loading…" on screen), the category
  loads, and category delete have no `catch`.
- **Category delete has no confirmation.** It runs on the first click.
- **Categories can't be renamed from the UI.** No page calls the update
  endpoint.
- **Close/reopen uses the status on screen.** If another staff member changed
  it, the request returns 409 and the page keeps the old status.
- **Search is not debounced.** Every keystroke sends a new list request.
- **Thread links don't include the course.** `/questions/:id` only works if the
  viewer has that question's course selected.
- **Role badges have two values.** Any `author_role` other than `STAFF` is
  labeled "Student".
