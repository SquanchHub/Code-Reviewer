# Admin App (`frontend/admin/`)

React + TypeScript + Vite single-page app for site administrators. It has no
Q&A screens. Admins use it to:

- create and edit courses;
- create local (username/password) accounts;
- upload a course's student roster and staff list as CSV files;
- grant, change and revoke a user's access to a course.

Unlike the student and staff apps, this app has no `CourseContext` and no shared
`types.ts`; each page declares the response shapes it uses.

## Running

From the repo root (scripts in the root [package.json](../../package.json)):

```bash
npm run dev:admin     # runs this app's `dev` script (Vite, port 5175)
npm run build         # builds all three apps
```

From `frontend/admin/` (scripts in [package.json](package.json)):

```bash
npm install
npm run dev           # vite
npm run build         # tsc -b && vite build (this app only)
npx tsc --noEmit      # the type check CI runs
```

- In dev, [vite.config.ts](vite.config.ts) proxies `/api` to `http://localhost:8000`.
- Production builds use the base path `/admin/`. nginx serves the built files
  there and proxies `/api/` to the backend ([nginx/](../../nginx/)).
- CI runs `npx tsc --noEmit` inside `frontend/admin/`
  ([.gitlab-ci.yml](../../.gitlab-ci.yml)). There are no frontend tests.

## Directory structure

```
src/
├── components/ui/   Styled, logic-free primitives: Button, Badge, Card, Input, Textarea
├── lib/
│   ├── api.ts       HTTP client: JSON requests plus postForm for CSV uploads
│   └── utils.ts     cn(): clsx + tailwind-merge for class names
├── pages/           One component per route (see below)
├── App.tsx          Router, RequireAdmin guard, AdminLayout (sidebar, logout)
├── main.tsx         Mounts <App/> in StrictMode
└── index.css        Tailwind layers and the dark page background
```

## Routes and pages

Routes are defined in [App.tsx](src/App.tsx). Every route except `/login` is
wrapped in `RequireAdmin` and `AdminLayout` (a sidebar with Courses, Users and
Logout).

| Path | Page | Purpose |
|---|---|---|
| `/login` | [LoginPage](src/pages/LoginPage.tsx) | Username/password login |
| `/courses` | [CoursesPage](src/pages/CoursesPage.tsx) | List, create and edit courses |
| `/courses/:courseId/roster` | [RosterPage](src/pages/RosterPage.tsx) | Student roster and course staff for one course |
| `/users` | [UsersPage](src/pages/UsersPage.tsx) | List users; create local accounts |
| `/users/:userId` | [UserDetailPage](src/pages/UserDetailPage.tsx) | Grant, change and revoke course access |
| `*` | — | Redirects to `/courses` |

## Login and admin permissions

### Login ([LoginPage.tsx](src/pages/LoginPage.tsx))

The page sends `POST /auth/login {username, password}`, saves the returned
`access_token` to `localStorage.token`, and navigates to `/courses`. There is
no NetID login in this app.

The backend issues a token to **any** valid local account, not only admins.
The same endpoint is used by the student and staff apps and is rate-limited
(5 attempts per 15 minutes, [auth.py](../../backend/app/routers/auth.py)).

### Frontend check (UI only)

`RequireAdmin` ([App.tsx](src/App.tsx)) only checks that `localStorage.token`
exists. Despite its name, it does not check the user's role or whether the
token has expired, so a non-admin account can reach every admin page.

### Backend enforcement

Every route in [backend/app/routers/admin.py](../../backend/app/routers/admin.py)
(mounted at `/api/admin`) depends on `require_admin` in
[dependencies.py](../../backend/app/common/dependencies.py):

- `get_current_user` validates the JWT (otherwise **401**) and loads the user
  from the database;
- `require_admin` returns **403** "Admin access required" unless that user's
  `role` is `ADMIN`.

The role is read from the database, not from the token's `role` claim, so a
role change applies to the user's next request. A non-admin who logs in here
sees the 403 message on the Courses page; other pages show an empty list or
stay on "Loading…".

### Logout

`logout()` ([App.tsx](src/App.tsx)) removes `localStorage.token` and navigates
to `/login`. It does not call `/auth/logout`.

In production, nginx serves the student, staff and admin apps from the same
origin, so they share the `token` key: logging in or out here changes the
stored token for the other apps too. None of the apps listen for `storage`
events, so another open tab's next API request uses the new token, but its
React state does not update until it reloads or re-fetches.

## API requests ([api.ts](src/lib/api.ts))

- **JSON:** `api.get / post / put / patch / delete` call `apiFetch`, which
  prefixes `/api`, sends `Content-Type: application/json` and
  `Authorization: Bearer <localStorage.token>`, throws
  `Error(body.message ?? "HTTP <status>")` for any non-2xx response, and
  returns the parsed JSON (or `{}` for an empty body).
- **CSV uploads:** `api.postForm(path, formData)` sends `multipart/form-data`
  with only the `Authorization` header, so the browser sets the multipart
  boundary. Error handling is the same.
- This client sends no `X-App-Surface` header. The admin routes are not
  course-scoped, so that header would have no effect on them.

## Courses ([CoursesPage.tsx](src/pages/CoursesPage.tsx))

- **List:** `GET /admin/courses`.
- **Create:** `POST /admin/courses {name, semester}`. The backend requires a
  name of 1–255 characters and a semester of 1–50
  ([schemas/admin.py](../../backend/app/schemas/admin.py)).
- **Edit:** the pencil button opens a form that sends
  `PUT /admin/courses/{id} {name, semester}`.
- **Roster:** the Roster button opens `/courses/{id}/roster`.

There is no way to delete a course, in the UI or the backend.

## Local accounts ([UsersPage.tsx](src/pages/UsersPage.tsx))

- **List:** `GET /admin/users`. Clicking a user opens `/users/{id}`.
- **Create:** `POST /admin/users {username, display_name, email?, password}`.
  - The backend requires a username of 3–50 characters (letters, digits, `_`,
    `-`), a display name, and a password of 8–72 characters; email is
    optional.
  - A taken username returns **409**.
  - New accounts always get the global role `USER`. They have no course
    access until it is granted.

## Student roster and staff uploads ([RosterPage.tsx](src/pages/RosterPage.tsx))

Choosing a file uploads it immediately with `postForm`. Both backend routes
require an admin, return **404** for an unknown course, and reject files over
2 MB ([uploads.py](../../backend/app/common/uploads.py)). The page then shows
the result counts and any per-row errors.

### Student roster: `POST /admin/courses/{id}/roster`

Processed by [roster_service.py](../../backend/app/services/roster_service.py).

- Expects a Canvas gradebook CSV with `Student` and `SIS Login ID` columns. If
  they are missing, the response is still successful but reports the error
  and changes nothing.
- Adds or updates `course_rosters` entries and marks them active. Active
  entries whose NetID is missing from the new file are marked inactive (only
  when the file contains at least one valid row).
- **Grants no access at upload time.** It does not create users or
  `UserCourseAccess` rows.
- The Active/Inactive button on each entry sends
  `PATCH /admin/courses/{id}/roster/{entryId} {is_active}`.

**When students get access:** `_sync_roster_course_access` in
[auth_service.py](../../backend/app/services/auth_service.py) runs when a user
signs in with a NetID (the OAuth2 callback or the dev NetID login). For each
course where the user has an **active** roster entry and **no** existing grant,
it adds a `STUDENT` grant. Password login does not run this sync.

The sync only adds access:

- Deactivating a roster entry, by re-upload or by the toggle, **does not revoke
  an existing grant.** It only prevents a future grant for users who don't
  have one.
- It never changes the role of an existing grant.

### Course staff: `POST /admin/courses/{id}/staff`

Processed by [staff_service.py](../../backend/app/services/staff_service.py).

- Expects `netid`, `full_name` and `email` columns. Rows with an empty field
  or a duplicate NetID are skipped and reported.
- **Takes effect immediately:**
  - creates a `USER` account (no password) for any NetID that has none;
  - grants `STAFF` access to the course, or upgrades an existing `STUDENT`
    grant to `STAFF`.
- Never downgrades or removes staff who are missing from the file, and does
  not add roster entries.

## Course access for a user ([UserDetailPage.tsx](src/pages/UserDetailPage.tsx))

The page loads `GET /admin/users/{id}` (including `course_access`, the user's
`UserCourseAccess` rows) and `GET /admin/courses` for the dropdown.

- **Grant or change:** `POST /admin/users/{id}/course-access {course_id, role}`,
  with `role` either `STUDENT` or `STAFF`. If the user already has access to
  that course, the backend **replaces the role** instead of returning an error,
  so the same form promotes or demotes. It cannot grant the global `ADMIN`
  role.
- **Revoke:** the trash button sends
  `DELETE /admin/users/{id}/course-access/{courseId}`, which deletes that one
  grant (**404** if none exists). The user's questions and posts remain.

Changes apply to the user's next course request, because
`require_course_member` reads `UserCourseAccess` from the database every time.
A user's already-open student or staff tab keeps its old course list until it
refreshes.

**A revoked grant can come back.** If the user still has an active roster
entry for that course, their next NetID login re-creates a `STUDENT` grant. A
staff CSV that lists them re-creates a `STAFF` grant. To keep access revoked,
also mark the roster entry inactive, and leave them out of later staff
uploads.

**Global ADMIN exception:** users whose global role is `ADMIN` don't need
`UserCourseAccess` rows. The backend treats them as `STAFF` in every course,
and `/courses/mine` lists every course for them. Granting or revoking course
access does not change what an admin can do.

## Current limitations

These were confirmed in the code as of this README:

- **No admin check in the UI.** `RequireAdmin` only checks that a token exists;
  a non-admin reaches every page and gets 403s from the backend.
- **No token validation or refresh.** Nothing calls `/auth/refresh`, and a 401
  does not clear the token or redirect.
- **Validation errors are not readable.** For 422 responses the backend sends
  `detail`, not `message`, so the user sees only "HTTP 422".
- **Many requests have no error handling.** Only `CoursesPage` handles a failed
  load. `UsersPage`, `UserDetailPage` (a failure leaves "Loading…") and the
  roster and staff loads have no `catch`, nor do the roster Active/Inactive
  toggle and access revoke.
- **No confirmation for destructive actions.** Uploads start as soon as a file
  is chosen, and revoking access runs on the first click.
- **Grants overwrite silently.** Granting access to a course the user already
  has replaces their role without a warning.
- **Backend routes with no UI:** `PUT /admin/users/{id}`,
  `DELETE /admin/users/{id}`, `GET /admin/courses/{id}` and
  `POST /admin/courses/{id}/roster/import`.
