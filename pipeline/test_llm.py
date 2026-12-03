import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parent.parent))

from google.genai import errors

from pipeline import llm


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


def test_model_that_times_out_falls_through():
    assert run_with({"primary": llm.httpx.ReadTimeout("slow"), "second": "ok"}) == ("ok", ["primary", "second"])
    assert stream_with({"primary": llm.httpx.ReadTimeout("slow"), "second": ["a"]}) == ("a", ["primary", "second"])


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


def test_user_message_says_why_no_answer_came():
    assert llm.user_message(error(errors.ClientError, 429)) == llm.QUOTA
    assert llm.user_message(error(errors.ServerError, 503)) == llm.BUSY
    assert llm.user_message(llm.httpx.ReadTimeout("slow")) == llm.BUSY
    assert llm.user_message(ValueError("bug")) == llm.FAILED


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("test_"):
            check()
            print("ok", name)
