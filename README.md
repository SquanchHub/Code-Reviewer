## Your Team

- Ben Zhang (jzhang2789@wisc.edu)
- Arjun Kaneriya (kaneriya@wisc.edu)
- Saeed Almheiri (smalmheiri@wisc.edu)
- Vincent Zhou (vzhou2@wisc.edu)

Reach your partner directly by emailing the address above — it's their @wisc.edu NetID email.
---

# Final Project — Full-Stack Smart Application

This repository is the starting point for your team's final project. It is
almost empty on purpose: the final project is **greenfield**, so your team
designs and builds the application from the start.

Read these documents first:

- **[requirements.md](requirements.md)** — the rules every team must
  follow, and the key dates.
- **[rubric.md](rubric.md)** — how the project is graded.
- **[guidelines.md](guidelines.md)** — advice, project ideas in education,
  and how the Dec 11 expo and judging work.

## What is in this template

| Path | What it is |
|---|---|
| `requirements.md`, `rubric.md`, `guidelines.md` | The project documents. |
| `docs/proposal.md` | The proposal template. Due **Wed Nov 18, 11:59 PM**. |
| `docs/mockups/` | Your mock-ups of the main screens, due with the proposal. |
| `docs/spec.md` | The specification template. Required **Tue Dec 8**; optional first version Wed Nov 25. |
| `docs/video/` | Your 2-minute video, `demo.mp4`, due **Tue Dec 8**. |
| `eval/` | Your evaluation cases and results. |
| `.claude/` | The Claude Code hook that logs your AI sessions to `ai_log/`. Do not remove it. |
| `ai_log/` | Your AI session logs (written by the hook). |
| `.gitlab-ci.yml` | The start of your CI pipeline: lint and test jobs for the course stack, SAST and secret detection. Add your deploy job. |
| `.gitignore` | Keeps `.env` files, credentials and build output out of Git. |

## Your first steps

1. Every member: open a Claude Code session in this repository and confirm
   that a log file appears in `ai_log/` (requirements.md, T0).
2. Every member: `git config user.email <your-netid>@wisc.edu`.
3. Fill in `docs/proposal.md` and add your mock-ups on a branch, then open a
   merge request and name a teammate as reviewer.

## Replace this README

By the final deadline, this README must describe **your** application:
what it does and for whom, the deployed URL, how to run it locally, an
architecture diagram, the data sources and credits (requirements.md, T9).
