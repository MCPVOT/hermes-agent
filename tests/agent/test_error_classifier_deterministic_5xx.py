"""Regression for #179054: a deterministic no-answer 5xx aborts and falls back instead of being resent.

An OpenAI-compatible gateway answers HTTP 502 with ``error.code: empty_answer`` and says the same request
to the same model will likely end the same way (the model finished without writing an answer or calling
a tool). Every 502 mapped to a retryable ``server_error``, so Hermes resent the identical request across
every retry cycle and hid the gateway message behind "Provider temporarily unavailable". A 5xx whose
error code or wording says the failure is deterministic is a format_error: abort this call and fall back.
"""

from types import SimpleNamespace

import pytest

from agent.error_classifier import FailoverReason, classify_api_error

EMPTY_ANSWER_MESSAGE = (
    "'openai/gpt-6.3-astra' (stop reason stop) finished without writing an answer or calling a tool. "
    "The same request to the same model will likely end the same way: pick another model, or shorten "
    "or rephrase the conversation. Each attempt is billed like any answer. Flocta request ID: 4ada4879-0"
)


class MockAPIError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body or {}
        self.response = SimpleNamespace(headers={})


def _body(message, code=None, error_type="api_error"):
    error = {"message": message, "type": error_type, "param": None}
    if code:
        error["code"] = code
    return {"error": error}


def _classify(status, body, message=None):
    message = body["error"]["message"] if message is None else message
    return classify_api_error(MockAPIError(message, status_code=status, body=body),
                              provider="openrouter", model="openai/gpt-6.3-astra")


@pytest.mark.parametrize("status,code,message", [
    (502, "empty_answer", EMPTY_ANSWER_MESSAGE),
    (502, None, EMPTY_ANSWER_MESSAGE),
    (502, "answer_cut_short", "stream ended before the answer finished"),
    (500, "empty_answer", EMPTY_ANSWER_MESSAGE),
    (503, "empty_answer", EMPTY_ANSWER_MESSAGE),
], ids=["502-empty-answer", "502-wording-only", "502-answer-cut-short", "500-empty-answer", "503-empty-answer"])
def test_a_deterministic_no_answer_5xx_aborts_and_falls_back(status, code, message):
    verdict = _classify(status, _body(message, code))
    assert verdict.reason == FailoverReason.format_error
    assert verdict.retryable is False
    assert verdict.should_fallback is True


@pytest.mark.parametrize("status,message", [
    (502, "Bad Gateway"),
    (502, "upstream connect error"),
    (503, "Service Unavailable"),
    (529, "Overloaded"),
], ids=["502-bad-gateway", "502-upstream-connect", "503", "529"])
def test_a_transient_5xx_stays_retryable(status, message):
    verdict = _classify(status, _body(message))
    expected = FailoverReason.overloaded if status in (503, 529) else FailoverReason.server_error
    assert verdict.reason == expected
    assert verdict.retryable is True


def test_a_5xx_invalid_request_error_keeps_the_validation_verdict():
    verdict = _classify(502, _body("Unsupported parameter: foo", "invalid_request_error", "invalid_request_error"))
    assert verdict.reason == FailoverReason.format_error
    assert verdict.retryable is False


def test_a_server_injected_parameter_5xx_stays_retryable():
    body = {"message": "prompt_cache_retention is not supported on this model",
            "type": "invalid_request_error", "param": "prompt_cache_retention", "code": "invalid_parameter"}
    verdict = classify_api_error(
        MockAPIError("Error code: 502 - prompt_cache_retention is not supported on this model",
                     status_code=502, body={"error": body}),
        provider="openai-codex", model="gpt-5.6-sol",
    )
    assert verdict.reason == FailoverReason.server_error
    assert verdict.retryable is True
