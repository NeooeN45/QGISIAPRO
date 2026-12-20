"""Offline-only checks for the four fixed HTTP providers and the agent loop."""
import io
import json
from types import SimpleNamespace

import pytest

from QGISIA2 import spatial_api as api

KEY = "test-key-not-real-000"
QUERY = [{"role": "user", "content": "Mon projet privé"}]
ENDPOINTS = {
    "openai": ("api.openai.com", "/v1", "/models"),
    "openrouter": ("openrouter.ai", "/api/v1", "/models/user"),
    "gemini": ("generativelanguage.googleapis.com", "/v1beta/openai", "/models"),
    "nvidia_nim": ("integrate.api.nvidia.com", "/v1", "/models"),
}


@pytest.fixture(autouse=True)
def wire(monkeypatch):
    cfg = {"budgets": {"daily_max_usd": 5, "per_request_max_usd": 0.5}}
    monkeypatch.setattr(api._gateway, "_budget", api._gateway.BudgetTracker())
    monkeypatch.setattr(api._gateway, "load_config", lambda: cfg)
    mock = SimpleNamespace(requests=[], responses=[], closed=0, cfg=cfg)

    class FakeConnection:
        sock = None

        def __init__(self, host, timeout, context):
            self.host = host
            self.timeout = timeout
            assert context.check_hostname

        def set_debuglevel(self, n):
            assert n == 0

        def request(self, method, path, body, headers):
            mock.requests.append((self.host, method, path, body, headers, self.timeout))

        def getresponse(self):
            item = mock.responses.pop(0)
            if isinstance(item, Exception):
                raise item
            status, data = item
            raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
            return SimpleNamespace(status=status, read1=io.BytesIO(raw).read1, length=None)

        def close(self):
            mock.closed += 1

    monkeypatch.setattr(api.http.client, "HTTPSConnection", FakeConnection)
    monkeypatch.setenv("HTTPS_PROXY", "http://nonexistent.invalid:4567")
    return mock


def reply(content="OK", **extra):
    return {"choices": [{"message": {"role": "assistant", "content": content}}], **extra}


def chat(provider="openai", **kwargs):
    return api.chat(provider + "/" + api.PROVIDERS[provider]["default"], QUERY, {provider: KEY}, **kwargs)


@pytest.mark.parametrize("provider", ENDPOINTS)
def test_catalogue_get_no_prompt_no_charge(provider, wire):
    name = api.PROVIDERS[provider]["default"]
    host, prefix, suffix = ENDPOINTS[provider]
    wire.responses.append((200, {"data": [{"id": name}]}))
    assert api.check_model(provider, name, KEY) is True
    assert len(wire.requests) == wire.closed == 1
    assert wire.requests[0] == (
        host, "GET", prefix + suffix, None,
        {"Accept": "application/json", "Authorization": "Bearer " + KEY}, 10,
    )
    assert api._gateway.get_budget()["request_count"] == 0


@pytest.mark.parametrize("catalogue", [{}, {"data": []}, {"data": [{"id": "other"}]}, {"data": "bad"}])
def test_unconfirmed_model(wire, catalogue):
    wire.responses.append((200, catalogue))
    with pytest.raises(api.ApiError):
        api.check_model("openai", "some-model", KEY)
    assert len(wire.requests) == wire.closed == 1


@pytest.mark.parametrize("provider", ENDPOINTS)
def test_chat_contract(provider, wire):
    tools = [{"type": "function", "function": {"name": "getLayersList"}}]
    wire.responses.append((200, reply(usage={"cost": 0.025})))
    data = chat(provider, tools=tools)
    assert data["choices"][0]["message"]["content"] == "OK"
    assert len(wire.requests) == wire.closed == 1
    expected_host, prefix, _ = ENDPOINTS[provider]
    host, method, path, raw, headers, timeout = wire.requests[0]
    assert (host, method, path, timeout) == (expected_host, "POST", prefix + "/chat/completions", 90)
    assert headers["Authorization"] == "Bearer " + KEY and KEY.encode() not in raw
    body = json.loads(raw)
    assert body["tools"] == tools and body["messages"] == QUERY
    assert body["model"] == api.PROVIDERS[provider]["default"]
    assert body["stream"] is False
    if provider == "openai":
        assert body["store"] is False
    if provider == "openrouter":
        assert body["provider"]["allow_fallbacks"] is False
        assert data["_gateway"]["cost_usd"] == 0.025
    else:
        assert data["_gateway"]["cost_usd"] is None
        assert data["_gateway"]["budget"]["cost_incomplete"]
    assert api._gateway.get_budget()["request_count"] == 1


@pytest.mark.parametrize("bad_model", ["", "/anything", "https://foo", "a\n", "../escape", "model?x", "x"*193, 5])
def test_invalid_identifiers_never_leave_the_process(wire, bad_model):
    with pytest.raises(api.ApiError):
        api.check_model("openai", bad_model, KEY)
    assert not wire.requests


def test_bad_keys_and_cross_provider_configuration(wire):
    for bad in ("", "a b", KEY + "\r\nX-Header: test", KEY + '"', KEY + "\\", None, "A"*4097):
        with pytest.raises(api.ApiError):
            api.check_model("openai", "model", bad)
    with pytest.raises(api.ApiError):
        api.check_model("openai", "model-" + KEY, KEY)
    with pytest.raises(api.ApiError):
        api.check_model("custom", "model", KEY)
    with pytest.raises(api.ApiError):
        api.chat("openai/model", QUERY, {"openai": KEY, "gemini": "other-key"})
    with pytest.raises(api.ApiError):
        api.chat("openai/model", [{"role": "user", "content": KEY}], {"openai": KEY})
    with pytest.raises(api.ApiError):
        api.chat("model", QUERY, {"openai": KEY})
    assert not wire.requests


@pytest.mark.parametrize("failure", [
    (301, {}), (302, {}), (307, {}), (308, {}), (401, {}), (402, {}), (403, {}),
    (429, {}), (500, {"error": KEY}), (200, {"error": {"message": KEY}}),
    (200, reply(content=KEY)), (200, b'{"a":1,"a":2}'), (200, b'{"a":NaN}'),
    (200, b"\xff"), (200, {}), (200, {"choices": []}), (200, {"choices": [{"message": None}]}),
    (200, reply("")), (200, {"choices": [{"message": {"role": "user", "content": "Bonjour"}}]}),
    (200, {"choices": [{"message": {"tool_calls": [{"id": "unsolicited"}]}}]}),
    (200, {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}),
    (200, b" "*(api._MAX_RESULT+1)), TimeoutError(KEY),
], ids=lambda x: str(x[0]) if isinstance(x, tuple) else "timeout")
def test_no_retry_or_secret_leak_on_failure(wire, failure, capsys):
    wire.responses.extend([failure, (200, reply())])
    with pytest.raises(api.ApiError) as error:
        chat()
    assert KEY not in str(error.value)
    assert len(wire.requests) == wire.closed == 1
    assert KEY not in "".join(capsys.readouterr())


def test_missing_bytes_and_deadline():
    response = SimpleNamespace(length=1, read1=lambda size: b"")
    connection = SimpleNamespace(sock=None)
    with pytest.raises(api.ApiError, match="incomplète"):
        api._read(connection, response, 10, api.time.monotonic() + 10)
    with pytest.raises(TimeoutError):
        api._read(connection, response, 10, api.time.monotonic() - 1)


def test_caps_and_budget_before_network(wire):
    for options in ({"max_tokens": 0}, {"max_tokens": True}, {"max_tokens": 4097},
                    {"temperature": float("inf")}, {"stream": True}, {"tools": [None]*129}):
        with pytest.raises(api.ApiError):
            chat(**options)
    with pytest.raises(api.ApiError):
        api.chat("openai/model", [{"content": "x"*api._MAX_REQUEST}], {"openai": KEY})
    for key in ("daily_max_usd", "per_request_max_usd"):
        wire.cfg["budgets"] = {key: 0}
        with pytest.raises(api._gateway.BudgetExceededError):
            chat()
    assert not wire.requests


def test_cost_cap_after_response_is_not_a_retry(wire):
    wire.responses.append((200, reply(usage={"cost": 1.5})))
    with pytest.raises(api._gateway.BudgetExceededError):
        chat("openrouter")
    assert len(wire.requests) == wire.closed == 1
    assert api._gateway.get_budget()["total_usd"] == 1.5


def test_tool_loop_resumes_on_same_model(wire):
    from QGISIA2 import agent_tools

    tool_call = {"id": "a1", "type": "function", "function": {
        "name": "ask_user", "arguments": json.dumps({"question": "Couche ?", "options": ["A", "B"]})}}
    wire.responses.extend([
        (200, {"choices": [{"message": {"content": None, "tool_calls": [tool_call]},
                            "finish_reason": "tool_calls"}]}),
        (200, reply("Couche A")),
    ])
    result = agent_tools.run_tool_loop(QUERY, {"openai": KEY}, model="openai/gpt-5-mini",
                                       max_iters=2, chat_fn=api.chat)
    assert result["paused"]
    resumed = agent_tools.resume_tool_loop(result["session_id"], "A")
    assert resumed["status"] == "completed" and resumed["content"] == "Couche A"
    assert len(wire.requests) == wire.closed == 2
    msg = json.loads(wire.requests[-1][3])["messages"]
    assert msg[-1]["role"] == "tool" and msg[-1]["tool_call_id"] == "a1"
    assert json.loads(msg[-1]["content"]) == {"selected_option": "A"}
