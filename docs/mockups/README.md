## What the application does

1. **Sign in and pick a repository.** NetID accounts with student and instructor roles; a student sees only their own repositories. (`docs/mockups/01-sign-in.html`, `docs/mockups/02-repos.html`)
2. **Upload.** The student uploads a zip of their repo. Secrets (`.env`, keys, tokens) are scrubbed in deterministic code before anything reaches the model. (`docs/mockups/03-upload-codemap.html`)
3. **Code map.** Static parsing finds modules and functions; the model summarizes notable implementation choices, every claim carrying a file:line citation that the backend verifies resolves to real lines. (`docs/mockups/03-upload-codemap.html`)
4. **Mock review.** A timed chat interview over questions grounded in the student's actual code, grouped by theme (design choices, data flow, error handling, tradeoffs). The agent asks, probes with follow-ups, and scores each answer on a rubric (correctness, specificity, tradeoff awareness), quoting the code as evidence. Explanations unlock only after the student attempts an answer — a coach, not a cheat sheet. (`docs/mockups/04-interview.html`)
5. **Readiness report.** A heat map over the repo: what the student explained well versus could not, with one-click re-practice. Sessions are logged as xAPI statements. (`docs/mockups/05-readiness.html`)

**Second role:** instructors see an anonymized, opt-in class readiness view — which themes the class is weakest on before reviews — never individual students by name. (`docs/mockups/06-instructor.html`)

## Mock-ups

| Screen | Mock-up file | What the user does there |
|---|---|---|
| Sign in | `docs/mockups/01-sign-in.html` | Sign in with NetID; roles: student, instructor |
| Repository dashboard | `docs/mockups/02-repos.html` | See uploaded repos and readiness; start practice or upload |
| Upload & code map | `docs/mockups/03-upload-codemap.html` | Drop the zip, confirm the scrub, browse the cited code map |
| Mock review | `docs/mockups/04-interview.html` | Answer timed questions, expand citations inline, see rubric scores |
| Readiness report | `docs/mockups/05-readiness.html` | Read the heat map, pin weak areas, start re-practice |
| Instructor view | `docs/mockups/06-instructor.html` | See anonymized class readiness and weak themes |

- Which potential user did you show the mock-ups to, and what did you change because of it? Not yet shown — we will walk the classmates we spoke with (and a TA) through them by Nov 25 (see Schedule) and record what changes in docs/spec.md.