# Final Project — Rubric

The final project is worth **100 points** (13% of your course grade). This file is the grading
contract: every point comes from an item below. The rules themselves, and the dates, are in
[requirements.md](requirements.md); each item names the task (`T*`) it grades.

How grading works:

- **Your reviewer** (a TA or instructor) grades your proposal and mock-ups, your specification
  and your video. The same person reviews all three for your team.
- **Your repository** is graded at the deadline: its history, merge requests, pipeline,
  documents, evaluation results and code. There is no code review meeting.
- **Showcase** records the expo: who presented, the staff check that your team presented, the
  ratings and written feedback from other students, and your own evaluations.

Items are team scores unless they say **each member**. R28 is a team item with one per-member
rule: a member who does not attend the expo gets 0 on it.

## Proposal and mock-ups (15 points)

Graded by your reviewer from `docs/proposal.md` and `docs/mockups/` as they were on `main` at
the deadline (Wed Nov 18, 11:59 PM). Every point you lose comes with a requested change in your
**Proposal feedback** issue. For each change you make by Tue Dec 1, 11:59 PM, you earn back half
of the points it covers.

### R1 — Problem and user (3 points)
**Assesses:** T2
**Criteria:**
- The proposal names a specific user and the problem they have today.
- It says who you talked to about the problem, and what you learned.

**What graders examine:** the proposal.

### R2 — Workflow and mock-ups (4 points)
**Assesses:** T2
**Criteria:**
- The main workflow is described step by step from the user's point of view.
- Mock-ups of the main screens show that workflow, and the proposal links to them.

**What graders examine:** the proposal and `docs/mockups/`.

### R3 — AI as the core (3 points)
**Assesses:** T2, T4
**Criteria:**
- The proposal explains what the model does that ordinary code cannot, and which Unit 2
  technique the application uses.
- It says what happens when the model is wrong or unavailable.
- If you plan a local model: why, and why it is capable enough.

**What graders examine:** the proposal.

### R4 — Priorities and schedule (2 points)
**Assesses:** T2
**Criteria:**
- Features are sorted into must have, should have and nice to have.
- The schedule is believable and names an owner for each milestone.

**What graders examine:** the proposal.

### R5 — Evaluation, risks and stack (3 points)
**Assesses:** T2, T6, T7, T8
**Criteria:**
- The proposal has a plan for evaluating the AI feature and for its security, privacy and
  fairness risks.
- It names the stack and the host, with a reason for each choice that differs from the course
  default (including a local-run application).

**What graders examine:** the proposal.

## Specification (10 points)

Graded by your reviewer from the version of `docs/spec.md` on `main` at the final deadline
(Tue Dec 8). The optional Nov 25 version earns no points.

### R6 — Complete and specific (6 points)
**Assesses:** T3
**Criteria:**
- Every section of the template is filled in.
- It is specific enough that a new teammate could build from it.
- The scope summary states your counts.

**What graders examine:** the specification.

### R7 — Matches the application (4 points)
**Assesses:** T3
**Criteria:**
- The specification describes the application you built.
- Changes from your plan are listed and explained. A changed plan does not lose points; a gap
  that is not explained does.

**What graders examine:** the specification, the README and the video.

## Process (15 points)

### R8 — Merge requests (2 points)
**Assesses:** T1
**Criteria:**
- The work reached `main` in many merge requests, each one a feature or fix, not in a few large
  ones.
- Merge requests have descriptions that say what they change.

**What graders examine:** the merge requests and the history of `main`.

### R9 — Review duty (2 points, each member)
**Assesses:** T1
**Criteria:**
- When you are the named reviewer, you approve or comment within 48 hours of the request.
- Each review you miss costs you 1 point, up to 2. The author of a merge request is never
  charged.

**What graders examine:** reviewer requests, approvals and comments on each merge request.

### R10 — AI session logs (3 points, each member)
**Assesses:** T0
**Criteria:**
- You have Claude Code session logs in `ai_log/` on at least two different days.

**What graders examine:** `ai_log/` and the commit history, by your commit identity.

### R11 — CI pipeline (4 points)
**Assesses:** T5
**Criteria:**
- The pipeline has at least one job in the `lint` stage and one in the `test` stage, and the
  jobs run real checks.
- The template's SAST and secret-detection jobs still run. No check was removed, skipped or
  weakened to make the pipeline pass.

**What graders examine:** `.gitlab-ci.yml` and the pipeline.

### R12 — Your member document (2 points, each member)
**Assesses:** T9
**Criteria:**
- `docs/<your-netid>.md` says, in your own words, what you built, which AI sessions you used for
  it, and how you checked the AI's work.

**What graders examine:** each member's document and `ai_log/`.

### R13 — No secrets (2 points)
**Assesses:** T1
**Criteria:**
- No API keys, passwords, key files or `.env` files anywhere in the repository or its history.

**What graders examine:** the repository and its full history.

## Product (20 points)

### R14 — Full-stack application (6 points)
**Assesses:** T4, T6
**Criteria:**
- The application has a browser frontend, a backend server your team wrote, and a database.
- `docker compose up` starts the whole application. The README gives the steps.
- A CI/CD job deploys `main` to a URL that works. For an approved local-run application, a
  smoke-test job takes the place of the deploy job.

**What graders examine:** the compose file, the pipeline, the README and the deployed
application.

### R15 — Intelligent application (7 points)
**Assesses:** T4
**Criteria:**
- The AI does the application's main job. Without it, the application cannot do that job.
- At least one Unit 2 technique is used in a real way: retrieval (RAG), tool calling or an agent
  loop, or structured output that the application acts on.
- All model calls go through your backend; the browser never holds model credentials.
- Model failures are handled with a useful message, not a crash.

**What graders examine:** the code, the specification and the README.

### R16 — Scope (7 points)
**Assesses:** T3, T4
**Criteria:**
- The application meets the scope floor for your team size in requirements.md (T4).
- The screens, roles, tables and endpoints counted do real work.

**What graders examine:** the code and the specification's scope summary.

## Evaluation, security and responsible AI (10 points)

### R17 — Evaluation set and results (2 points)
**Assesses:** T7
**Criteria:**
- `eval/` holds at least 15 cases, each with an input and an expected result or criteria.
- The committed results file covers the cases.

**What graders examine:** `eval/`.

### R18 — Evaluation report (2 points)
**Assesses:** T7
**Criteria:**
- `docs/evaluation.md` gives the scores, the failures you found, and at least one change you made
  because of them.

**What graders examine:** `docs/evaluation.md` and `eval/`.

### R19 — Threat model and access control (2 points)
**Assesses:** T8
**Criteria:**
- `docs/threat-model.md` shows how data moves, marks the trust boundaries, and lists the threats,
  including prompt injection through every path that reaches the model, each with how you
  reduced or accepted it.
- Each role can reach only its own data and actions, and the specification says how this is
  enforced.

**What graders examine:** the threat model, the specification and the code.

### R20 — Attack cases (1 point)
**Assesses:** T7
**Criteria:**
- At least 3 evaluation cases are attacks, tagged `security`, and the results show whether your
  guardrails held. An attack that got through and was reported still earns this point.

**What graders examine:** `eval/`.

### R21 — Security findings (1 point)
**Assesses:** T8
**Criteria:**
- SAST and secret-detection findings rated high or critical on `main` are fixed, or explained
  in the threat model.

**What graders examine:** the security reports of the pipeline on `main`, and the threat model.

### R22 — Fairness and human control (2 points)
**Assesses:** T8
**Criteria:**
- A fairness test across groups is reported in `docs/evaluation.md`; or, if the application makes
  no decision about people, the document explains clearly what its outputs are and why none of
  them is such a decision.
- When the AI makes an important decision, a person can see why and can override it, and the
  specification or README says where.

**What graders examine:** `docs/evaluation.md`, the specification, the README and the code.

## Video (10 points)

Graded by your reviewer from `docs/video/demo.mp4` on `main` at the final deadline.

### R23 — The application at work (4 points)
**Assesses:** T10
**Criteria:**
- The video shows your real, running application, not mock-ups, going through the main workflow
  from start to end.

### R24 — How the AI works (3 points)
**Assesses:** T10
**Criteria:**
- It explains what the AI does in the application, and how you check that its output is correct.

### R25 — Clear to a new viewer (2 points)
**Assesses:** T10
**Criteria:**
- It makes sense without sound and without your team: captions or on-screen text.
- It states the problem and who the user is.

### R26 — Length and safety (1 point)
**Assesses:** T10
**Criteria:**
- It is between 1:45 and 2:30 long.
- No secrets, keys or real personal data appear on screen.

## Peer evaluation of your demo (10 points)

### R27 — Ratings from other students (10 points)
**Assesses:** T11
**Criteria:**
- Students who visit your table rate your demo in Showcase from 1 to 5 on five qualities: the
  problem and the user, AI as the core, a working product, responsible design, and the
  presentation.
- Your highest and lowest ratings are dropped and the rest are averaged. Points =
  5 + 5 × (average − 1) / 4. An average of 1 earns 5 points, 3 earns 7.5, and 5 earns 10.
- Your points depend only on your own ratings, not on your rank. Rating other teams low does
  not raise your score.
- If your team receives fewer than 5 ratings, your video score (R23–R26) is used, scaled to 10.

## Expo participation (10 points)

### R28 — Your team presented (3 points)
**Assesses:** T11
**Criteria:**
- Two different members each presented one expo block, confirmed by course staff. One confirmed
  block earns half.
- If only one member of your team attends, that member presents once and earns the full 3
  points.
- This is a team item with one exception: a member who does not attend the expo gets 0 on R28
  (and on R29), whatever the team's score.

### R29 — Your evaluations (7 points, each member)
**Assesses:** T11
**Criteria:**
- You evaluated at least 2 other projects if you presented for your team, and at least 5 if you
  did not.
- An evaluation counts only with ratings **and** a few sentences of written feedback.
- Partial credit is proportional: 4 of 5 earns 5.6 points.
- If you arranged an excused absence with the instructor in advance, your video reviews count
  in place of expo evaluations (T11).

**What graders examine:** the Showcase records of the expo.

## How team scores become individual scores

R9, R10, R12 and R29 are scored for each member separately. Every other item is a team item. R28
is a team item, but a member who does not attend the expo gets 0 on it.
Every member who did a fair share of the work receives the team score on the team items. A fair
share is at least 60% of an equal share: 30% in a team of two, 20% in a team of three, 15% in a
team of four, 12% in a team of five. A member below that share receives a reduced share of the
team items, scaled by a contribution factor between 0 and 1, based on commits, merge requests,
reviews and session logs. If a teammate stops responding, tell course staff as early as possible.

## Point summary

| Part | Items | Points |
|---|---|---|
| Proposal and mock-ups | R1–R5 | 15 |
| Specification | R6–R7 | 10 |
| Process | R8–R13 | 15 |
| Product | R14–R16 | 20 |
| Evaluation, security and responsible AI | R17–R22 | 10 |
| Video | R23–R26 | 10 |
| Peer evaluation of your demo | R27 | 10 |
| Expo participation | R28–R29 | 10 |
| **Total** | | **100** |

## Grading notes

- **Your grade report** for R8–R22 is written to your repository after the deadline. It is
  provisional. If it contains an error, fill out the
  [regrade form](https://docs.google.com/forms/d/e/1FAIpQLSdFZdDKutcWadp7z8guFG5F90IXenQQewiKMRdgOWf9QKRJ-g/viewform)
  within one week. Name the item, what the report says, and the evidence it got wrong. Use the
  same form for any other score in this rubric.
- **AI use** is expected and allowed everywhere. Every member must be able to explain any part
  of the project, whether they or an AI wrote it.
- **Honest reporting is rewarded.** Failures you find and report in your evaluation, including
  attacks that got through, earn points; hidden failures do not.
