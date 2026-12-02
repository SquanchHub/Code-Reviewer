# Viva — Team Work Split (Dec 1 → Dec 8)

This is the per-person summary of who owns what for the final week. The authoritative,
day-by-day task list with every delivery date and shared contract is **`docs/workplan.md`** —
read your column there before starting. **`docs/spec.md` is the design contract**; neither this
file nor the workplan changes the design.

## Shared context

- As of Tue Dec 1 evening there is no application code. Everything below is built this week.
- **Mock-first:** all development and tests run on the mock model (`MODEL_PROVIDER=mock`).
  Real Gemini is only for eval runs and the expo, and every real call and the deploy VM run on
  **Vincent's GCP project** (Arjun's credit is exhausted; Arjun gets IAM access, no key files).
- **Integration day is Fri Dec 4:** the student spine — upload → scrub → Feature Graph →
  mock review → readiness report — runs end to end on the mock model, deployed. The workplan
  lists the 8-step proof for Dec 4 evening.
- If any Dec 4 checklist step still fails at **noon Dec 5**, the cut order in the workplan
  starts. Every cut keeps the scope floor (6+ screens, 3 roles, 7+ tables, 18+ endpoints) and
  the student-spine acceptance criteria.
- **Dec 8 is a buffer and checklist day, not a build day.** Final submission Tue Dec 8,
  11:59 PM, no slip days. Expo Fri Dec 11, 5:05–7:05 PM, attendance required.

## Who owns what

### Arjun (kaneriya) — Model pipeline and evaluation

- **Builds:** the model pipeline — feature naming, question generation, the interviewer
  **agent loop** (hard core #2: tools `get_lines`, `get_feature_subgraph`, `verify_citation`,
  `record_score`; at most 6 tool calls per turn), and the deterministic scoring checks
  (band enum, evidence quote must be a substring of the answer, retry once then "not scored").
- **Evaluation (T7):** `eval/cases.jsonl` (15+ cases; the 3+ `security`-tagged attack cases
  come from Ben), the `eval/run_eval.py` script, the committed `eval/results.json` run against
  real Gemini, and **`docs/evaluation.md`** including reporting the fairness test results.
- **Expo:** presents **block 1**; does at least 2 peer evaluations.
- Watches the risk: mock-vs-real Gemini behavior differences.

### Ben (jzhang2789) — Ingestion and Feature Graph

- **Builds:** zip upload handling, the `detect-secrets` + file-name-rule scrub, file storage,
  the worker queue, and the **`ast` call graph** (hard core #1): symbol extraction, entry-point
  detection (routes, `__main__`, CLI), call edges, feature subgraphs, and the citation
  verifier.
- **Security docs (T8):** **`docs/threat-model.md`** (data flow, trust boundaries, prompt
  injection through every path, mitigations), the security eval cases, and the final
  secret scan before submission.
- Keeps **`docs/spec.md` "Changes since the first version"** current as cuts/changes land.
- **Expo:** does at least 5 peer evaluations (not presenting).
- Watches the risk: graph extraction quality on real student repos.
- Note: the graph answer keys come from Arjun's, Vincent's and Saeed's earlier projects —
  never Ben's — so the extractor's author never writes a key it is graded against.

### Saeed (smalmheiri) — Student frontend, Day-0 skeleton, video

- **Builds:** the **Day-0 layout skeleton** (S-1: backend/frontend scaffolding everyone
  branches off — Compose is Vincent's, the DB models Ben's, the AI schemas/mock/fixtures
  Arjun's), then all student screens except sign-in: repos dashboard, upload +
  Feature Graph (React Flow), mock review, readiness report, citation chips. Screens 6–7
  (instructor, admin) start Dec 5 after Vincent's endpoints exist.
- **Video (T10):** the 1:45–2:30 captioned **`docs/video/demo.mp4`** showing the real deployed
  app, understandable with no sound. Screen recordings depend on the deployed spine (Dec 4).
- **Expo:** presents **block 2**; does at least 2 peer evaluations.

### Vincent (vzhou2) — Platform, deploy, auth, instructor/admin

- **Builds:** Docker Compose, the **WIF deploy job** (no stored secrets; aud
  `https://git.doit.wisc.edu`, this repo's path, branch `main`) and the VM on **his GCP
  project**; auth (JWT cookie, roles, `require_role`) and the sign-in screen; mastery
  computation and the report endpoint; all instructor and admin endpoints (mostly thin CRUD —
  the workplan tags each endpoint's difficulty); the **access-control test suite** (404/403
  matrix from the spec's acceptance criteria).
- **Docs:** the final **README.md** (deployed URL, run steps, architecture diagram, data
  sources, credits) and running the **fairness test** (results reported in Arjun's
  evaluation.md).
- **Expo:** does at least 5 peer evaluations (not presenting).
- Watches the risk: the single funded GCP project everything deploys and evals on.

## Standing rules (graded — they apply to every member)

| Rule | Why |
|---|---|
| Small, single-feature MRs with real descriptions; all work reaches main through approved MRs | R8; T1 |
| Name one teammate in the Reviewers field per the workplan's rotation table (§7); team target 24h to respond, 4h on Dec 7–8 (GitLab rule: 48h) | R9 (2 pts, per member) |
| Claude Code session logs in `ai_log/` on **at least 2 different days** | R10 (3 pts, per member) |
| `docs/<your-netid>.md` — what you built, which AI sessions, how you checked the AI's work — by **Dec 7** | R12 (2 pts, per member) |
| Never commit a secret, even on a branch — no keys, `.env`, tokens, sign-in files | R13; T1 |
| Fair share: each member needs ≥15% of the work (commits, MRs, reviews, logs are checked) | Grading note |
| Tests mock the model; never weaken or skip a CI check | R11; T5 |

## Key dates

| Date | What must be true |
|---|---|
| Tue Dec 1–Wed Dec 2 | Day-0 scaffolding MRs merged; everyone building in their own area |
| Wed Dec 3 (EOD) | `/api/health` returns 200 from the CI deploy job on Vincent's VM |
| Fri Dec 4 (19:00) | Student spine end-to-end on mock, deployed — the workplan's 8-step proof |
| Sat Dec 5 (noon) | Cut order starts if any Dec 4 proof step still fails |
| Sun Dec 6 (18:00) | Must-have checkpoint: every acceptance row passes deployed; stretch only after this; VM switches to Gemini that evening |
| Mon Dec 7 (18:00) | Feature freeze; member docs, video and docs open as MRs; last feature MR opened by noon |
| Tue Dec 8 | Buffer + submission checklist; everything merged by 20:00; submit by 11:59 PM |
| Fri Dec 11 | Expo: Arjun block 1, Saeed block 2; Ben and Vincent evaluate 5+ each |

## Top risks

1. **Graph extraction on real repos** (Ben) — the Feature Graph's answer-key accuracy gates the
   acceptance criteria; start with the smallest test repo.
2. **Mock-vs-real model drift** (Arjun) — prompts tuned on the mock may behave differently on
   Gemini; run a real smoke call early, not on Dec 6.
3. **One funded GCP project** (Vincent) — deploy, eval runs and the expo all depend on it;
   watch the credit balance and keep the VM small.
