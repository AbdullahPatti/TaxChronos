import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parent.parent))

import groq
import httpx
from google.genai import errors
from pydantic import BaseModel

from pipeline import llm

os.environ["GROQ_API_KEY"] = ""  # no test may reach the real Groq API; the ones that need it pass a fake


def error(kind, code):
    return kind(code, {"error": {"code": code, "message": "x", "status": "x"}}, None)


def run_with(outcomes, model="primary"):
    calls = []

    def generate_content(model, contents, config):
        calls.append(model)
        outcome = outcomes[model]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    real_client, real_fallbacks = llm.client, llm.FALLBACKS
    llm.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    llm.FALLBACKS = ["second", "third"]
    try:
        return llm.generate(model, "prompt", None), calls
    except errors.APIError as raised:
        return raised, calls
    finally:
        llm.client, llm.FALLBACKS = real_client, real_fallbacks


def test_success_makes_one_call():
    assert run_with({"primary": "ok"}) == ("ok", ["primary"])


def test_quota_overload_and_retired_models_fall_through():
    outcomes = {"primary": error(errors.ClientError, 429), "second": error(errors.ServerError, 503), "third": "ok"}
    assert run_with(outcomes) == ("ok", ["primary", "second", "third"])
    assert run_with({"primary": error(errors.ClientError, 404), "second": "ok"}) == ("ok", ["primary", "second"])


def test_bad_request_does_not_fall_through():
    result, calls = run_with({"primary": error(errors.ClientError, 400)})
    assert result.code == 400 and calls == ["primary"]


def test_last_error_is_raised_when_all_fail():
    busy = error(errors.ServerError, 503)
    result, calls = run_with({"primary": busy, "second": busy, "third": busy})
    assert result is busy and calls == ["primary", "second", "third"]


def test_fallback_model_is_not_called_twice():
    result, calls = run_with({"second": error(errors.ClientError, 429), "third": "ok"}, model="second")
    assert result == "ok" and calls == ["second", "third"]


def test_model_that_rejects_thinking_is_asked_again_without_it():
    from google.genai import types

    configs = []

    def generate_content(model, contents, config):
        configs.append(config.thinking_config)
        if config.thinking_config is not None:
            raise error(errors.ClientError, 400).__class__(400, {"error": {"code": 400, "message": "thinking_level is not supported", "status": "x"}}, None)
        return "ok"

    real = llm.client
    llm.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    try:
        config = types.GenerateContentConfig(thinking_config=llm.thinking("low"))
        assert llm.generate("primary", "prompt", config) == "ok"
    finally:
        llm.client = real
    assert configs[0].thinking_level == types.ThinkingLevel.LOW and configs[1] is None


def stream_with(outcomes):
    calls = []

    def generate_content_stream(model, contents, config):
        calls.append(model)
        outcome = outcomes[model]
        if isinstance(outcome, Exception):
            raise outcome
        for piece in outcome:
            if isinstance(piece, Exception):
                raise piece
            yield SimpleNamespace(text=piece)

    real_client, real_fallbacks = llm.client, llm.FALLBACKS
    llm.client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=generate_content_stream))
    llm.FALLBACKS = ["second"]
    try:
        return "".join(llm.stream("prompt", model="primary")), calls
    except errors.APIError as raised:
        return raised, calls
    finally:
        llm.client, llm.FALLBACKS = real_client, real_fallbacks


def test_stream_falls_back_before_any_text():
    assert stream_with({"primary": error(errors.ClientError, 429), "second": ["a", "b"]}) == ("ab", ["primary", "second"])


def test_stream_does_not_restart_after_text_was_sent():
    busy = error(errors.ServerError, 503)
    result, calls = stream_with({"primary": ["a", busy], "second": ["x"]})
    assert result is busy and calls == ["primary"]


def test_quota_errors_are_not_retried_on_the_same_model():
    assert 429 not in llm.QUICK.retry_options.http_status_codes


class Answer(BaseModel):
    value: str


def fake_gemini(outcome):
    def generate_content(model, contents, config):
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(parsed=Answer(value="gemini"), text=" gemini ")

    def generate_content_stream(model, contents, config):
        if isinstance(outcome, Exception):
            raise outcome
        yield SimpleNamespace(text="gemini")

    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content, generate_content_stream=generate_content_stream))


def fake_groq(outcome, calls):
    def create(model, messages, temperature, stream=False, response_format=None):
        calls.append(response_format)
        if isinstance(outcome, Exception):
            raise outcome
        if stream:
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=outcome))])])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def with_providers(gemini, backup, action):
    """Run action with fake Gemini and Groq clients; backup=None means GROQ_API_KEY is not set."""
    calls = []
    real = llm.client, llm.backup, llm.FALLBACKS
    llm.client, llm.FALLBACKS = fake_gemini(gemini), []
    llm.backup = None if backup is None else fake_groq(backup, calls)
    try:
        return action(), calls
    except Exception as raised:
        return raised, calls
    finally:
        llm.client, llm.backup, llm.FALLBACKS = real


def groq_error(kind, code):
    return kind("x", response=httpx.Response(code, request=httpx.Request("POST", "https://groq")), body=None)


def test_groq_is_not_called_when_gemini_answers():
    assert with_providers("ok", '{"value": "groq"}', lambda: llm.ask("p", Answer)) == (Answer(value="gemini"), [])


def test_groq_answers_when_gemini_is_overloaded_or_out_of_quota():
    for gemini in (error(errors.ServerError, 503), error(errors.ClientError, 429), httpx.ReadTimeout("slow")):
        result, calls = with_providers(gemini, '{"value": "groq"}', lambda: llm.ask("p", Answer))
        assert result == Answer(value="groq") and calls[0]["json_schema"]["name"] == "Answer"
        assert with_providers(gemini, " groq ", lambda: llm.ask("p")) == ("groq", [None])
        assert with_providers(gemini, "groq", lambda: "".join(llm.stream("p"))) == ("groq", [None])
    assert with_providers(httpx.ConnectError("down"), "rate 1%【2】", lambda: "".join(llm.stream("p")))[0] == "rate 1%[2]"


def test_bad_request_is_not_sent_to_groq():
    result, calls = with_providers(error(errors.ClientError, 400), "groq", lambda: llm.ask("p"))
    assert result.code == 400 and calls == []


def test_both_failing_gives_a_clear_message():
    result, _ = with_providers(error(errors.ServerError, 503), groq_error(groq.RateLimitError, 429), lambda: llm.ask("p"))
    assert llm.user_message(result) == llm.QUOTA
    result, _ = with_providers(error(errors.ClientError, 429), groq_error(groq.InternalServerError, 503), lambda: llm.ask("p"))
    assert llm.user_message(result) == llm.BUSY
    timeout = groq.APITimeoutError(request=httpx.Request("POST", "https://groq"))
    assert llm.user_message(with_providers(error(errors.ServerError, 503), timeout, lambda: llm.ask("p"))[0]) == llm.BUSY
    assert llm.user_message(ValueError("bug")) == llm.FAILED


def test_without_groq_key_gemini_runs_alone():
    real = llm.backup
    llm.backup = None
    try:
        assert llm.get_backup() is None
    finally:
        llm.backup = real
    assert with_providers("ok", None, lambda: llm.ask("p")) == ("gemini", [])
    busy = error(errors.ServerError, 503)
    assert with_providers(busy, None, lambda: llm.ask("p")) == (busy, [])
    assert llm.user_message(busy) == llm.BUSY


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("test_"):
            check()
            print("ok", name)
