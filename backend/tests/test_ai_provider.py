"""Provider selection and the JSONL model request log."""

import json

import pytest

from app.ai.mock import MockProvider
from app.ai.provider import (
    LoggingProvider,
    Message,
    ModelProvider,
    ModelUnavailable,
    get_provider,
    log_request,
)
from app.ai.schemas import TOOL_ARGS, QuestionBatch, ScoreRecord


@pytest.fixture
def log_path(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "model_requests.jsonl"
    monkeypatch.setenv("MODEL_LOG_PATH", str(path))
    return path


def read_log(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_get_provider_defaults_to_logged_mock(monkeypatch):
    monkeypatch.delenv("MODEL_PROVIDER", raising=False)
    provider = get_provider()
    assert isinstance(provider, LoggingProvider)
    assert isinstance(provider.inner, MockProvider)
    assert isinstance(provider, ModelProvider)


def test_get_provider_rejects_unknown(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "gpt")
    with pytest.raises(ValueError):
        get_provider()


def test_get_provider_gemini_not_built_yet(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "gemini")
    with pytest.raises(NotImplementedError):
        get_provider()


def test_log_request_appends_one_json_line_each(log_path):
    msgs = [Message(role="user", content="<repo_data>{}</repo_data>")]
    log_request("mock", "complete_json", msgs, schema=QuestionBatch)
    log_request("mock", "complete_json", msgs, schema=ScoreRecord)
    records = read_log(log_path)
    assert len(records) == 2
    assert records[0]["schema"] == "QuestionBatch"
    assert records[1]["schema"] == "ScoreRecord"
    assert records[0]["messages"][0]["content"] == "<repo_data>{}</repo_data>"
    assert {"ts", "provider", "method", "tools"} <= records[0].keys()


def test_every_provider_call_is_logged_including_failures(log_path, monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "mock")
    provider = get_provider()
    ok = [Message(role="user", content='<repo_data>{"symbols": []}</repo_data>')]
    provider.complete_json(ok, QuestionBatch)
    from app.ai.provider import ToolSpec

    tools = [ToolSpec(name=n, description=n, args_schema=s) for n, s in TOOL_ARGS.items()]
    provider.chat_with_tools(
        [Message(role="user", content='<repo_data>{"feature_id": 1}</repo_data>')], tools
    )
    down = [
        Message(
            role="user",
            content='<repo_data>{"cite": {"file": "a.py", "start": 1, '
            '"end": 1}}</repo_data><student_answer>[[mock-outage]]</student_answer>',
        )
    ]
    with pytest.raises(ModelUnavailable):
        provider.complete_json(down, ScoreRecord)
    records = read_log(log_path)
    assert [r["method"] for r in records] == ["complete_json", "chat_with_tools", "complete_json"]
    assert records[1]["tools"] == list(TOOL_ARGS)
    assert all(r["provider"] == "mock" for r in records)
