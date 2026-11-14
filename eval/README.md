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
