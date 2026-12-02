"""Schema limits from docs/spec.md (AI pipeline: output schema and checks before acting)."""

import pytest
from pydantic import ValidationError

from app.ai.schemas import (
    TOOL_ARGS,
    Band,
    Cite,
    FeatureNaming,
    GeneratedQuestion,
    QuestionBatch,
    RecordScoreArgs,
    ScoreRecord,
    VerifyCitationArgs,
)

CITE = {"file": "api/routes.py", "start": 41, "end": 47}


def naming(**over):
    return {"name": "Meal planning", "summary": "Plans a week of meals", "cite": CITE, **over}


def question(**over):
    data = {
        "type": "why",
        "text": "Why do you validate the request twice?",
        "cite": CITE,
        "symbol": "api.routes.create_plan",
    }
    return {**data, **over}


# --- Cite ------------------------------------------------------------------------------------


def test_cite_accepts_relative_range():
    assert Cite.model_validate(CITE).end == 47


@pytest.mark.parametrize(
    "bad",
    [
        {"file": "/etc/passwd", "start": 1, "end": 1},
        {"file": "C:/x.py", "start": 1, "end": 1},
        {"file": "../secrets.py", "start": 1, "end": 1},
        {"file": "a/../../b.py", "start": 1, "end": 1},
        {"file": "", "start": 1, "end": 1},
        {"file": "a.py", "start": 0, "end": 1},
        {"file": "a.py", "start": 5, "end": 4},
        {"file": "a\nb.py", "start": 1, "end": 1},
    ],
)
def test_cite_rejects_bad_ranges_and_paths(bad):
    with pytest.raises(ValidationError):
        Cite.model_validate(bad)


# --- FeatureNaming ---------------------------------------------------------------------------


def test_feature_naming_valid_and_normalises_spaces():
    fn = FeatureNaming.model_validate(naming(name="  Meal   planning "))
    assert fn.name == "Meal planning"


@pytest.mark.parametrize(
    "name",
    [
        "Planning",  # 1 word
        "One two three four five six",  # 6 words
        "A" * 20 + " " + "B" * 20 + " C",  # > 40 chars
        "Meal <b>planning</b>",  # markup
        "Meal planning\nnow",  # newline
        "Meal planning; DROP TABLE",  # punctuation outside the allowed set
    ],
)
def test_feature_naming_rejects_bad_names(name):
    with pytest.raises(ValidationError):
        FeatureNaming.model_validate(naming(name=name))


@pytest.mark.parametrize(
    "summary",
    [
        "Short",  # < 10 chars
        "x" * 201,  # > 200 chars
        "Plans meals. Then it saves them.",  # two sentences
        "Plans meals\nand saves them",  # multi-line
        "Plans <script>meals</script>",  # markup
    ],
)
def test_feature_naming_rejects_bad_summaries(summary):
    with pytest.raises(ValidationError):
        FeatureNaming.model_validate(naming(summary=summary))


def test_feature_naming_cannot_carry_graph_membership():
    with pytest.raises(ValidationError):
        FeatureNaming.model_validate(naming(symbols=["api.routes.create_plan"]))


# --- GeneratedQuestion -----------------------------------------------------------------------


def test_question_valid():
    q = GeneratedQuestion.model_validate(question())
    assert q.type.value == "why"


@pytest.mark.parametrize(
    "over",
    [
        {"type": "trace"},  # tracer-only type, never model-generated
        {"type": "explain"},
        {"text": "Why?"},  # < 10 chars
        {"text": "x" * 401},
        {"symbol": "create plan"},
        {"symbol": "1abc"},
        {"symbol": "a..b"},
        {"cite": {"file": "x.py", "start": 3, "end": 2}},
        {"extra": "field"},
    ],
)
def test_question_rejects(over):
    with pytest.raises(ValidationError):
        GeneratedQuestion.model_validate(question(**over))


def test_question_accepts_main_block_symbol():
    assert GeneratedQuestion.model_validate(question(symbol="seed.__main__"))


def test_question_batch_caps_size():
    with pytest.raises(ValidationError):
        QuestionBatch.model_validate({"questions": [question()] * 51})


# --- ScoreRecord and Band --------------------------------------------------------------------


def test_band_enum_is_exactly_the_four_values():
    assert {b.value for b in Band} == {"strong", "partial", "weak", "not_yet"}


@pytest.mark.parametrize("band", ["strong", "partial", "weak", "not_yet"])
def test_score_accepts_each_band(band):
    rec = ScoreRecord.model_validate(
        {"band": band, "evidence_quote": "I checked servings", "evidence_cite": CITE}
    )
    assert rec.band == Band(band)


@pytest.mark.parametrize("band", ["excellent", "Strong", "", None, 3])
def test_score_rejects_unknown_band(band):
    with pytest.raises(ValidationError):
        ScoreRecord.model_validate({"band": band, "evidence_quote": "q", "evidence_cite": CITE})


@pytest.mark.parametrize("quote", ["", "   ", "x" * 501])
def test_score_rejects_bad_quote(quote):
    with pytest.raises(ValidationError):
        ScoreRecord.model_validate({"band": "weak", "evidence_quote": quote, "evidence_cite": CITE})


# --- tool arguments --------------------------------------------------------------------------


def test_tool_args_registry_names_the_four_tools():
    assert set(TOOL_ARGS) == {
        "get_lines",
        "get_feature_subgraph",
        "verify_citation",
        "record_score",
    }


def test_tool_args_validate_paths_and_symbols():
    with pytest.raises(ValidationError):
        TOOL_ARGS["get_lines"].model_validate({"file": "../x.py", "start": 1, "end": 2})
    with pytest.raises(ValidationError):
        VerifyCitationArgs.model_validate({**CITE, "symbol": "not a name"})
    with pytest.raises(ValidationError):
        TOOL_ARGS["get_feature_subgraph"].model_validate({"feature_id": 0})
    with pytest.raises(ValidationError):
        RecordScoreArgs.model_validate(
            {"answer_id": 1, "band": "excellent", "evidence_quote": "q", "evidence_cite": CITE}
        )
