## What the application does

1. **Sign in.** Accounts are created by an admin, with three roles: student, instructor and admin. Each role opens its own home page. (`docs/mockups/01-sign-in.html`)
2. **Pick or upload a repository.** A student sees only their own repos, each tied to a course, with the number of functions in each band (no overall percentage). (`docs/mockups/02-repos.html`)
3. **Upload and Feature Graph.** The student picks the course, uploads a zip and can attach the assignment spec. Secrets are scrubbed in deterministic code before anything reaches the model. Viva then shows each feature as a call graph parsed from the code: names and arrows only, with dashed arrows for calls it couldn't resolve. (`docs/mockups/03-upload-codemap.html`)
4. **Mock review.** A timed interview with questions grounded in the student's code (why, what-if, trade-off, how would you change this). Each answer gets a band with a quote from the answer and a code citation. The explanation unlocks only after the student attempts, and any score can be disputed. (`docs/mockups/04-interview.html`)
5. **Readiness report.** The Feature Graph coloured by band, plus "practice these next": the weakest functions first, fitted to the time the student has. (`docs/mockups/05-readiness.html`)
6. **Instructor view.** For their own course: anonymized class weak spots by question type (only students who opted in, nothing below 5), and disputed scores to keep or change without seeing the student's name. (`docs/mockups/06-instructor.html`)
7. **Admin console.** Accounts and roles, courses and enrollment, the audit log and system status. Admins can't see repos, code, answers or scores. (`docs/mockups/07-admin.html`)

## Mock-ups

| Screen | Mock-up file | What the user does there |
|---|---|---|
| Sign in | `docs/mockups/01-sign-in.html` | Sign in; roles: student, instructor, admin |
| Repository dashboard | `docs/mockups/02-repos.html` | See repos with band counts; start practice or upload |
| Upload & Feature Graph | `docs/mockups/03-upload-codemap.html` | Pick the course, drop the zip, attach the spec, confirm the scrub, browse features as call graphs |
| Mock review | `docs/mockups/04-interview.html` | Answer timed questions, see the band, evidence and explanation, dispute a score |
| Readiness report | `docs/mockups/05-readiness.html` | Read the graph coloured by band, follow the practice list for a time budget |
| Instructor view | `docs/mockups/06-instructor.html` | See anonymized class weak spots; keep or change disputed scores |
| Admin console | `docs/mockups/07-admin.html` | Manage accounts, roles, courses and enrollment; read the audit log and status |

The Runtime Tracer is a stretch goal and has no mock-up yet.

- Which potential user did you show the mock-ups to, and what did you change because of it? Not yet shown — we will walk the classmates we spoke with (and a TA) through them by Nov 25 (see Schedule) and record what changes in docs/spec.md.
