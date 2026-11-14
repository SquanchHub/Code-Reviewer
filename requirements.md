# Final Project — Requirements

These are the rules every team **must** follow. For advice, project ideas and a description of
the expo, read [guidelines.md](guidelines.md). The guidelines are optional; this document is
not. The points for each part are in [rubric.md](rubric.md).

The final project is worth 13% of your course grade.

## Key dates

| Date | What happens |
|---|---|
| Wed Nov 11, 11:59 PM | Teams locked in Showcase. |
| Thu Nov 12 – Fri Nov 13 | Course staff create one GitLab repository per team from this template. |
| **Wed Nov 18, 11:59 PM** | **Proposal and mock-ups due** (T2). No slip days. |
| Sun Nov 22 | Your reviewer's feedback arrives as an issue in your repository. |
| Wed Nov 25, 11:59 PM | **Optional** first version of the specification, for early feedback (T3). |
| **Tue Dec 1, 11:59 PM** | **Proposal changes due** to earn back points (T2). |
| **Tue Dec 8, 11:59 PM** | **Final submission:** application, specification, documents, evaluation and video. No slip days. No exceptions. |
| **Fri Dec 11, 5:05–7:05 PM** | **Expo.** Attendance is required. Location to be announced. |

The Unit 3 exam is **not** in the Dec 11 slot. It is an online Canvas quiz proctored with
Honorlock. Details come separately.

## Tasks

### T0 — Verify AI session logging

Before any other work, every team member checks that Claude Code session logging works in this
repository:

1. Open a Claude Code session in the repository.
2. Have a short interaction (for example, ask it to explain a file).
3. Check that a new log file was created and committed in `ai_log/`. The logging hook in
   `.claude/` does this automatically.
4. Push your branch and check that the log file is on the remote.

Do this before any other task. Keep logging on for the whole project: your AI use is part of
your grade, and unlogged sessions cannot be credited. If you also use another AI tool, export
its conversations into `docs/` and name them in your member document (T9). You must be able to
explain any code in your repository, whether you or an AI wrote it.

### T1 — Team, repository and workflow

**Goal:** work as a team through reviewed merge requests, with every change traceable to its
author.

1. **Team.** A team has 2 to 4 students; a few teams that course staff filled have 5. Teams
   were formed in Showcase and locked on Nov 11; course staff placed students who were not on a
   team. Every member contributes a fair share of the work. Staff check the commit history of
   each member.
2. **Repository.** Work only in the GitLab repository that staff created for your team. Do not
   create a different repository for the project.
3. **Commit identity.** Before your first commit, run
   `git config user.email <your-netid>@wisc.edu` in the repository. Work is credited by commit
   email.
4. **Branches and merge requests.** Put each feature or fix on its own branch. Merge into
   `main` only through a merge request. GitLab requires one approval from someone who is not the
   author, and a passing pipeline, before a merge.
5. **Name a reviewer.** On each merge request, name one teammate in the **Reviewers** field.
   Share the reviewing: rotate who you name.
   - The named reviewer has **48 hours** from the request to approve or to comment with the
     changes they want.
   - If they do not respond in 48 hours, any other teammate may approve. In a team of two, add a
     TA or instructor as a reviewer instead.
6. **Small, described merge requests.** Keep each merge request to one feature or fix, and
   give it a description that says what it changes and how it was checked.
7. **Never force-push to `main`.**
8. **Never commit secrets:** no API keys, passwords, service-account key files, `.env` files
   or SSH keys. Keep the application's runtime secrets in the `.env` file on your server, which
   is never committed. Your pipeline signs in to Google Cloud without any stored secret (T6).
   You cannot create CI/CD variables yourself (only course staff can); if a job truly needs a
   stored secret, ask course staff to add it.

### T2 — Proposal and mock-ups (due Wed Nov 18, 11:59 PM)

**Goal:** plan the application and show its main screens before you build it.

1. Fill in [docs/proposal.md](docs/proposal.md) from the template.
2. Put mock-ups of the main screens of your main workflow in `docs/mockups/`: images (sketches,
   whiteboard photos, design-tool exports) or a static, clickable HTML mock-up with fake data.
   Link them from the proposal. See `docs/mockups/README.md`.
3. Merge both to `main` through an approved merge request before the deadline. No slip days.
4. **Feedback.** Your reviewer (a TA or instructor) scores the proposal and opens one issue in
   your repository titled **Proposal feedback**, by Sun Nov 22. It has your score and a
   checklist of requested changes. A proposal with no requested changes is approved.
5. **Earn back points.** Make the requested changes and merge them to `main` by
   **Tue Dec 1, 11:59 PM**. Each checklist item you address earns back half of the points it
   covers. Do not close the issue yourself; it is closed when the check runs.

### T3 — Specification (required Tue Dec 8; optional draft Wed Nov 25)

**Goal:** write the technical plan that your team builds from.

1. Write `docs/spec.md` from the template in [docs/spec.md](docs/spec.md). It covers the stack,
   the data model, the API, the screens, the AI pipeline, acceptance criteria for each
   must-have feature, and a scope summary (T4).
2. **Optional:** merge a first version to `main` by **Wed Nov 25, 11:59 PM** to get feedback,
   including a warning if your scope looks too small. This version earns no points.
3. **Required:** the final version is on `main` by **Tue Dec 8, 11:59 PM**. Keep it up to date
   with what you built, and list the changes since your first version in its last section.

### T4 — Build the application

**Goal:** a new, full-stack, intelligent application that solves a real problem for a real kind
of user.

**Original.** Build a new application from this template. Do not use a P1–P4 starter, or a copy
of any existing application, as its base. You can reuse small pieces and patterns from your own
earlier work and from open-source libraries; give credit in your README.

**Full-stack.** Any stack is allowed. State your choice and the reason in your proposal. Course
staff mainly support the stack taught in class (React and TypeScript, Python and FastAPI,
MySQL); if you choose a different one, your team is responsible for getting it working.

| Part | Requirement |
|---|---|
| Frontend | Runs in a web browser. |
| Backend | A server your team writes, in any language. All model calls go through it. |
| Database | A database server of any kind (relational or not). A hosted database or sign-in service (for example Supabase, Firebase, MongoDB Atlas or Neon) is allowed, but your own backend code still makes the model calls. |
| Containers | `docker compose up` starts the whole application on a new machine. `README.md` gives the exact steps. |

**Intelligent.**
1. The application's main job depends on a model, such as an LLM. If you remove the AI, the
   application can no longer do its main job. A chat window beside an ordinary application does
   not meet this requirement.
2. Use at least **one** technique from Unit 2 in a real way: retrieval (RAG), tool calling or an
   agent loop, or structured output that the application acts on.
3. All model calls go through your backend. The browser never holds model credentials.
4. Handle model failures. When the model is slow, wrong or unavailable, the application shows a
   useful message. It does not crash.
5. Any model provider is allowed. The course supports Gemini on Vertex AI, paid with your Google
   Cloud education credit (see the handout `gemini-api-setup.html`). Nobody is required to spend
   their own money.
6. **A local model** (for example through Ollama) is allowed only if your proposal explains
   **why** (for example, to save cloud cost) **and why the model is capable enough** for your
   application's main job: name the model and its size, show a short test on your real task (a
   few sample inputs and outputs), and say whether it runs fast enough on the hardware it will
   use, including the laptop at the expo. Your reviewer must approve it.

**Scope.** The application is at least as complex as P3 or P4. Meet the floor for your team size:

| Team size | Screens in the main workflow | User roles | Tables or collections | Working API endpoints |
|---|---|---|---|---|
| 2–3 | 4 | 2 (or 1 + a review or admin view) | 5 | 12 |
| 4 or more | 6 | 3 (or 2 + a review or admin view) | 7 | 18 |

These numbers are a floor, not a target to pad. Every screen, table and endpoint you count must
do real work in the application. Your specification states your counts (T3).

**No real personal data.** Do not collect or store real student records or any other real
personal data. Use synthetic or public data, and say where it came from in the README.
(Education data has legal protection, for example FERPA. Practice as if your users were real.)

### T5 — CI pipeline

**Goal:** every merge request is checked automatically.

1. `.gitlab-ci.yml` has at least one job in the **`lint`** stage and one in the **`test`**
   stage, and they run on every merge request:
   - `lint`: a linter, and a type check if your language has one.
   - `test`: unit tests. The tests mock the model, so they run without credentials.
2. The template already includes working jobs for React/TypeScript and FastAPI. If you use a
   different stack, replace those jobs with jobs for your tools, and keep the stage names.
3. Keep the SAST and secret-detection jobs that the template includes. Do not remove, skip or
   weaken any check to make the pipeline pass.
4. The pipeline passes on `main` at the deadline.

### T6 — Deployment

**Goal:** the application runs where people can use it.

1. **Deploy the application so it can be reached by URL.** The default, supported by course
   staff, is the GCP Compute Engine pattern from Lecture 14, paid with your Google Cloud credit.
   Other low-cost hosts are allowed; say which in your proposal. Examples: Google Cloud Run
   with a free database, Azure for Students, the hosts in the GitHub Student Developer Pack,
   Render or Koyeb, Vercel or Netlify functions, Oracle Cloud Always Free. Free tiers change
   often, so check the current terms. Watch for services that sleep when idle (the first
   request at the expo can be slow) and for short time limits on functions (model calls can be
   slow).
2. A CI/CD deploy job deploys from `main`, with **no stored secret**. Follow the deployment
   guide from P3 (`deployment_instructions.md` in your P3 repository): the deploy job gets a
   short-lived ID token from GitLab, and Google Cloud's Workload Identity Federation exchanges
   it for your deploy service account. In the guide's attribute condition, use **this**
   repository's path and the branch `main` instead of `production`. Values that are not secret
   (project ID, provider, service account) go in the job's `variables:` in `.gitlab-ci.yml`.
   - Developers cannot create CI/CD variables, so do not plan on them. If your host needs a
     stored secret (for example a deploy-hook URL on another host), ask course staff to add it
     as a masked, protected variable, and say so in your proposal.
3. The deployed URL is in `README.md`, and the application works from the expo room on Dec 11.
   Keep it running until course staff say you can shut it down.
4. **Local-run applications.** If your application is meant to run on the user's own machine
   (for example, because of sensitive data or a local model), you may skip the public
   deployment if your proposal gives the reason **and your reviewer approves it**. Then:
   - Add a CI **smoke-test** job instead of the deploy job. It starts the stack with
     `docker compose up`, waits for it, calls a health endpoint and one real API call (with the
     model mocked), then shuts it down.
   - Your video shows the application running, and at the expo it runs on your laptop.

   A smoke-test job is a good idea for every team, not only local-run teams.

### T7 — Evaluation of the AI feature

**Goal:** know how well your AI works, and show it.

1. Put an evaluation set of **at least 15 cases** for your main AI feature in `eval/`, in the
   format in `eval/README.md`. Each case has an input and the expected result, or the criteria
   that a good result must meet.
2. **At least 3** of the cases are **attacks** on your application, such as prompt injection
   through user input, uploaded files or retrieved documents. Tag them `security`.
3. Write a script that runs the set against the real model and scores it. **Run it yourselves
   and commit the results file** in `eval/` (format in `eval/README.md`). Course staff do not
   run your evaluation.
4. Write `docs/evaluation.md`: how you scored, the scores, the failures you found, and what you
   changed because of them. If you used a local model, say whether it was capable enough.
   Report failures honestly: an attack that got through, or a model that was not good enough,
   is worth reporting.

### T8 — Security, privacy and responsible AI

**Goal:** the application is safe to put in front of real users.

1. **Threat model.** `docs/threat-model.md` shows how data moves through the application,
   marks each trust boundary, and lists the threats you found. Include prompt injection through
   every path that reaches the model. For each threat, say how you reduced it or why you
   accepted it.
2. **Guardrails.** Treat all text that reaches the model as untrusted data: user input, uploaded
   files and retrieved documents. Check the model's output before the application acts on it.
3. **Access control.** Each role can reach only its own data and actions. Your specification
   says how this is enforced.
4. **Security findings.** Fix the SAST and secret-detection findings rated high or critical on
   `main`, or explain each one in the threat model.
5. **Fairness.** If your application makes or supports a decision about people (for example a
   grade, a placement, a flag, a ranking or a recommendation), test whether the results differ
   across groups, and report the results in `docs/evaluation.md`. If it makes no such decision,
   `docs/evaluation.md` must explain clearly what your application's outputs are and why none of
   them is a decision about a person.
6. **Human in control.** When the AI makes an important decision, a person can see why and can
   override it. Your specification or README says where.

### T9 — Documentation

On `main` at the deadline:

1. `README.md`: what the application does and for whom, the deployed URL (or how to run it
   locally, for an approved local-run application), how to run it locally, an architecture
   diagram, the data sources, and credits.
2. `docs/proposal.md`, updated if the plan changed; `docs/spec.md` (T3); `docs/evaluation.md`
   (T7); `docs/threat-model.md` (T8).
3. `docs/<your-netid>.md`, **one per member**: what you built, which AI sessions you used for
   it, and how you checked that the AI's work was correct.

### T10 — Video (due Tue Dec 8, 11:59 PM)

**Goal:** a short video that shows your application to someone who has never seen it.

1. Make a video of **1:45 to 2:30** that shows your real, running application (not mock-ups)
   going through the main workflow from start to end, and explains what the AI does and how
   you check its output. The guidelines recommend HyperFrames and give a suggested plan; any
   tool is allowed.
2. It must make sense without sound and without your team: use captions or on-screen text.
3. No secrets, keys or real personal data may appear on screen.
4. Commit the video as an MP4 at **`docs/video/demo.mp4`**, no larger than **50 MB**, to `main`
   by the deadline. See `docs/video/README.md`.

### T11 — Expo (Fri Dec 11, 5:05–7:05 PM)

1. Every member attends.
2. **Present.** In each of the two expo blocks, one member presents your project at your table
   with a 10-minute live demo. Two different members present, one in each block. At the start of
   each block, choose the presenter in Showcase. A staff member confirms that your team is
   presenting. If only one member of your team attends, that member presents once.
3. **Evaluate.** Every member evaluates other projects in Showcase: **at least 2** if you
   presented for your team, **at least 5** if you did not. Each evaluation has ratings **and** a
   few sentences of written feedback for the team. Ratings are due by the end of each block;
   you can finish the written feedback until 11:59 PM that night.
4. Teams receive the written feedback without the evaluator's name.
5. **If you cannot attend** because of a serious conflict, contact the instructor **before** the
   expo. You will present another way, and complete your evaluations by reviewing other teams'
   videos by Sun Dec 13, 11:59 PM.

## Submission checklist (Tue Dec 8, 11:59 PM)

- [ ] All work is on `main` through approved merge requests.
- [ ] The CI pipeline passes on `main`, with jobs in the `lint` and `test` stages and the
      template's security jobs.
- [ ] The deployed URL in `README.md` works (or, for an approved local-run application, the
      smoke-test job passes).
- [ ] `docker compose up` runs the application from a new clone.
- [ ] `docs/proposal.md`, `docs/spec.md`, `docs/evaluation.md`, `docs/threat-model.md` and every
      member's `docs/<netid>.md` are on `main`.
- [ ] `eval/` holds at least 15 cases (at least 3 tagged `security`) and the committed results.
- [ ] `docs/video/demo.mp4` is on `main` (50 MB or less).
- [ ] The Claude Code logs are in `ai_log/`. Logs from other AI tools are in `docs/`.
- [ ] There are no secrets anywhere in the repository or its history.
