"""Gateway behavior against a fake LiteLLM adapter. No QGIS, network, or API keys."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "QGISIA2"))
import llm_gateway as gateway  # noqa: E402


TEXT = {"choices": [{"delta": {"content": "Salut"}}]}
USAGE = {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}
MESSAGES = [{"role": "user", "content": "Synthèse"}]
SENSITIVE = "do-not-show-this-in-an-error"


@pytest.fixture
def adapter(monkeypatch):
    cfg = {
        "aliases": {"default": {"primary": "openai/a", "fallbacks": ["openai/b"]}},
        "budgets": {"daily_max_usd": 1, "per_request_max_usd": 0.5},
        "retry": {"max_attempts": 2, "request_timeout_seconds": 45, "backoff_seconds": [1]},
    }
    fake = SimpleNamespace(
        cfg=cfg,
        completion=Mock(return_value=USAGE),
        completion_cost=Mock(return_value=0.25),
        sleep=Mock(),
    )
    monkeypatch.setitem(sys.modules, "litellm", fake)
    monkeypatch.setattr(gateway, "load_config", lambda: cfg)
    monkeypatch.setattr(gateway, "is_vendor_ready", lambda: True)
    monkeypatch.setattr(gateway, "_budget", gateway.BudgetTracker())
    monkeypatch.setattr(gateway.time, "sleep", fake.sleep)
    return fake


def test_response_budget_includes_current_request(adapter):
    gateway._budget.add("old", 0.75)
    meta = gateway.chat("default", MESSAGES)["_gateway"]
    assert meta["cost_usd"] == 0.25
    assert meta["budget"]["spent_usd"] == 1
    assert meta["budget"]["warning"] and meta["budget"]["limit_reached"]
    with pytest.raises(gateway.BudgetExceededError):
        gateway.chat("default", MESSAGES)
    assert adapter.completion.call_count == 1


def test_rounded_display_does_not_block_just_under_limit(adapter):
    gateway._budget.add("old", 0.99999)
    assert gateway.budget_status(adapter.cfg)["spent_usd"] < 1


@pytest.mark.parametrize("price", [None, float("nan"), -1, float("inf"), True, "bad"])
def test_missing_or_invalid_cost_is_not_free(adapter, price):
    adapter.completion_cost.return_value = price
    meta = gateway.chat("default", MESSAGES)["_gateway"]
    assert meta["cost_usd"] is None
    assert meta["budget"]["cost_incomplete"] and meta["budget"]["warning"]
    assert gateway.get_budget()["unpriced_requests"] == 1
    assert gateway.get_budget()["by_model"] == {}


def test_tracking_failure_is_visible_and_resets_the_next_day(adapter):
    adapter.completion_cost.side_effect = ValueError(SENSITIVE)
    meta = gateway.chat("default", MESSAGES)["_gateway"]
    assert meta["budget"]["unpriced_requests"] == 1
    assert SENSITIVE not in str(meta)
    assert adapter.completion.call_count == 1
    gateway._budget._day = gateway.date(2001, 1, 1)
    assert gateway.get_budget()["unpriced_requests"] == 0


def test_zero_cost_is_distinct_from_unknown(adapter):
    adapter.completion_cost.return_value = 0.0
    meta = gateway.chat("default", MESSAGES)["_gateway"]
    assert meta["cost_usd"] == 0 and not meta["budget"]["cost_incomplete"]


@pytest.mark.parametrize("stream", [False, True])
def test_provider_budget_error_never_retried_or_revealed(adapter, stream):
    provider_error = type("BudgetExceededError", (Exception,), {})
    adapter.completion.side_effect = provider_error(SENSITIVE)
    with pytest.raises(gateway.BudgetExceededError) as err:
        result = gateway.chat("default", MESSAGES, stream=stream)
        if stream:
            list(result)
    assert SENSITIVE not in str(err.value)
    assert adapter.completion.call_count == 1
    adapter.sleep.assert_not_called()


@pytest.mark.parametrize("stream", [False, True])
def test_over_cap_is_recorded_once_and_never_replayed(adapter, stream):
    adapter.completion.return_value = iter([TEXT, USAGE]) if stream else USAGE
    adapter.completion_cost.return_value = 0.51
    with pytest.raises(gateway.BudgetExceededError):
        result = gateway.chat("default", MESSAGES, stream=stream)
        if stream:
            list(result)
    assert gateway.get_budget()["total_usd"] == 0.51
    assert gateway.get_budget()["request_count"] == 1
    assert adapter.completion.call_count == 1


def test_stricter_model_cap_wins(adapter):
    adapter.cfg["aliases"]["default"]["max_cost_usd"] = 0.10
    with pytest.raises(gateway.BudgetExceededError):
        gateway.chat("default", MESSAGES)
    assert adapter.completion.call_count == 1


@pytest.mark.parametrize("cap", [0, -0.5, True, float("nan"), "invalid"])
def test_bad_limit_fails_before_network(adapter, cap):
    adapter.cfg["budgets"]["per_request_max_usd"] = cap
    with pytest.raises((gateway.BudgetExceededError, ValueError)):
        gateway.chat("default", MESSAGES)
    adapter.completion.assert_not_called()


def test_retry_delay_and_timeout_are_bounded_and_errors_sanitized(adapter):
    adapter.cfg["retry"] = {
        "max_attempts": 9999, "request_timeout_seconds": 9999, "backoff_seconds": [9999],
    }
    adapter.cfg["aliases"]["default"]["fallbacks"] = ["openai/a"] + [
        "openai/" + str(i) for i in range(10)
    ]
    adapter.completion.side_effect = RuntimeError(SENSITIVE)
    with pytest.raises(RuntimeError) as err:
        gateway.chat("default", MESSAGES, api_keys={"openai": SENSITIVE})
    assert SENSITIVE not in str(err.value)
    assert adapter.completion.call_count == 5
    assert adapter.sleep.call_args_list == [call(30)] * 4
    for attempt in adapter.completion.call_args_list:
        assert attempt.kwargs["timeout"] == 300
        assert attempt.kwargs["num_retries"] == 0


def test_budget_rechecked_after_retry_delay(adapter):
    adapter.completion.side_effect = [OSError(), USAGE]
    adapter.sleep.side_effect = lambda _: gateway._budget.add("other-thread", 1.0)
    with pytest.raises(gateway.BudgetExceededError):
        gateway.chat("default", MESSAGES)
    assert adapter.completion.call_count == 1


def test_missing_or_broken_response_cannot_trigger_paid_replay(adapter):
    adapter.completion.return_value = object()
    with pytest.raises(RuntimeError, match="illisible"):
        gateway.chat("default", MESSAGES)
    assert adapter.completion.call_count == 1
    assert gateway.get_budget()["request_count"] == 1


def test_ollama_does_not_leak_to_nvidia_when_both_are_configured(adapter):
    gateway.chat("ollama/test", MESSAGES, api_keys={"nvidia_nim": SENSITIVE})
    kwargs = adapter.completion.call_args.kwargs
    assert kwargs["model"] == "ollama/test"
    assert kwargs["api_base"] == "http://localhost:11434"
    assert SENSITIVE not in str(kwargs)


def test_native_provider_and_legacy_nim_catalog(adapter):
    keys = {"groq": "native", "nvidia_nim": "nim"}
    gateway.chat("groq/llama", MESSAGES, api_keys=keys)
    assert adapter.completion.call_args.kwargs["api_key"] == "native"
    for model in ["nvidia_nim/meta/llama", "meta/llama"]:
        gateway.chat(model, MESSAGES, api_keys=keys)
        kwargs = adapter.completion.call_args.kwargs
        assert kwargs["model"] == "openai/meta/llama"
        assert kwargs["api_key"] == "nim"


def test_lazy_stream_budget_checked_at_iteration(adapter):
    stream = gateway.chat("default", MESSAGES, stream=True)
    gateway._budget.add("other-thread", 1)
    with pytest.raises(gateway.BudgetExceededError):
        next(stream)
    adapter.completion.assert_not_called()


def test_stream_fallback_only_before_output_and_usage_preferred(adapter):
    adapter.completion.side_effect = [OSError(SENSITIVE), iter([TEXT, USAGE])]
    assert list(gateway.chat("default", MESSAGES, stream=True)) == [TEXT, USAGE]
    assert adapter.completion.call_args.kwargs["stream_options"] == {"include_usage": True}
    adapter.completion_cost.assert_called_once_with(completion_response=USAGE)
    assert gateway.get_budget()["by_model"] == {"openai/b": 0.25}
    adapter.sleep.assert_called_once_with(1)


def test_missing_usage_text_estimate_marked(adapter):
    adapter.completion.return_value = iter([TEXT, TEXT])
    list(gateway.chat("default", MESSAGES, stream=True))
    adapter.completion_cost.assert_called_once_with(
        model="openai/a", messages=MESSAGES, completion="SalutSalut"
    )
    assert gateway.get_budget()["estimated_requests"] == 1


@pytest.mark.parametrize("chunk", [
    {"choices": [{"delta": {"tool_calls": [{}]}}]},
    {"choices": [{"delta": {"content": "s" * 65537}}]},
])
def test_never_price_incomplete_text_or_tool_calls_as_full_stream(adapter, chunk):
    adapter.completion.return_value = iter([TEXT, chunk])
    list(gateway.chat("default", MESSAGES, stream=True))
    adapter.completion_cost.assert_not_called()
    assert gateway.get_budget()["unpriced_requests"] == 1


def test_partial_failure_does_not_fallback_or_expose_error(adapter):
    def interrupted():
        yield TEXT
        raise ConnectionError(SENSITIVE)

    adapter.completion.return_value = interrupted()
    stream = gateway.chat("default", MESSAGES, stream=True)
    assert next(stream) == TEXT
    with pytest.raises(RuntimeError) as err:
        next(stream)
    assert SENSITIVE not in str(err.value)
    assert adapter.completion.call_count == 1
    assert gateway.get_budget()["unpriced_requests"] == 1


def test_cancelled_stream_closes_provider_and_notes_unpriced_use(adapter):
    closed = []

    def interrupted():
        try:
            yield TEXT
            yield USAGE
        finally:
            closed.append(True)

    adapter.completion.return_value = interrupted()
    stream = gateway.chat("default", MESSAGES, stream=True)
    assert next(stream) == TEXT
    stream.close()
    assert closed == [True]
    assert gateway.get_budget()["unpriced_requests"] == 1
    assert adapter.completion.call_count == 1
