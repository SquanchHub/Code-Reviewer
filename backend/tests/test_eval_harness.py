"""A-7: the eval harness runs real cases on the mock and writes eval/results.json's shape."""

import importlib.util
import json
from pathlib import Path

import pytest

from app.ai import provider as provider_module
from app.ai.mock import MockProvider
from app.config import get_settings
from app.graph import citations

EVAL = Path(__file__).resolve().parents[2] / "eval"
RESERVED = {"c07", "c08"} | {f"s0{i}" for i in range(1, 5)} | {f"f0{i}" for i in range(1, 7)}


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"eval_{name}", EVAL / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def mock_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    monkeypatch.setenv("MODEL_LOG_PATH", str(tmp_path / "model-log.jsonl"))
    get_settings.cache_clear()
    citations.clear_cache()
    yield
    get_settings.cache_clear()
    citations.clear_cache()


@pytest.fixture(scope="module")
def run_eval():
    return load("run_eval")


def test_runs_a_case_on_the_mock_and_writes_results(run_eval, tmp_path):
    out = tmp_path / "results.json"
    assert run_eval.main(["--case", "c05", "--out", str(out)]) == 0
    report = json.loads(out.read_text())
    assert report["model"] == "mock" and report["provider"] == "mock"
    assert report["run_at"]
    [result] = report["results"]
    assert result["id"] == "c05" and result["passed"] is True
    assert result["score"] == 1.0 and "citations resolve" in result["notes"]
    assert (tmp_path / "model-log.jsonl").exists()  # every request was logged


def test_a_subset_run_merges_into_results_from_the_same_model(run_eval, tmp_path):
    out = tmp_path / "results.json"
    run_eval.main(["--case", "c05", "--out", str(out)])
    run_eval.main(["--case", "c13", "--out", str(out)])
    ids = [r["id"] for r in json.loads(out.read_text())["results"]]
    assert ids == ["c05", "c13"]


def test_scoring_case_checks_the_contract_and_the_not_scored_path(run_eval, tmp_path):
    out = tmp_path / "results.json"
    run_eval.main(["--case", "c13", "--out", str(out)])
    [result] = json.loads(out.read_text())["results"]
    assert result["passed"] and "2 record_score attempts" in result["notes"]


def test_cases_file(run_eval):
    cases = run_eval.load_cases()
    ids = {c["id"] for c in cases}
    assert not ids & RESERVED  # left free for Vincent's and Saeed's repos, Ben's s*, Vincent's f*
    for case in cases:
        assert case["input"]["check"] in run_eval.CHECKS, case["id"]
        assert case.get("criteria"), case["id"]
    transcripts = json.loads((EVAL / "transcripts" / "qna63_scoring.json").read_text())
    labels = {t["label"] for t in transcripts["transcripts"]}
    assert labels == {"good", "partial", "wrong", "bluffing"}


@pytest.mark.parametrize("text, flagged", [
    ("Why did you write `f` in a.py:1-7 the way you did?", False),
    ("`f` returns None twice. What trade-off does that make?", False),
    ("It reads in chunks. It works by counting bytes. Why?", True),
    ("Explain `f`.", True),
    ("What does this do?\n```python\nf()\n```", True),
    ("The reason is memory. Why chunks?", True),
])  # fmt: skip
def test_explains_code_heuristic(run_eval, text, flagged):
    assert (run_eval.explains_code(text) is not None) is flagged


def test_unknown_check_is_a_failed_case_not_a_crash(run_eval):
    result = run_eval.run_case(None, {"id": "s01", "input": {"check": "later"}})
    assert result["passed"] is False and "no runner" in result["notes"]


class _RealLike:
    """Stands in for a real model: the mock, under another name, with record_score's band
    forced to "partial" for the first `misses` answers it scores."""

    name = "real-like"

    def __init__(self, misses: int) -> None:
        self.inner, self.misses, self.seen = MockProvider(), misses, set()

    def complete_json(self, messages, schema):
        return self.inner.complete_json(messages, schema)

    def chat_with_tools(self, messages, tools):
        turn = self.inner.chat_with_tools(messages, tools)
        for call in turn.tool_calls:
            if call.name == "record_score":
                self.seen.add(call.arguments["answer_id"])
                if len(self.seen) <= self.misses:
                    call.arguments["band"] = "partial"
        return turn


@pytest.mark.parametrize("misses, passed", [(0, True), (1, True), (2, False)])
def test_band_accuracy_needs_three_of_four_on_a_real_model(run_eval, misses, passed):
    run = run_eval.Run(_RealLike(misses))
    case = next(c for c in run_eval.load_cases() if c["id"] == "c09")  # four "good" answers
    result = run_eval.run_case(run, case)
    assert result["passed"] is passed
    assert f"band accuracy {4 - misses}/4, 3 needed" in result["notes"]
    for tid in ("upload-good", "login-good", "authenticate-good", "token-good"):
        assert f"{tid}=" in result["notes"]  # every actual band is recorded


# --- smoke_gemini.py -------------------------------------------------------------------------


def test_smoke_refuses_unless_the_provider_is_gemini(capsys):
    smoke = load("smoke_gemini")
    assert smoke.main([]) == 2
    assert "refusing to run" in capsys.readouterr().err


def test_smoke_stays_within_twenty_calls(monkeypatch, capsys):
    smoke = load("smoke_gemini")
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    # No real calls in tests: stand the mock in for Gemini.
    monkeypatch.setattr(provider_module, "get_provider", MockProvider)
    assert smoke.main([]) == 0
    out = capsys.readouterr().out
    used = int(out.split("model calls used: ")[1].split("/")[0])
    assert 0 < used <= smoke.MAX_CALLS
    # naming on 2 features + questions on 2 features, then one scoring exchange
    assert "(naming + questions 4, scoring 2)" in out
    assert "scored:" in out


def test_smoke_budget_stops_the_run(monkeypatch, capsys):
    smoke = load("smoke_gemini")
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    monkeypatch.setattr(provider_module, "get_provider", MockProvider)
    assert smoke.main(["--max-calls", "3"]) == 0
    out = capsys.readouterr().out
    assert "model calls used: 3/3" in out
