# Specification

<!--
Required on `main` by Tue Dec 8, 11:59 PM. Optional first version by
Wed Nov 25, 11:59 PM, for early feedback (no points). See requirements.md
(T3) and rubric.md (R6, R7).
Replace every "..." with your answer. Be specific: a new teammate should
be able to build from this document. Keep it up to date with what you
actually built.
-->

## Stack

| Part | Technology and version | Notes |
|---|---|---|
| Frontend | ... | ... |
| Backend | ... | ... |
| Database | ... | ... |
| Model provider and model | ... | ... |
| Hosting | ... | ... |

## Data model

Each table (or collection), its fields, and how the tables relate. A
diagram (Mermaid or an image in `docs/images/`) is welcome.

| Table / collection | Fields | Relations |
|---|---|---|
| ... | ... | ... |

## API

Every endpoint your backend provides.

| Method | Path | What it does | Who can call it (role) |
|---|---|---|---|
| ... | ... | ... | ... |

## Screens

Every screen, in the order of the main workflow, linked to its mock-up.

| # | Screen | Role(s) | Mock-up | What the user does there |
|---|---|---|---|---|
| 1 | ... | ... | `docs/mockups/...` | ... |

## Roles and access control

- Which roles exist, and what each one can see and do: ...
- How the backend enforces this on each request: ...

## AI pipeline

- What the model does in the main workflow: ...
- Unit 2 technique(s) (RAG, tool calling or an agent loop, structured
  output) and how each is used: ...
- Prompts (or a summary of each): ...
- Tools the model can call, if any, and what each may do: ...
- Output schema, and how the application checks the output before acting
  on it: ...
- Guardrails against prompt injection through each input path: ...
- Behavior when the model is slow, wrong or unavailable: ...
- Where a person can see why the AI decided something, and override it: ...

## Acceptance criteria

For each must-have feature, a testable statement of "done".

| Feature | Done when |
|---|---|
| ... | ... |

## Scope summary

Your counts, compared with the floor for your team size (requirements.md,
T4). Count only parts that do real work.

| Measure | Floor for your team size | Your count | Where to see them |
|---|---|---|---|
| Team size | — | ... | — |
| Screens in the main workflow | ... | ... | Screens table |
| User roles | ... | ... | Roles section |
| Tables or collections | ... | ... | Data model table |
| Working API endpoints | ... | ... | API table |

## Changes since the first version

Leave this empty in the first version. In the final version, list what
changed from your plan and why.

- ...
