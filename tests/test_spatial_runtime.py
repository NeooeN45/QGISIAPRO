"""Aurore/Atlas contract, with real worker threads and offline provider doubles."""
from __future__ import annotations

import copy
import io
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from QGISIA2 import agent_tools, spatial_api, spatial_ollama, spatial_runtime as rt  # noqa: E402

SECRET = "fixture-secret-not-a-real-key"
API = {"mode": "api", "provider": "openai", "name": "test-provider", "key": SECRET, "consent": True}
LOCAL = {"mode": "ollama", "name": "local:1"}


@pytest.fixture
def runtime(monkeypatch):
    # No provider call, network or QGIS installation required in the offline job.
    blocked = Mock(side_effect=AssertionError("unexpected external call"))
    for source in (spatial_api, spatial_ollama):
        monkeypatch.setattr(source, "_request", blocked)
    monkeypatch.setattr(agent_tools, "_spatial_get", blocked)
    monkeypatch.setattr(agent_tools, "_AGENT_SESSIONS", {})
    mock_bridge = SimpleNamespace(
        getLayersCatalog=Mock(return_value=[
            dict(id=k, name=k, type="vector", featureCount=1, crs="EPSG:2154") for k in ("Nord", "Sud")
        ]),
        getLayerDiagnostics=Mock(return_value={
            "layerId": "Sud", "layerType": "vector", "featureCount": 1, "sampledFeatureCount": 1,
            "invalidGeometryCount": 0, "emptyGeometryCount": 0, "uncheckedGeometryCount": 0,
            "isSampled": False, "fieldDiagnostics": [], "subsetString": "", "crs": "EPSG:2154",
        }),
    )
    server = SimpleNamespace(
        port=12345, executor=SimpleNamespace(run=Mock(side_effect=lambda fn: fn())),
        bridge=mock_bridge, _send_json=Mock(),
    )
    value = rt.SpatialRuntime(server)
    yield value
    wait_done(value)
    value.reset()
    blocked.assert_not_called()


def check_error(status, function, *args, **kwargs):
    with pytest.raises(rt.SessionError) as err:
        function(*args, **kwargs)
    assert err.value.status == status
    assert SECRET not in str(err.value)


def configure(runtime, **params):
    return runtime.configure({"version": runtime.state()["version"], **params})


def action(runtime, op, **params):
    return runtime.dispatch("POST", "/api/spatial/session", {
        "version": runtime.state()["version"], "id": "chat", "action": op, **params,
    })


def wait_done(runtime):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with runtime.lock:
            if not runtime.running:
                return runtime.state()
        time.sleep(0.002)
    pytest.fail("worker did not finish")


def turn(runtime, rid, query=None, choice=None):
    if choice is None:
        code, initial = action(runtime, "start", query=query, request_id=rid)
    else:
        code, initial = action(runtime, "respond", selected_option=choice, request_id=rid)
    assert code == 202
    assert initial["conversations"][0]["turns"][-1]["result"] is None
    state = wait_done(runtime)
    assert SECRET not in json.dumps([initial, state])
    assert "session_id" not in json.dumps([initial, state])
    return state["conversations"][0]["turns"][-1]["result"]


def reply(content="Réponse"):
    return {"choices": [{"message": {"content": content}}]}


def ask():
    return {"choices": [{"message": {"content": "", "tool_calls": [
        {"id": "q1", "type": "function", "function": {"name": "ask_user",
         "arguments": json.dumps({"question": "Quelle version ?", "options": ["Avant", "Après"]})}},
    ]}}]}


def test_poll_and_switch_retain_draft_and_local_clarification(runtime):
    code, state = action(runtime, "draft", draft="Contrôle")
    assert code == 200 and state["conversations"][0]["draft"] == "Contrôle"
    s = runtime.dispatch("GET", f"/api/spatial/state?since={state['version']}", {})[1]
    assert s == {k: state[k] for k in ("version", "model", "epoch")}
    check_error(503, runtime.dispatch, "POST", "/api/spatial/switch", {"view": "atlas"})
    runtime.server.spatial_switch = Mock(return_value={"ok": True})
    for view in ("atlas", "aurore", "settings"):
        assert runtime.dispatch("POST", "/api/spatial/switch", {"view": view}) == (200, {"ok": True})
        assert runtime.state() == state
        runtime.server.spatial_switch.assert_called_with(view)
    p = turn(runtime, "r1", "Contrôle")
    assert p["status"] == "paused" and "session_id" not in p and len(runtime.assistant.pending) == 1
    check_error(400, action, runtime, "respond", selected_option="Nord", request_id="r2")
    done = turn(runtime, "r2", choice=p["options"][1])
    assert done["status"] == "completed" and done["evidence"]["inspected"] == 1
    runtime.server.bridge.getLayerDiagnostics.assert_called_once_with("Sud")
    check_error(409, action, runtime, "respond", selected_option=p["options"][1], request_id="r3")
    assert turn(runtime, "r4", "Bonjour")["status"] == "needs_input"


@pytest.mark.parametrize("body", [
    {"view": "halo"}, {"view": "atlas", "extra": True}, {"view": None}, {},
])
def test_switch_accepts_only_named_views(runtime, body):
    check_error(400, runtime.dispatch, "POST", "/api/spatial/switch", body)
    runtime.server.executor.run.assert_not_called()


def test_provider_boundary_readonly_and_project_reset(runtime, monkeypatch):
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_ollama, "check_model", lambda n: n)
    received = []

    def chat(**kwargs):
        received.append(copy.deepcopy(kwargs))
        return reply()

    monkeypatch.setattr(spatial_api, "chat", chat)
    monkeypatch.setattr(spatial_ollama, "chat", chat)
    turn(runtime, "local", "Liste les couches")
    cfg = configure(runtime, **API)
    assert cfg["model"]["provider"] == "openai" and SECRET not in json.dumps(cfg)
    assert turn(runtime, "api", "Explique le SIG")["engine"] == "api"
    assert received[0]["api_keys"] == {"openai": SECRET}
    assert [m["role"] for m in received[0]["messages"]] == ["system", "user"]
    assert {t["function"]["name"] for t in received[0]["tools"]}.isdisjoint({"bufferLayer", "runScript"})
    turn(runtime, "api2", "Et un SCR ?")
    assert [m["content"] for m in received[1]["messages"][1:]] == ["Explique le SIG", "Réponse", "Et un SCR ?"]
    # Deterministic QGIS commands always precede the provider.
    assert turn(runtime, "check", "Liste les couches")["model_calls"] == 0
    assert len(received) == 2
    new = configure(runtime, **LOCAL)
    assert new["version"] > cfg["version"] and runtime._key is None
    assert turn(runtime, "ollama", "Rappelle le contexte")["engine"] == "ollama"
    assert received[-1]["api_keys"] == {}
    assert [m["content"] for m in received[-1]["messages"][1:]] == ["Rappelle le contexte"]
    assert len(runtime.state()["conversations"][0]["turns"]) == 5
    configure(runtime, **API)
    previous = runtime.state()
    stale_chat = runtime._tool_chat(previous["epoch"], "api", "openai")
    runtime.reset()
    state = runtime.state()
    assert state["epoch"] > previous["epoch"] and state["version"] > previous["version"]
    assert state["conversations"] == [] and state["model"]["mode"] == "tools"
    assert runtime._key is None
    with pytest.raises(RuntimeError):
        stale_chat()
    check_error(409, configure, runtime, **API, version=previous["version"])


@pytest.mark.parametrize("change", [
    {"mode": "unknown"}, {"key": ""}, {"name": SECRET}, {"consent": False},
    {"consent": 1}, {"provider": "invalid"}, {"provider": ["openai"]}, {"extra": "denied"},
])
def test_invalid_api_config_never_uses_key_or_modifies_state(runtime, change):
    before = runtime.state()
    check_error(400, configure, runtime, **{**API, **change})
    assert runtime.state() == before and runtime._key is None


def test_catalogue_and_provider_errors(runtime, monkeypatch):
    assert "openai" in runtime.dispatch("GET", "/api/spatial/providers", {})[1]["providers"]
    monkeypatch.setattr(spatial_ollama, "list_models", Mock(return_value=["local:1"]))
    assert runtime.dispatch("GET", "/api/spatial/ollama", {}) == (200, {"models": ["local:1"]})
    spatial_ollama.list_models.side_effect = spatial_ollama.OllamaError("Service indisponible")
    check_error(503, runtime.dispatch, "GET", "/api/spatial/ollama", {})
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=False))
    check_error(400, configure, runtime, **API)
    spatial_api.check_model.side_effect = spatial_api.ApiError("Modèle absent")
    check_error(400, configure, runtime, **API)
    assert runtime._key is None
    check_error(404, runtime.dispatch, "GET", "/api/spatial/session", {})


def test_api_pause_resumes_without_storing_credentials_or_tool_messages(runtime, monkeypatch):
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_api, "chat", Mock(side_effect=[ask(), reply("Fini")]))
    configure(runtime, **API)
    pause = turn(runtime, "one", "Aide-moi")
    assert "session_id" not in pause
    sid = next(iter(runtime.paused))
    hold = agent_tools._AGENT_SESSIONS[sid]
    assert hold["api_keys"] == {} and SECRET not in repr(hold)
    assert hold["spatial_readonly"] is True
    resumed = turn(runtime, "two", choice="Après")
    assert resumed["content"] == "Fini" and "trace" not in resumed
    assert sid not in runtime.paused and sid not in agent_tools._AGENT_SESSIONS
    assert spatial_api.chat.call_count == 2


def test_switch_provider_clears_paused_tool_state_and_invalidates_bound_chat(runtime, monkeypatch):
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_api, "chat", Mock(side_effect=[ask()]))
    config = configure(runtime, **API)
    chat = runtime._tool_chat(config["epoch"], "api", "openai")
    turn(runtime, "first", "Bonjour")
    sid = next(iter(runtime.paused))
    configure(runtime, mode="tools")
    assert not runtime.paused and sid not in agent_tools._AGENT_SESSIONS
    assert runtime._key is None
    with pytest.raises(RuntimeError):
        chat()
    assert spatial_api.chat.call_count == 1


def test_remote_error_never_leaks_api_exception_or_raw_trace(runtime, monkeypatch):
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_api, "chat", Mock(side_effect=RuntimeError(SECRET)))
    configure(runtime, **API)
    result = turn(runtime, "one", "Explique le SIG")
    assert result["status"] == "failed" and result["reason"] == "model_error"
    assert "trace" not in result and "api_keys" not in result


def test_configuration_rechecks_state_after_background_lookup(runtime, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def check(*args):
        entered.set()
        assert release.wait(5)
        return True

    monkeypatch.setattr(spatial_api, "check_model", check)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(configure, runtime, **API)
        try:
            assert entered.wait(3)
            # A change in the other surface wins over a stale provider response.
            action(runtime, "draft", draft="Contenu préservé")
        finally:
            release.set()
        check_error(409, future.result, timeout=5)
    assert runtime._key is None and runtime.state()["model"]["mode"] == "tools"
    assert runtime.state()["conversations"][0]["draft"] == "Contenu préservé"


def test_concurrent_send_and_stale_qgis_callback_are_blocked(runtime):
    entered, release = threading.Event(), threading.Event()

    def delayed(fn):
        entered.set()
        assert release.wait(5)
        return fn()

    runtime.server.executor.run.side_effect = delayed
    action(runtime, "start", request_id="first", query="Liste les couches")
    try:
        assert entered.wait(3)
        check_error(409, action, runtime, "start", id="other", request_id="second", query="Liste les couches")
        check_error(409, configure, runtime, **API)
        runtime.reset()
    finally:
        release.set()
    assert wait_done(runtime)["conversations"] == []
    runtime.server.bridge.getLayersCatalog.assert_not_called()


def test_late_provider_pause_does_not_cross_project_boundary(runtime, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def chat(**kw):
        entered.set()
        assert release.wait(5)
        return ask()

    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_api, "chat", chat)
    configure(runtime, **API)
    action(runtime, "start", request_id="first", query="Bonjour")
    try:
        assert entered.wait(3)
        runtime.reset()
    finally:
        release.set()
    assert wait_done(runtime)["conversations"] == []
    assert not runtime.paused and not agent_tools._AGENT_SESSIONS


def test_thread_start_and_worker_exceptions_finish_current_turn(runtime, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(rt.threading.Thread, "start", Mock(side_effect=RuntimeError(SECRET)))
        code, state = action(runtime, "start", request_id="one", query="Bonjour")
    assert code == 200 and state["conversations"][0]["turns"][0]["result"]["status"] == "failed"
    assert SECRET not in json.dumps(state)
    monkeypatch.setattr(runtime, "_execute", Mock(side_effect=RuntimeError(SECRET)))
    assert turn(runtime, "second", "Bonjour")["status"] == "failed"


def test_handler_rejects_another_instance_and_sanitizes_internal_errors(runtime):
    handler = SimpleNamespace(headers={"Origin": "http://127.0.0.1:23456"}, path="/api/spatial/state")
    runtime.handle(handler, "GET")
    assert runtime.server._send_json.call_args.args[1] == 403
    handler.headers["Origin"] = "http://127.0.0.1:12345"
    handler.path = "/api/spatial/switch"
    payload = b'{"view":"atlas"}'
    handler.headers["Content-Length"] = str(len(payload))
    handler.rfile = io.BytesIO(payload)
    runtime.server.spatial_switch = Mock(side_effect=RuntimeError(SECRET))
    runtime.handle(handler, "POST")
    _, code, data = runtime.server._send_json.call_args.args
    assert code == 500 and data["ok"] is False and SECRET not in json.dumps(data)


def test_asset_token_is_injected_into_html_only_and_no_caching():
    handler = Mock(wfile=io.BytesIO())
    rt.serve_asset(handler, "/spatial/", "fixture-view-token")
    handler.send_response.assert_called_once_with(200)
    assert b"fixture-view-token" in handler.wfile.getvalue()
    headers = dict(c.args for c in handler.send_header.call_args_list)
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    handler = Mock(wfile=io.BytesIO())
    rt.serve_asset(handler, "/spatial/marque.svg", "fixture-view-token")
    assert b"fixture-view-token" not in handler.wfile.getvalue()
    rt.serve_asset(handler, "/spatial/../spatial_runtime.py", "fixture-view-token")
    handler.send_error.assert_called_once_with(404)


@pytest.mark.parametrize("provider", [False, True])
@pytest.mark.parametrize("op", ["delete", "start", "configure", "expire", "reset"])
def test_retired_questions_drop_context_and_invalidate_choices(runtime, monkeypatch, provider, op):
    clock = [0]
    monkeypatch.setattr(rt, "monotonic", lambda: clock[0])
    monkeypatch.setattr(spatial_api, "check_model", Mock(return_value=True))
    monkeypatch.setattr(spatial_api, "chat", Mock(side_effect=[ask()]))
    if provider:
        configure(runtime, **API)
    local = runtime.assistant
    pause = turn(runtime, "first", "Bonjour" if provider else "Contrôle")
    sid = next(iter(runtime.paused))
    assert sid in (agent_tools._AGENT_SESSIONS if provider else local.pending)
    assert sid not in json.dumps(action(runtime, "draft", draft="Travail en cours"))
    current = runtime.state()["version"]
    if op == "delete":
        action(runtime, "delete")
    elif op == "start":
        turn(runtime, "second", "Liste les couches")
    elif op == "configure":
        configure(runtime, **({"mode": "tools"} if provider else API))
    elif op == "reset":
        runtime.reset()
    else:
        clock[0] += 301
    state = runtime.state(since=current)
    assert state["version"] > current and sid not in json.dumps(state)
    assert not runtime.paused and not agent_tools._AGENT_SESSIONS and not local.pending
    if op in ("configure", "expire"):
        result = state["conversations"][0]["turns"][0]["result"]
        assert result["reason"] == "clarification_expired" and "options" not in result
        check_error(409, action, runtime, "respond", selected_option=pause["options"][0], request_id="later")


def test_malformed_provider_pause_never_leaves_pending_turn(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "_execute", Mock(return_value={"paused": True, "engine": "api"}))
    assert turn(runtime, "one", "Bonjour")["status"] == "review"
    assert not runtime.paused
