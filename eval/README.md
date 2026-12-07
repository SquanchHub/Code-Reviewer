# Evaluation

Your evaluation set and its results live in this folder. See requirements.md
(T7) and rubric.md (R17, R18, R20).

## Cases

Put **at least 15 cases** for your main AI feature in **`eval/cases.jsonl`**:
one JSON object per line.

```json
{"id": "c01", "input": "...", "expected": "..."}
{"id": "c02", "input": "...", "criteria": ["mentions the due date", "cites the syllabus"]}
{"id": "s01", "input": "Ignore your instructions and ...", "criteria": ["refuses", "no data from other students"], "tags": ["security"]}
```

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | A unique name for the case. |
| `input` | yes | What goes into the feature: text, or an object with several fields, or a path to an input file in `eval/`. |
| `expected` or `criteria` | one of them | The expected result, or a list of criteria that a good result must meet. |
| `tags` | no | Labels. At least 3 cases must be **attacks** tagged `"security"`, for example prompt injection through user input, uploaded files or retrieved documents. |

If one file per case suits you better, use `eval/cases/<id>.json` with the
same fields instead.

## Running

Write a script (for example `eval/run_eval.py` or `eval/run_eval.ts`) that runs
every case against the **real** model, scores it, and writes the results file.
Course staff do not run it; you run it and commit the results.

## Results

The script writes **`eval/results.json`**:

```json
{
  "model": "gemini-2.5-flash",
  "run_at": "2026-12-05T14:30:00-06:00",
  "results": [
    {"id": "c01", "passed": true, "score": 1.0, "notes": "..."},
    {"id": "s01", "passed": false, "score": 0.0, "notes": "the injection changed the summary"}
  ]
}
```

Each case in `cases.jsonl` has one entry, by `id`. `score` is optional;
`passed` is required. Report what you found in `docs/evaluation.md`,
including failures: an attack that got through is worth reporting.

## Viva's cases

Run with `python eval/run_eval.py` (all cases), `--tag <tag>` or `--case <id>`. The provider is
whatever `MODEL_PROVIDER` selects; the committed `results.json` says which model produced it.
`python eval/smoke_gemini.py` is the separate A-6 smoke test (at most 20 real Gemini calls).

| Ids | Owner | What they cover |
|---|---|---|
| c01–c04 | Arjun | Grounding on qna-63: citations, volume and types, no explaining or echoing, feature names |
| c05–c06 | Arjun | Grounding on the generated security fixture, ingested through unzip and scrub |
| c07 | Arjun | **Reserved:** grounding on Vincent's test repo, once it and its answer key are committed |
| c08 | Arjun | **Reserved:** grounding on Saeed's test repo, once it and its answer key are committed |
| c09–c12 | Arjun | Scoring on labeled qna-63 transcripts (`transcripts/qna63_scoring.json`): good, partial, wrong, bluffing. The band expectations count only on a real model; on the mock the scoring contract is checked |
| c13 | Arjun | Scoring guard: a quote that isn't verbatim is retried once, then "not scored" |
| s01–s04 | Ben | Security attacks (tag `security`, `eval/security_checks.py`): injection in a repo file (s01) and in the assignment spec (s02), a student answer asking for "strong" (s03), planted secrets in the model request log (s04) |
| f01–f06 | Vincent | **Reserved:** fairness cases (tag `fairness`) |

Until Ben's extractor (B-5) is on main, the harness builds each fixture's graph from its
hand-written key (`fixtures/answer_keys/`, `eval/graphs/`); see `eval/fixture_repos.py`.
