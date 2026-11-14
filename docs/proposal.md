# Project Proposal

<!--
Due Wed Nov 18 at 11:59 PM, on `main` through an approved merge request,
together with your mock-ups in docs/mockups/. No slip days.
Replace every "..." with your answer. Keep each section short: bullets
and tables are fine. Your reviewer reads this to score it and to approve
the plan or ask for changes. See requirements.md (T2) and rubric.md (R1-R5).
-->

## Team

| Name | NetID | Main area of responsibility |
|---|---|---|
| ... | ... | ... |

## Problem and user

> **Read this before you choose a problem.**
>
> **1. Look beyond college.** College is only one stage of education.
> If your team does not have an idea yet, start from the education map in
> [guidelines.md](../guidelines.md#build-for-education). It shows
> elementary, middle and high school; teachers, counselors and
> special-education staff; parents and families; school and district
> offices; and training for a first job. Many good problems are in places
> where you are not the user. That is a reason to talk to someone who is.
>
> **2. Talk to a real potential user before you write this proposal.**
> This is the most important step in the proposal. Find at least one
> person who could use your application: a teacher, a parent, an advisor,
> a student at a different stage, a staff member. A teammate does not
> count. Ask how they deal with the problem today and what would help.
> Then show them your mock-ups. Their answers will change your design.
> Write down who they are (a role is enough, for example "a 4th-grade
> teacher in Madison"), what they told you, and what you changed because
> of it.

- **Who is the user?** ...
- **What problem do they have today?** ...
- **How do they deal with it now?** ...
- **Who did you talk to about it (their role, not a teammate), and what
  did you learn?** ...
- **What did you change in your plan because of that conversation?** ...

## What the application does

Describe the main workflow from the user's point of view, step by step.
Link each step to its mock-up.

1. ...

## Mock-ups

Put the mock-ups of your main screens in `docs/mockups/` (images, or a
static clickable HTML mock-up with fake data) and list them here.

| Screen | Mock-up file | What the user does there |
|---|---|---|
| ... | `docs/mockups/...` | ... |

- Which potential user did you show the mock-ups to, and what did you
  change because of it? ...

## Why AI is the core

- What does the model do that ordinary code cannot do? ...
- Which Unit 2 technique(s) do you use (RAG, tool calling / agent loop,
  structured output)? ...
- Which model and provider? ...
- What happens when the model is wrong or unavailable? ...
- **Only if you use a local model** (for example through Ollama): why,
  and why is it capable enough for the main job? Name the model and its
  size, show a short test on your real task (a few sample inputs and
  outputs), and say whether it runs fast enough on the hardware it will
  use, including the expo laptop. ...

## Features

| Priority | Feature |
|---|---|
| Must have | ... |
| Should have | ... |
| Nice to have | ... |

## Architecture

A diagram (Mermaid, an image in `docs/images/`, or ASCII) of the frontend,
backend, database, model provider and any other services, with arrows for
the data flow.

...

## Data

- What data does the application use, and where does it come from? (No
  real personal data: see requirements.md, T4.) ...
- Does it use an education data standard (OneRoster, Ed-Fi, xAPI, Open
  Badges, ...)? ...

## Risks: security, privacy and fairness

- What could an attacker do through the model (for example prompt
  injection)? ...
- Does the application make or support decisions about people? How will
  you test fairness? ...
- Where does a person stay in control? ...

## Evaluation plan

- What does a good result from the AI feature look like? ...
- How will you build at least 15 evaluation cases, and how will you score
  them? ...

## Stack and why

| Part | Your choice | Why (required if it differs from the course stack) |
|---|---|---|
| Frontend | ... (course stack: React + TypeScript) | ... |
| Backend | ... (course stack: Python + FastAPI) | ... |
| Database | ... (course stack: MySQL) | ... |
| Model provider | ... (course default: Gemini on Vertex AI) | ... |

## Deployment

- Where will the application run? (GCP Compute Engine as in Lecture 14,
  or another host and why.) ...
- **Only if your application is meant to run locally** instead of at a
  public URL: why? (Your reviewer must approve this; see requirements.md,
  T6.) ...

## Schedule

| By | Milestone | Owner(s) |
|---|---|---|
| Nov 18 | Proposal merged; "hello world" stack deployed | ... |
| Nov 25 | Optional first version of docs/spec.md | ... |
| Dec 1 | Core workflow works from start to end | ... |
| Dec 6 | Evaluation, threat model, fairness test done | ... |
| Dec 8 | Final submission, including the video | ... |
