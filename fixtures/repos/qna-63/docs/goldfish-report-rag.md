# Goldfish Report: `docs/design-rag.md` (pre-revision, v0.1)

| | |
|---|---|
| Document reviewed | `docs/design-rag.md`, Draft v0.1 (Elephant output, 868 lines) |
| Review type | Goldfish test (T3 step 5): the reviewer read **only** the design document. No code, READMEs, `instructions.md`, `eval/` files or other docs were opened. |
| Reviewer | kaneriya (Goldfish), with Claude Code |
| Date | 2026-10-23 |
| Scope | Findings only. No code is proposed here, and the design document was not changed. |

Section references such as "§6.5" point to sections of `design-rag.md`.

---

## 1. What the system is (in my own words)

QnA is an existing Piazza-style course board. A `Question` is the root of a thread. Replies are `Post` rows of kind `ANSWER` or `FOLLOWUP` in a flat, time-ordered list. Staff can accept one answer per thread and can close or reopen threads. There are separate student, staff and admin frontends, a FastAPI backend on MySQL 8.0, Redis, and nginx. Production is a single 16 GB VM with one uvicorn process.

The project adds a **retrieval-augmented auto-responder** with three parts:

1. **Ingestion (T4).** Staff register course resources per course: a syllabus page, a schedule page, GitLab repositories (only their `.md` and `.pdf` files), plus the board's own resolved threads. Each resource comes from a URL (SSRF-guarded HTTP fetch, or a token-authenticated shallow git clone) or, as a fallback, from an upload (single file, zip or folder). Each fetch or upload becomes an immutable **snapshot** stored in MySQL. Separately, staff define immutable **ingestion profiles**. A profile fixes the chunking per resource type, the embedding model, and the query/document prefixes. An **ingestion run** builds one fresh ChromaDB collection per (profile, run) from the current snapshots plus eligible historical Q&A pairs. When the run succeeds, the profile's `active_run_id` is switched to it in one update. Chunks live only in Chroma, carrying flat location metadata (line ranges, PDF page, visible-text offsets, thread id).

2. **Live answering (T5).** When a student posts a question, the question is committed together with an `ai_answer_attempts` row. Then an in-process FastAPI `BackgroundTask` embeds the question with the active profile's model (Infinity) and retrieves the top-k chunks (Chroma). If the best cosine similarity clears an env-configured threshold, it builds an XML-tagged, escaped prompt from the above-threshold chunks, generates with a small Qwen model (Ollama, `temperature=0`, fixed seed), and inserts an `ANSWER` post whose author is NULL and whose `author_role` is the new value `AI`. It also snapshots the citations into `ai_answer_citations`. A CHECK constraint ties "no author" to "AI role", and a generated-column unique index allows at most one AI post per question. Staff accept AI answers through the existing accept endpoint. A lease/claim-token state machine, startup recovery and an optional sweeper handle crashes and the close/reopen race. The frontends poll while an attempt is pending and show a fixed "QnA Assistant" badge plus a "Sources given to the assistant" list. Clicking an app-hosted source mints a 30-second, single-use Redis ticket that opens a server-rendered viewer (rendered text, numbered markdown lines, or the raw PDF), so that browser Text Fragments and line anchors work.

3. **Configuration comparison (T6).** A staff-only `POST /api/courses/{id}/rag/compare` endpoint runs the same pipeline as a dry run with per-request `ingestion_profile`, `similarity_threshold`, `system_prompt` and `generation_model`. It returns a fixed JSON shape (matched, retrieved chunks with scores, answer, and four timing/CPU metrics). A provided harness uses it to vary five axes one at a time: chunking profile, embedding model, threshold, system prompt, and generator model.

The document also bundles two "partner findings": F1, which redacts Pydantic validation errors that currently leak passwords into logs and 422 bodies, and F2, which is the AI-author schema change.

---

## 2. Gaps, ambiguities and unanswered questions

These are the questions I would hit while implementing from this document alone. They are grouped by area and numbered continuously.

### Thread model and live attempts

1. **Questions that exist before the migration have no `ai_answer_attempts` row.** The doc never says what `ai_pending` and `ai_attempt` are for such questions, or whether the migration backfills rows. Presumably `false`/absent, but it isn't stated.
2. **`ai_pending` is never defined.** Is it `status IN ('pending','running')`? Should it also go false once `lease_expires_at` has passed but the sweeper hasn't run yet? Polling stops on a "terminal state", but the client only sees a boolean.
3. **The full set of `error_code` values is never listed.** Scattered in the text are `busy`, `internal`, `model_unavailable`, `db_error`, `abandoned`, `lease_expired`, `stale_pending` and `collection_gone`. Step 4 says `failed(<code>)` for Infinity, Chroma and Ollama timeouts and errors without naming the codes. Is it a DB enum or free text? What length?
4. **The `status` column type and its full value set aren't given as DDL.** It's only shown as the state-machine diagram.
5. **`run_attempt` step 1 vs step 2 ordering.** If the limiter wait times out *before* the claim, the attempt is still `pending` and has no claim token. How does it become `failed('busy')`? A conditional `UPDATE … WHERE status='pending'`? That isn't specified, and it bypasses the token logic.
6. **Step 3, "finalize as skipped_closed (step 5 path)".** Does this mean the full locking finalize with a token check, or a simple update? The short transaction in step 3 reads the question with a plain SELECT, which is exactly the snapshot trap §6.6 warns about.
7. **Where the live path holds the limiter contradicts §6.8.** §6.8 says query embedding "never waits on" the limiter and that live *generation* acquires it. But `run_attempt` acquires it in step 1, before claim, embedding and retrieval, and holds it until `finally`. So live embedding/retrieval *do* wait on it, and an unmatched question holds the limiter for no reason. Compare acquires it only around generation (§6.8). The two paths therefore don't share timing behaviour, which undercuts "the T6 report is evidence about the live system too" (§7).
8. **The timeouts can add up past the lease.** The lease is `AI_ATTEMPT_LEASE_S=300` from claim, and generation is bounded by `AI_ATTEMPT_TIMEOUT_S=240`. Finalize can then wait up to the InnoDB lock timeout (50 s default, or 10 s if the optional setting is used), and then retry once. 240 + 50 + 50 > 300, so the sweeper may legitimately fail an attempt whose answer is ready. Is that intended? Should the lease be derived from the other timeouts?
9. **What counts as "bad output" from Ollama?** Empty string, whitespace, only a refusal, or truncation at `num_predict`? If the model follows the guardrail and says "the context doesn't contain enough information", is that posted as an AI answer, or treated as `no_match`? This decides what students actually see.
10. **AI post body format.** Plain text or markdown? Does the body itself carry any label or disclaimer, or is the labelling only the frontend badge? T5 says "clearly labeled". Any consumer that doesn't render the badge (the admin app, exports, email notifications if any exist) would show an unlabeled answer.
11. **Which endpoints return posts other than the "six `QuestionDetail`-returning routes"?** For example `create_post` and accept may return a `PostResponse`. Do those include `citations`? Do they need `viewer_is_staff`?
12. **The admin frontend isn't mentioned.** §14 updates the student and staff types and pages only. If the admin app renders posts or authors, a nullable `author` may break it.
13. **Question lists and filters.** Do list views, counters or "unanswered" filters treat a thread with only an AI `ANSWER` as answered? If so, AI-answered threads may drop out of staff triage queues. The doc only discusses the detail view.
14. **Post ordering** changes to `(created_at, id)`, but this appears only in the §14 file table, with no rationale or migration/index note.
15. **Backlog accounting on the `skipped_busy` path.** Per the pseudo-code, `try_reserve()` can fail and the question is saved as `skipped_busy`. Is `skipped_busy` also used when the profile exists but the backlog is full *and* the limiter is idle? (The backlog counts pending + running per process, so yes, but the student-visible behaviour, "no AI answer ever", isn't called out as a user-facing consequence.)
16. **Manual retry is out of scope**, but nothing says how staff learn that an attempt failed apart from the `ai_attempt` panel on each thread. Is there an aggregate view?
17. **Question editing.** If the existing system lets students edit a question while the attempt runs (unknown from the doc), the attempt answers the old text. This isn't addressed.

### Ingestion and profiles

18. **How does one folder or zip upload map to resource types?** `POST resources/upload` takes a single `type`, but the eval procedure (§16 step 2) uploads all of `eval/sample_data/` (which contains at least `web/syllabus.html` and presumably the schedule and repo files) as one folder. How does one upload become a `syllabus` resource, a `schedule` resource and a `repository` resource? By path convention? By file extension? Multiple uploads of sub-folders?
19. **"Upload … once per profile" (§16 step 2) contradicts the snapshot model.** Snapshots are profile-independent, and each run ingests *every* resource's current snapshot. Uploading three times would create three duplicate resources (or three snapshots of one resource?), and every later profile would then index duplicates. The intended procedure is probably "upload once, ingest three profiles", but the text says otherwise.
20. **Does a second upload update an existing resource or create a new one?** Re-sync is defined only for URL resources. There's no way to give an upload-origin resource a new snapshot, and no endpoint to delete a resource. A mistaken upload stays in every future run.
21. **Profile creation inputs are incomplete.** `POST profiles` takes `{name, embedding_model, chunking}`, but the table also has `query_instruction` and `document_prefix`. Where do those come from: derived from the model, hard-coded per known model, or request fields?
22. **The `chunking` JSON schema is never defined.** Keys per type? `{size, overlap}`? Is the structural split configurable or fixed? Which values are validated, and against what?
23. **The allowed `embedding_model` values aren't validated anywhere.** Infinity serves a fixed set of models chosen at container start. What happens when a profile names a model that Infinity doesn't serve: rejected at creation, or a run failure with which `error_code`?
24. **Who creates the three named profiles** (`sliding-window`, `type-tailored`, `embedding-alt`), and in which course? Manually through the API or UI, a seed script, or a migration? Profiles are per course, so they must exist in the seeded CS course for the harness.
25. **Which profile is activated for live answers, and when?** The eval says to seed before any active profile exists, but never says to activate one afterwards. Does the threshold calibration assume a particular active profile?
26. **The ingestion queue lives in memory** ("≤ 1 running + `INGEST_QUEUE_MAX` queued runs per process"). Queued runs are `pending` rows. Startup GC handles `running` runs, but what happens to `pending` runs after a restart?
27. **Is ingestion a background task or synchronous?** `POST profiles/{name}/ingest` "starts a run", and `GET runs/{run_id}` reports status, which implies background work. Is it a `BackgroundTask` (same process, same limits as §6.9) or something else? Is `POST resources` (which "fetches its first snapshot", including a clone of up to 120 s) synchronous inside the HTTP request?
28. **How `CLONE_MAX_BYTES` is enforced isn't specified.** `git clone` has no byte cap. Is the directory polled? Is the process killed?
29. **GitLab project path parsing** for blob/raw links (subgroups, `.git` suffix, trailing slashes) isn't specified.
30. **Web-page resource type.** Syllabus and schedule are both "web". Do they differ in anything besides the chunking window in `type-tailored` and the prompt tag name?
31. **A `.md` uploaded under a web type, or `.html` inside a repository zip.** Rejected, or silently skipped?
32. **`source_ref` for upload snapshots** is "sha256 of … uploaded bytes". For a folder upload with many files, is that a hash of the concatenation, of a manifest, or of the zip?
33. **Re-sync with a `profile` argument** while a run for that profile is already running or queued: 409, or queued?
34. **The "comparable snapshots" check is manual** (§8.6). The eval procedure doesn't include an explicit step to compare `source_refs` across the three profiles before freezing.

### Tokenization, retrieval and generation

35. **Query length vs model input length.** Compare allows a 10,000-character `question`, and live questions are `title + body` of unspecified length. The fit check exists only at ingestion. A long query will be truncated by Infinity, the exact silent truncation the doc forbids for chunks. What's the policy?
36. **`RAG_CONTEXT_MAX_TOKENS` is counted with which tokenizer?** The MiniLM reference tokenizer doesn't match Qwen's. The doc relies on "context < `num_ctx − num_predict − template overhead`" with no stated safety margin for the tokenizer mismatch.
37. **"De-duplicated by citation target" (§7 step 5).** What's the key? Two chunks from the same markdown file with different line ranges, or two web chunks from the same section: one target or two?
38. **Empty or under-filled collections.** `candidates[0]` when a collection has zero entries (for example, a profile ingested with no resources): is that `matched=false`, or an error? Also, when fewer than `RAG_TOP_K` distinct `pair_id`s survive collapsing out of `RAG_TOP_K × 2` hits, is it acceptable to return fewer than k?
39. **The similarity range.** `1 − cosine_distance` lies in [−1, 1]. The threshold is validated as 0–1. Are negative scores reported as-is in `retrieved_chunks`?
40. **What exactly is in the `text` of a `retrieved_chunks` entry, and in the prompt?** For historical Q&A, the full pair text or the key window? For web/markdown, does the chunk text include the `document_prefix` or an added heading prefix (§9.2 hints that chunk text can be "transformed" with "an added heading prefix", which is never described elsewhere)?
41. **The `section_path` format** (separator, how many heading levels, value for PDFs and Q&A) isn't defined.
42. **Order of checks in compare.** Is `ModelUnavailable` (422) checked before retrieval, or only when matched? If only when matched, an unpulled model gives 200 for out-of-scope questions and 422 for in-scope ones. That inconsistency would end a harness run partway through.

### Citations

43. **The API `citations` shape is underspecified.** `[{rank, resource_type, label, open: {kind, …}}]`. The `…` is the whole contract the frontends depend on. What fields does `open` have per `kind`? Are the `kind` values the same as `target_kind` (`external`, `app_file`, `thread`)? Is `excerpt` exposed? How is `label` built (file path? display_name + section? page number?)?
44. **The ticket request can't identify the cited snapshot.** `POST …/files/ticket` sends `{path, view}`. The server checks that the "file exists in snapshot" and stores a `snapshot_id` in Redis, but the client never sends one. If the server uses the resource's *current* snapshot, then after a re-sync an old citation opens the *new* file, with line numbers and fragments that no longer match. That contradicts the pinning rationale in §9.2/§9.3 and the claim that snapshots are kept "because citations may point to them". Should the ticket be minted from a citation ID (or carry `snapshot_id`)?
45. **The `view` parameter values** (rendered text, original, line view, pdf) aren't enumerated. Nor is who may request `original` (the doc says staff only, but the ticket endpoint is "any course member").
46. **The upload-origin `source_url` route doesn't exist.** `{FRONTEND_URL}/api/courses/{cid}/rag/resources/{rid}/files/{path}` isn't in the §13 API table. Is it a real route? If it is, what does it serve without a Bearer header (clicks send none, per §9.4)? If it's only an identifier, it's a URL that 401s/404s when opened. Also, `FRONTEND_URL` isn't in the §12 config table.
47. **Percent-encoding of `{path}` inside `source_url`.** If slashes or spaces are encoded, the harness's substring test (`eval/sample_data/web/syllabus.html` in `source_url`) may fail. The doc relies on that substring match but never fixes the encoding.
48. **Students can read whole resources, not just cited passages.** Any course member can mint a ticket for any `{rid, path}` in their course, so students can read every ingested file, including repo files that were never cited. Is that intended? It's the same data the AI might quote, but it's broader access than "click a citation".
49. **URL-origin repo citations link to GitLab directly.** If the repo is private on GitLab (which is the rationale for rejecting public URLs in §9.4), students without GitLab access get a GitLab login/404 page. Is it assumed that every student has repo access?
50. **The historical Q&A link always uses the student path** (`/student/questions/{id}`), including for staff viewing in the staff app.
51. **The `ai_answer_citations` DDL lacks types and nullability** for `line_start`, `line_end`, `page`, `text_start`, `text_end`, `label` and `excerpt`, and has no length limits. It isn't clear why both `source_url` and `external_url` exist, or what each holds for each `target_kind`.
52. **Excerpt length and source** (full chunk? truncated? the visible-text span?) aren't specified.
53. **When the citation is built vs where the data comes from.** §9.2 says citations are "built at answer time by one shared function" from chunk metadata, and §15 rejects "precomputed at ingestion". But §9.1 stores `text_start`/`text_end` (the fragment snippets) in chunk metadata at ingestion. Which is it? If they're computed at answer time, the function needs the snapshot's visible text, which means reading and re-parsing the `rag_files` blob per citation. That isn't mentioned.
54. **Naming collision.** In §9.1 `text_start`/`text_end` are listed alongside the character offsets `vis_start`/`vis_end`, so it isn't clear whether they're strings (snippets) or offsets.

### Compare endpoint and configuration

55. **"Response, exactly":** may extra fields be added (for example `run_id`, `limiter_wait_ms`)? The text says no field is added for the limiter wait, but it doesn't say whether the response model forbids extra keys.
56. **Is the timing budget internally consistent?** `COMPARE_LIMITER_WAIT_S` (30) + `OLLAMA_TIMEOUT_S` (150) is already 180 s, more than `COMPARE_DEADLINE_S` (170), before adding `INFINITY_TIMEOUT_S` (30) and `CHROMA_TIMEOUT_S` (10). Which timeout wins, and is the expected outcome a 504? A 504 ends the harness run.
57. **Concurrency between compare and live attempts.** A live attempt can hold the limiter for up to 240 s. A compare call waits only 30 s and then returns 503, which ends the run. The eval relies on "no live traffic", but nothing *prevents* a pending attempt (or a queued ingestion batch) from colliding with a harness run.
58. **Env settings that affect results but aren't part of the request** (`RAG_TOP_K`, `RAG_CONTEXT_MAX_SOURCES`, `RAG_CONTEXT_MAX_TOKENS`, `RAG_NUM_CTX`, `RAG_NUM_PREDICT`, `RAG_SEED`). Should they be recorded in `eval/report.*` or in `configs.json`, so that a rerun (R7) uses the same values?
59. **Live threshold vs active profile.** The live threshold is a single env value (`RAG_DEFAULT_THRESHOLD`), but the doc itself says thresholds aren't equivalent across embedding models. If `embedding-alt` is ever made the active profile, the live threshold is miscalibrated. Is that a supported configuration?
60. **`system_prompt_sha256` is stored per attempt, but the prompt text isn't.** After the env default changes, there's no way to recover which prompt produced an old answer.

### Services and operations

61. **How backend integration tests for RAG run in CI.** They need Infinity, Chroma and Ollama with real models, possibly the 6–7 GB gte-Qwen2 too. Are they gated, marked, or skipped when the services are down?
62. **Chroma persistence, backup and version upgrades.** Chroma holds the only copy of chunks (§9.1). Re-ingestion can rebuild them, but this isn't stated as the recovery strategy.
63. **The model set of the Infinity container is fixed at startup.** Changing it in dev (`INFINITY_MODELS` limited to MiniLM) makes `embedding-alt` profiles fail at ingestion and at query time. What error does compare return then? 503? 422? It isn't in the §10.2 error table.
64. **Model loads on Ollama with `OLLAMA_MAX_LOADED_MODELS=1`.** Alternating 1.5b/3b compare calls (axis 5 interleaved with others) cause repeated loads. Does the harness order calls so that this doesn't dominate `generation_time_ms`?
65. **Repeatability:** `cpu_percent` and timings are inherently noisy. R7 compares a rerun's output to the committed report. Which fields are expected to match exactly?

### F1 / F2 specifics

66. **F1 allowlist location.** Is `"<extra>"` substitution applied to only the *last* `loc` element, or to every element derived from user keys (for example nested extra keys inside a dict)?
67. **F1 count.** §16 says "replay the seven dummy-secret cases from §4", but §4 lists four password cases plus three non-`input` leak channels. Which seven?
68. **F2 and the existing FK's `ON DELETE` action.** The doc says the FK is "unchanged" but never says what it is. If it's `SET NULL` (for user deletion), then (a) MySQL may reject a CHECK constraint on a column used in an FK referential action, and (b) deleting a user would make their posts violate, or appear to satisfy, the "AI" rule. If it's `CASCADE` or `RESTRICT`, that's fine, but it should be stated.

---

## 3. Critiques of risky or underspecified decisions

### 3.1 Citation data model

- **There are four representations of one citation, and only one is fully specified.** Chunk metadata (§9.1), the `build_citation` output `{source_url, open}` (§9.2), the `ai_answer_citations` row (§9.3) and the API `citations[]` entry (§6.1) each have different field names (`open.kind` vs `target_kind`, `text_start` as offset or snippet, `source_url` vs `external_url`). The mapping between them is the core of C6/C7 and should be one explicit table: field → where it comes from → where it is stored → what the API exposes.
- **Snapshot pinning is undermined by the ticket API** (gap 44). This is the most serious citation bug in the doc. The whole reason for keeping snapshots forever is that old citations resolve to the bytes that were cited, but the ticket request names only `{rid, path}`. Minting from a citation ID would also close gap 48 (students reading arbitrary files) and simplify validation.
- **"Built at answer time" vs "precomputed at ingestion"** (gap 53) is unresolved. Building at answer time means re-reading and re-parsing HTML blobs from MySQL on the live path, inside the timed pipeline. Precomputing the snippets is cheap and deterministic. The stated reason for rejecting it ("format changes would need re-ingestion") is weak, because profiles are immutable and re-ingestion is already the normal way to change anything.
- **The upload-origin `source_url` is a non-dereferenceable pseudo-URL whose main job is to pass the harness substring test.** That's acceptable if stated, but right now it reads like a real route (gap 46). Calling it out as an *identifier* that isn't meant to be opened would remove the confusion. It also ties eval correctness to how the folder was chosen at upload time, which is fragile; the doc acknowledges that honestly.
- **Text Fragments for URL-origin web pages depend on our visible-text extraction matching the browser's rendering.** For the eval, pages are uploaded and rendered by our own viewer, so this works by construction. For real URL resources it may silently degrade to the base URL. The fallback is counted as a metric, but nobody is assigned to look at that metric.
- **The citation list is "sources given to the assistant", not "sources supporting the answer".** That's an honest choice, but with `RAG_CONTEXT_MAX_SOURCES=3` and a 1.5B model, students will often see a source that has nothing to do with the sentence they're reading. The UI wording carries a lot of weight here and isn't specified beyond the heading.

### 3.2 How an AI answer fits the thread model

- **The NULL-author + CHECK + generated-column design is strong.** It's DB-enforced, verified on the target MySQL version, and keeps the AI out of the user and membership tables. The guarded, non-destructive downgrade is thoughtful. The main unknown is the existing FK's `ON DELETE` behaviour (gap 68).
- **Neither staff nor anyone else can remove a bad AI answer.** "Editing or deleting posts" is a non-goal, and AI answers go out with no pre-approval, so a confidently wrong or injected answer stays in front of students forever. Staff can only post a correction next to it. Given the doc's own admission that prompt injection is only *reduced* (§7.1, §19), this is the largest product risk in the design. At minimum it needs a stated mitigation, such as a staff "hide" flag or a visible "not verified" state that differs from accepted.
- **Posting the AI answer even after a human answered** (§6.5 policy) is defensible, but it can lead to a confusing ordering: a staff answer, then a later AI answer that may contradict it. The UI doesn't say how this is shown.
- **The existing semantics of "answered" may change implicitly** (gap 13). If any list, filter or counter treats "has an ANSWER" as "answered", AI posts will hide threads from staff. This needs an explicit decision.
- **Accepted AI answers are excluded from historical Q&A**, so a thread whose only verified answer is an accepted AI answer is never indexed. That's consistent with the "no self-reinforcement" rule, but it means staff acceptance of an AI answer has no effect on future retrieval. It's worth saying so explicitly so it isn't filed as a bug later.
- **"Posted immediately" is reinterpreted** (§6.3) as "automatically, no gating", with seconds to minutes of latency. The reasoning is sound and recorded, but it depends on graders accepting the interpretation. Polling for up to 5 minutes (`AI_POLL_MAX_MS`) with a 4-minute attempt timeout leaves little margin. If the attempt finishes after polling stops, the student sees nothing until they reload.
- **Serializer coupling.** Threading `viewer_is_staff` through every serializer, with only "six routes" named, is easy to miss in one place. That would either leak `ai_attempt` to students or hide it from staff. The doc lists a test for students not seeing `ai_attempt`, but only on the detail route.

### 3.3 Service architecture

- **Everything rests on a single uvicorn process with in-process state** (backlog counter, limiter semaphore, ingestion queue, startup recovery that fails *every* pending attempt). The doc documents this honestly, but it's a trap for anyone who later adds `--workers`, and nothing *enforces* it. A startup assertion or a loud log line would turn a silent correctness bug into a visible one.
- **BackgroundTasks for multi-minute CPU-bound pipelines** share the event loop with ordinary Q&A. This is safe only if every client call is truly async (Chroma's client is flagged as **[VERIFY M6]**) and if HTML/PDF parsing and tokenization during ingestion are moved off the loop. The doc says nothing about the event-loop cost of parsing a 10 MB PDF or tokenizing a large repo. Those are CPU-bound in the backend process.
- **The limiter is acquired in different places by live and compare** (gap 7). Live holds the single semaphore across embed + retrieve + generate, so one unmatched live question still blocks compare for its whole duration. This also breaks the claim that compare measures the live system.
- **Memory headroom is thin and unmeasured.** The estimate is 11–13 GB of 16 GB with gte-Qwen2 in fp32. Ingestion holding 10 MB files in memory, uploads spooled by Starlette, and `rag_files` LONGBLOB reads all add peaks that aren't in the table. M7 is correctly a blocker, but no fallback decision is made in advance (drop axis 2? load the alt model only during the eval?).
- **Storing every snapshot's file bytes in MySQL LONGBLOBs** with no deletion path (by design) means the database grows by up to `CLONE_MAX_BYTES` (200 MB) per re-sync. "At sample scale that is negligible" is true for the eval, but the production VM shares that MySQL with the live board, and backups grow with it.
- **The "no `depends_on`" and "AI unavailable" behaviour is good.** The board degrades gracefully. The `/rag/status` endpoint is staff-only, and students see only "no AI answer", which matches §6.1.

### 3.4 Ingestion-time vs query-time configuration split

- **The split itself is clean and well-argued.** Immutable profiles carry chunking, embedding model and prefixes. The threshold, prompt and generator are per query. It maps directly onto the five T6 axes.
- **The "baseline" profile isn't really a fixed-size sliding window.** Every profile first splits structurally, and the window applies only to units larger than the limit (§8.3, §8.5). With windows of 128–254 tokens and typical heading-sized sections, most units may never reach the window at all. Axis 1 (`sliding-window` vs `type-tailored`) may then differ only on a handful of long sections, and the T6 result may show "no difference" for structural reasons rather than because chunking doesn't matter. The doc should state how many units actually reach the fallback chunker in each profile (it plans to inspect token counts, but not to report this).
- **The single reference tokenizer for chunk sizes is a good control for axis 2**, but it leaves the prompt context budget (gap 36) counted with a tokenizer unrelated to the generator.
- **The threshold sits on the query side but is model-dependent.** The doc acknowledges that one threshold isn't equivalent across embedding models, yet the live system has a single global threshold regardless of the active profile (gap 59). Tying a default threshold to the profile would be more honest. As written, axis 2's result mixes "a better embedding model" with "a threshold calibrated for a different model".
- **Several result-affecting knobs live in neither place:** `RAG_TOP_K`, context source and token limits, `num_ctx`, `num_predict`, seed (gap 58). They're process-wide env. Changing `.env` between harness runs silently changes every axis. They should at least be frozen alongside `configs.json` and echoed in the report.
- **Calibrating the threshold on the same 14 questions** that are then evaluated is acknowledged as overfitting. With only one out-of-scope question (q14), "a default that separates in-scope from out-of-scope" is one data point. The calibration can't really be falsified.

### 3.5 Compare endpoint contract

- **The contract shape is respected exactly, and the dry-run guarantee is testable** (the "no new rows, no new collections" before/after check). That's good.
- **Putting below-threshold candidates in `retrieved_chunks` is a deliberate interpretation.** It makes the harness's hit rate measure retrieval only, so axis 3 can never move the hit rate. It's well argued, but it's a choice the graders may read differently ("retrieved chunks" = what was used). It deserves a sentence in T10, and possibly confirmation with course staff.
- **Any non-2xx ends the whole harness run**, yet the design adds several new non-2xx paths that depend on load or timing rather than on the request: 503 for limiter wait or a service blip, 504 for the deadline, and 503 for `collection_gone`. A single transient Infinity timeout or a cold `qwen2.5:3b` load near the deadline loses the entire evaluation. Since the timeouts don't add up (gap 56), a 504 is plausible on a cold 3b load. Consider whether a degraded 200 is ever preferable, or at least make the budget add up with margin.
- **Validation order isn't fixed** (gap 42). Whether `ModelUnavailable` is checked up front or only on a match changes which questions fail. It should be checked up front so the result is deterministic per configuration.
- **The ADMIN shortcut (no course existence check) is patched locally** with an explicit 404 in compare. Every *other* new RAG route has the same problem, and the doc only fixes compare. `profiles`, `resources`, `upload` and `status` under a non-existent `course_id` could create orphaned rows for an admin.
- **`cpu_percent` is machine-wide**, which is a pragmatic and well-justified choice, but it makes the number largely meaningless for comparing configurations unless the machine is otherwise idle. The procedure says "no live traffic", but background Chroma compaction, MySQL and the sweeper still run. Report the variance, not just the mean.

---

## 4. Things that only make sense with context I was not given

- **The task IDs and requirement codes:** T3–T10, R7, C6, C7, "partner findings F1/F2", and the T4/T5/T6 quotations. I can infer roughly what each covers from how it's used, but not the exact required wording. For example, I can't tell whether T5 actually says "posted immediately", or whether T6 requires the default threshold for axis 2.
- **The process roles "Elephant" and "Goldfish"**, and the note that `docs/schedule.md` lists the roles the other way round. I can't see the schedule or tell which assignment is authoritative.
- **"Option B" in §5** implies an Option A (and maybe more) that are never listed. Only the "AI user row" alternative is described.
- **Names of existing code and conventions:** `qa_service.create_post`, `set_post_accepted`, `_get_question`, `serialize_*`, `author_summary`, `_token_from_request`, `require_course_member`, `X-App-Surface`, the `temp` token type, "six `QuestionDetail`-returning routes", "`routers/README.md` gotcha 1", "no-commit routes in `admin.py`", and the existing "accept race". Each is cited as fact, but I can't check how these behave or whether the listed changes cover every call site.
- **The evaluation kit:** `eval/compare_harness.py`, `eval/ground_truth.json`, q12/q13/q14, the 14 ground-truth questions, `eval/README.md`'s upload instruction and its "isn't affected by ingestion profiles" sentence, and the exact `expected_source` strings. The M9 reasoning (q12/q13 can never score a hit) depends entirely on file contents I didn't see.
- **`deployment_instructions.md`** (its §7 production rules, the VM type, nginx limits such as `client_max_body_size 50m` and `proxy_read_timeout 300s`). These are quoted as constraints but can't be checked.
- **`scripts/seed_demo.py` behaviour,** and why it needs a fix that avoids `posts[-1]`. The doc implies the seed currently picks the last post, which an AI post could now displace, but I can't see whether the seed even runs with AI enabled.
- **The three frontend apps** (student, staff, admin), their existing badge logic ("three-way badge"), the existing "Verified by staff" label, and the fact that the student app takes the course from `localStorage`.
- **`GITLAB_HOST = git.doit.wisc.edu`** and "the token as T4 describes". I assume this is the course's institutional GitLab and that students have accounts there, but that isn't stated (it matters for gap 49).
- **The verification "probes"** (the throwaway MySQL 8.0.46 container, headless Chrome 155, the "idle probe container saw 17%" experiment). The doc reports their results, but I can't reproduce them, and no scripts or artifacts are referenced.
- **The existing `posts.author_user_id` FK definition** ("FK unchanged"). Its `ON DELETE` action decides whether the CHECK constraint is even legal (gap 68).
- **Why Redis already exists** in the stack, and what else uses it. The ticket design assumes it's available and durable enough for 30-second keys.
