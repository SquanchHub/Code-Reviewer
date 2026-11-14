# Final Project — Guidelines

This document gives advice, not rules. The full list of requirements
will be in your team's repository when it is created. These guidelines
describe what we recommend: what to build, how to plan it, and how the
expo on **Fri Dec 11** works.

## Build for education

We strongly encourage you to build an application for **education**:
schools, colleges, the people who learn there, and the people who teach
and support them. You can choose another field, but education gives you
three advantages:

- **You know the users.** You have been a student for most of your life.
  Teachers, TAs, advisors and administrators are around you every day, and
  you can ask them what is hard about their work.
- **It is a real industry with real software.** Every learner touches many
  systems between kindergarten and a first job. Many of those systems are
  old, separate from each other, and hard to use. AI can help in many of
  them.
- **The problems need the skills from Unit 3.** Education software holds
  data about children and students. Laws protect that data. Decisions
  about learners must be fair and must be open to review. Your threat
  model, guardrails and fairness tests will be about real risks.

The map below shows the field: the stages of a learner's path, the
organizations that run education, the main kinds of software, the data
standards that connect them, and the laws that govern them. Any box on
this map can be the start of a project.

![The technology landscape in education: learner stages from elementary
school to a job, education organizations, key software systems, data
standards, and laws](docs/images/education-technology-landscape.jpg)

A few terms from the map that you may not know:

| Term | Meaning |
|---|---|
| **SIS** | Student Information System: enrollment, schedules, grades and attendance. |
| **LMS** | Learning Management System, such as Canvas: course content, assignments and grades. |
| **IEP** | Individualized Education Program: the legal plan of services for a K-12 student with a disability (law: IDEA). |
| **Rostering** | Sending the lists of courses, sections and students from the SIS to other systems. |
| **SLDS** | Statewide Longitudinal Data System: a state's long-term record of students across schools and years. |
| **Articulation** | The agreement about which courses at one school count as which courses at another. |
| **Ed-Fi, 1EdTech (OneRoster, LTI), xAPI, Open Badges** | Open data standards that let these systems exchange data. |
| **FERPA, COPPA, PPRA, IDEA** | US laws on student records, children's online privacy, student surveys, and special education. |

## Project ideas

These ideas cover the whole map, from elementary school to a first job.
Use one as it is, combine two, or use them to find your own idea. Each
idea names the user, the AI work at its core, and a small first version
that a team can finish in four weeks.

### Elementary and middle school

**1. Family message translator.** *Users: teachers and families.* A
teacher writes a note home once. The application rewrites it in plain
language and translates it into each family's language. It keeps dates,
names and actions exactly right, and lets families ask follow-up
questions about the class calendar.
*AI core:* structured output that keeps the facts fixed, plus RAG over
the class calendar.
*First version:* two languages, one class calendar, and a check that
every date in the original also appears in each translation.

**2. Reading-level adapter.** *Users: teachers of mixed-level classes.*
Upload a text. The application makes versions at three reading levels,
keeps the key vocabulary, and writes questions for each version.
*AI core:* structured generation with checks, such as a readability
score and a vocabulary list.
*First version:* three levels, a readability score shown on each, and
a teacher review page.

**3. IEP goal and progress assistant.** *Users: special education
teachers.* From a teacher's notes, draft measurable IEP goals. Track
progress data against them. Warn when a required service was missed.
*AI core:* structured output that matches a goal format, and a progress
summary that cites the data points.
*First version:* synthetic students only, a goal draft that the teacher
must approve, and one progress chart.

### High school

**4. Adaptive practice tutor.** *Users: students learning one subject.*
The tutor gives practice problems at the right level. It gives hints, not
answers, and it keeps a simple record of what each student has mastered.
*AI core:* an agent with tools to check answers, choose the next
problem, and update mastery.
*First version:* one topic (for example linear equations), a mastery
model you can explain, and a guard against giving away the answer.

**5. Rubric-based feedback assistant.** *Users: teachers grading
writing.* The teacher uploads a rubric and student drafts. The
application drafts feedback for each rubric row and quotes the student's
own words as evidence. The teacher edits and sends it.
*AI core:* structured output per rubric criterion, with citations.
*First version:* one rubric, synthetic essays, and a fairness test that
changes only the student's name and checks that the feedback stays the
same.

### College and university

**6. Transfer credit evaluator.** *Users: transfer students and
registrar staff.* Paste a course description or syllabus from another
school. The application finds the closest UW–Madison course, explains the
match with cited evidence, and sends the result to a person for the final
decision.
*AI core:* RAG over a course catalog, and a structured comparison of
learning outcomes.
*First version:* one department's catalog, a confidence level, and an
approve or reject page for staff.

**7. Financial aid offer explainer.** *Users: admitted students and their
families.* Upload two or three aid offers. The application turns each one
into the same table (grants, loans, work-study, net cost) and explains
the terms in plain words.
*AI core:* document extraction to a fixed schema, and a calculation tool
so the model never does arithmetic itself.
*First version:* synthetic offer letters, side-by-side comparison, and a
clear "this is not financial advice" boundary.

**8. Early-alert advisor dashboard.** *Users: academic advisors.* From
LMS activity (synthetic), find students who may need help. Explain each
alert in plain words, and let the advisor write and track outreach.
*AI core:* a summary of each student's activity that cites the data, and
a drafted outreach message.
*First version:* one course's synthetic activity data, alerts with
reasons, and a fairness report across student groups.

### Graduate school and work

**9. Skills portfolio and digital badges.** *Users: students preparing
for jobs.* Students add project evidence (repositories, reports). The
application suggests the skills the evidence shows, maps them to a skills
framework, and issues verifiable badges in the Open Badges format.
*AI core:* evidence-to-skill matching with citations, and structured
output that is valid against the badge format.
*First version:* one skills framework, badge JSON that passes a
validator, and a public profile page.

**10. Career path coach.** *Users: students choosing courses.* Compare a
student's courses and projects with real job postings. Show the skill
gaps and suggest courses or projects that close them.
*AI core:* RAG over job postings and a course catalog, and an agent that
builds a plan.
*First version:* one career area, a saved collection of postings, and a
plan with a cited reason for each step.

### Behind the scenes: data and standards

**11. State data report checker.** *Users: school district data staff.*
Districts must send data files to the state, and errors cost time and
funding. The application checks a file against the rules, explains each
error in plain language, and suggests a fix.
*AI core:* rule checks done in code, with the model explaining errors and
proposing fixes that the code checks again.
*First version:* one file type, about 20 rules, and synthetic files with
known errors as your evaluation set.

**12. Training content to micro-lessons.** *Users: workforce and
continuing-education trainers.* Turn a long manual into short lessons
with quizzes. Record learner activity as xAPI statements.
*AI core:* chunking and structured lesson generation, with a check that
each quiz answer is supported by the source text.
*First version:* one manual, five lessons, and an xAPI log you can show.

## Choose and scope your project

- **One core workflow, done well.** Judges remember a project that does
  one thing completely and reliably. A list of half-done features does
  not impress them. Plan "must have", "should have" and "nice to have",
  and finish the "must have" items first.
- **Talk to one real user** this week: a TA, a teacher you know, an
  advisor, a family member. Ask what takes their time. Put what you learn
  in the proposal.
- **Make your data early.** Use AI to generate realistic synthetic data,
  then check it by hand. Good synthetic data makes a better demo and a
  better evaluation set.
- **Use the standards if they fit.** A project that reads or writes a real
  format (OneRoster CSV, Ed-Fi, xAPI, Open Badges) shows that it could
  connect to real school systems.

## Suggested timeline

| Week | Goal |
|---|---|
| Nov 4 – Nov 11 | Form the team in Showcase. Choose the problem. Talk to a user. |
| Nov 12 – Nov 18 | Write the proposal. Make mock-ups of the main screens and show them to your user. Build a "hello world" stack and deploy it, so that deployment problems appear early. |
| Nov 19 – Dec 1 | Make the changes from your **Proposal feedback** issue and merge them by **Tue Dec 1** to earn back points. Write the specification; submit an optional first version by **Wed Nov 25** for early feedback. Build the core workflow from start to end. Start the evaluation set. |
| Dec 1 – Dec 6 | Evaluation, threat model, guardrails, fairness test, finishing work. Stop adding features. |
| Dec 7 – Dec 8 | Update the specification to match what you built. Documentation and final checks. Make the 2-minute video. Submit by **Tue Dec 8**. |
| Dec 9 – Dec 10 | Rehearse the 10-minute live demo with a timer. |

## Work the way the course taught you

- Write a `CLAUDE.md` for your repository early: the stack, how to run
  the tests, and your team's rules. Use the Elephant-Goldfish workflow from
  Lecture 4.
- Ask the AI for small changes that you can check. Read every merge request
  before you approve it.
- Mock the model in unit tests. Test the real model with your evaluation
  set.
- For a deployed server on Google Cloud, use a service account attached
  to the VM. Do not copy your personal sign-in file to the server. If the
  stack runs out of memory on an `e2-micro`, use a larger machine type and
  check your credit.

## Mock-ups, video and live demo

### Mock-ups (proposal week)

Draw the main screens **before** you write code. A mock-up shows what
the user sees and does at each step of the main workflow. It is much
cheaper to change a drawing than a finished screen.

- Start rough: paper, a whiteboard photo, or a design tool such as Figma.
- Or ask Claude Code to build a **static HTML mock-up**: clickable pages
  with fake data and no backend. Keep it separate from your real
  frontend code.
- Show the mock-ups to the user you talked to. Change them based on what
  they say, before you build.
- Use the mock-ups in your proposal to show the workflow.

### The 2-minute video

Each team makes a **2-minute video** of its application. We recommend
**[HyperFrames](https://hyperframes.heygen.com/)**, an open-source tool
from HeyGen. You write each scene as HTML, CSS and JavaScript, preview it
in the browser, and render it to an MP4 file. Because the video is code,
Claude Code can build it with you, and you can change it like any other
code.

**Set up** (once per computer):

1. HyperFrames needs **Node.js 22 or later** and **FFmpeg**. The course
   setup installed Node 20, so check with `node --version`. If it shows
   v20, install Node 22 with a version manager such as `nvm`
   (`nvm install 22`), so your other projects keep Node 20.
2. To let Claude Code build the video with you, install the HyperFrames
   skills in the folder where you run Claude Code:
   `npx skills add heygen-com/hyperframes`.

**Make the video:**

```bash
npx hyperframes init demo-video    # create a video project
cd demo-video
npx hyperframes preview            # preview in the browser, live reload
npx hyperframes render             # render to MP4
```

With the skills installed, you can also ask Claude Code, for example:
"Using /hyperframes, make a 2-minute video of our app from these screen
recordings and this script."

**Suggested plan for the 2 minutes:**

| Time | Content |
|---|---|
| 0:00 – 0:15 | The problem and the user. |
| 0:15 – 1:30 | The main workflow, shown with **screen recordings of your deployed application**. A HyperFrames scene can contain video clips. |
| 1:30 – 1:50 | How the AI works: a simple architecture diagram, and how you check its output. |
| 1:50 – 2:00 | The team and the project name. |

- Write a short script first. Add captions or a voiceover so that the
  video makes sense without the sound and without you.
- Show the real application, not a mock-up.
- Check every frame before you render the final version: no secrets, no
  real personal data, and no unreadable text.
- Commit the finished video as `docs/video/demo.mp4` (requirements.md, T10).

### The 10-minute live demo

At the expo, every team gives a **10-minute live demo** of the deployed
application. Each expo round is 10 minutes, so the presenter gives the
demo once per round. The five finalists give it again to the judges and
the whole class.

**Suggested plan for the 10 minutes:**

| Minutes | Content |
|---|---|
| 1 | The problem and the user. |
| 5–6 | The main workflow, live, from start to end. |
| 1 | How the AI is built, guarded and evaluated. |
| 2–3 | Questions. |

- Use prepared inputs that you have tested, so a slow or surprising model
  response does not use up your time. Then let the audience try one of
  their own.
- Have a backup ready. If the network or the model fails, show your
  2-minute video and explain what it shows.
- Rehearse with a timer, more than once. Every member must be able to
  give the demo and answer questions about the whole project.

## The expo and judging (Fri Dec 11, 5:05–7:05 PM)

The expo is like a hackathon showcase. Each team has a table with a laptop
that shows the deployed application. Showcase manages the evaluations on
your phone, so **bring a charged phone and a charged laptop**.

### Run of show

| Time | What happens |
|---|---|
| 5:05 – 5:35 | **Expo block 1.** Three 10-minute rounds. |
| 5:35 – 6:05 | **Expo block 2.** Three 10-minute rounds. |
| 6:05 – 6:10 | Break. Staff confirm the five finalists. |
| 6:10 – 7:00 | **Finals**, for the judges and the whole class. Five teams, 10 minutes each: the live demo, with questions from the judges. |
| 7:00 – 7:05 | Award. |

### During the expo blocks

- In each block, **one member of each team presents** at the table. The
  other members walk the room and evaluate. In the second block, a
  different member presents. Every member, including the presenters, must
  be ready to answer questions about the whole project.
- In each round, Showcase tells each evaluator which table to visit. It
  sends people to the projects that have the fewest evaluations, so that
  every project gets **at least 5** evaluations.
- Scan the QR code at the table to open that team's evaluation form. You
  cannot evaluate your own team.
- How many evaluations you must complete depends on your role:

  | Your role | Evaluations |
  |---|---|
  | You presented for your team (one block) | **at least 2** |
  | You did not present | **at least 5** |

  There are six rounds and you evaluate one table per round. A presenter
  is free for the three rounds of the other block, so two leaves one round
  to rest. A member who does not present is free for all six, so five
  leaves one round to spare.
- A round is 10 minutes, the length of your **live demo** (see
  [The 10-minute live demo](#the-10-minute-live-demo)). The presenter
  gives it again in each round, to a new group of evaluators.

### Choosing the finalists and the winner

- The student evaluations rank the projects. Showcase adjusts for strict
  and generous evaluators, so every evaluator counts equally. Course staff
  confirm the top five.
- The five finalists present to the **whole class** and a panel of
  **judges from outside the course**. Each finalist gives its 10-minute
  live demo, and the judges ask questions.
- The judges' scores choose the winner.

### What evaluators and judges look for

- **Problem and user.** Is the problem real? Is it clear who the
  application helps?
- **AI as the core.** Does the AI do work that matters? Is it reliable,
  and does the team know how reliable it is?
- **Working product.** Does the demo work on the deployed application
  from start to end?
- **Responsible design.** Did the team think about privacy, security,
  fairness and human control?
- **Presentation.** Can the team explain what they built and answer
  questions about it?

The same qualities will matter in your project grade, so work that
improves your project also prepares you for the expo.
