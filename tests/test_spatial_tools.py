"""Model-facing QGIS policy. No real network, model, SDK or QGIS required."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "QGISIA2"))
import agent_tools as at  # noqa: E402


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(at, "_AGENT_SESSIONS", {})
    monkeypatch.setattr(at.http.client, "HTTPConnection", Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(at, "execute_tool_call", Mock(side_effect=AssertionError("generic MCP dispatch")))
    monkeypatch.setattr(at, "execute_native_tool", Mock(wraps=at.execute_native_tool))
    monkeypatch.setattr(at.bridge_http, "get_active_token", lambda: "test-token")


def reply(*calls):
    return {"choices": [{"message": {
        "content": None if calls else "Réponse modèle.",
        "tool_calls": [
            {"id": f"tool-{i}", "function": {"name": name, "arguments": json.dumps(params)}}
            for i, (name, params) in enumerate(calls)
        ],
    }}]}


def fake_model(*answers):
    calls = []

    def chat(**kwargs):
        calls.append(copy.deepcopy(kwargs))
        return answers[len(calls) - 1]

    return chat, calls


def run(chat, **options):
    return at.run_tool_loop([{"role": "user", "content": "Projet"}], {},
                            chat_fn=chat, spatial_readonly=True, **options)


ASK = ("ask_user", {"question": "Quelle version ?", "options": ["Avant", "Après"]})
REFERENCE = {"id": "c0", "name": "Parcelles", "type": "vector",
             "geometryType": "Polygon", "featureCount": 5, "crs": "EPSG:2154"}


def test_only_read_tools_and_clarification_offered():
    chat, turns = fake_model(reply())
    assert run(chat)["status"] == "completed"
    functions = [tool["function"] for tool in turns[0]["tools"]]
    assert {fn["name"] for fn in functions} == {
        "getLayerReferences", "getLayersList", "getLayerFields",
        "getLayerDiagnostics", "getLayerStatistics", "ask_user",
    }
    assert all(fn["parameters"]["additionalProperties"] is False for fn in functions)
    assert "lecture seule" in turns[0]["messages"][0]["content"]
    assert "geocode" in {tool["function"]["name"] for tool in at.to_openai_tools()}


@pytest.mark.parametrize("name", [
    "setLayerVisibility", "zoomToLayer", "bufferLayer", "filterLayer", "weather",
    "geocode", "runScript", "addDataSource", "openLayers", "captureMapSnapshot", "wikipedia",
    "getLayersCatalog", "getLayerReferencesExtra", "getLayersList/fake", "unknown",
])
def test_unadvertised_calls_cannot_dispatch_even_in_automatic_mode(name):
    chat, _ = fake_model(reply((name, {})), reply())
    result = run(chat, auto_mode=True)
    assert result["status"] == "failed"
    if result["trace"]:
        assert result["trace"][0]["reason"] == "readonly_policy"
        assert result["trace"][0]["blocked"] is True
    at.execute_tool_call.assert_not_called()
    at.execute_native_tool.assert_not_called()
    at.http.client.HTTPConnection.assert_not_called()


@pytest.mark.parametrize("call", [
    ("getLayerReferences", {"path": "fake"}),
    ("getLayerFields", {"layerId": "c0", "extra": 1}),
    ("getLayerStatistics", {"layerId": "c0"}),
    ("getLayerStatistics", {"layerId": "c0", "field": None}),
    ("getLayerDiagnostics", {"layerId": []}),
    ("getLayerDiagnostics", {"layerId": ""}),
    ("ask_user", {**ASK[1], "project": "forbidden"}),
])
def test_strict_schema_required_pre_dispatch(call):
    chat, _ = fake_model(reply(call), reply())
    result = run(chat)
    assert result["trace"][0]["reason"] == "invalid_arguments"
    at.http.client.HTTPConnection.assert_not_called()
    at.execute_native_tool.assert_not_called()


def test_pause_preserves_strict_policy_and_prevents_replay():
    chat, calls = fake_model(reply(ASK), reply(("runScript", {"script": "1"})), reply())
    pause = run(chat)
    assert pause["status"] == "paused"
    sid = pause["session_id"]
    result = at.resume_tool_loop(sid, "Avant")
    assert result["status"] == "failed"
    assert result["trace"][-1]["reason"] == "readonly_policy"
    assert calls[0]["tools"] == calls[1]["tools"]
    at.execute_tool_call.assert_not_called()
    assert at.resume_tool_loop(sid, "Avant")["status"] == "failed"
    assert not at.discard_tool_session(sid)


def test_discard_releases_only_requested_session():
    one, _ = fake_model(reply(ASK), reply())
    two, _ = fake_model(reply(ASK), reply())
    a, b = run(one)["session_id"], run(two)["session_id"]
    assert at.discard_tool_session(a)
    assert not at.discard_tool_session(a)
    assert at.resume_tool_loop(a, "Avant")["status"] == "failed"
    assert at.resume_tool_loop(b, "Après")["status"] == "completed"


def test_minimal_results_only_even_with_verbose_bridge(monkeypatch):
    payload = {
        "getLayerReferences": [{**REFERENCE, "subsetString": "PRIVATE", "path": "/PRIVATE"}],
        "getLayersList": ["Parcelles"],
        "getLayerFields": ["vol"],
        "getLayerStatistics": {"count": 5, "sum": 120, "mean": 24, "min": 8, "max": 33, "example": "PRIVATE"},
        "getLayerDiagnostics": {
            "layerId": "c0", "layerType": "vector", "sampledFeatureCount": 4,
            "featureCount": 5, "uncheckedGeometryCount": 0, "emptyGeometryCount": 1,
            "invalidGeometryCount": 1, "isSampled": False, "subsetString": "PRIVATE",
            "warnings": ["PRIVATE"], "extent": {"x": "PRIVATE"},
            "fieldDiagnostics": [{"nullCount": 1, "name": "PRIVATE", "examples": ["PRIVATE"]}],
        },
    }
    monkeypatch.setattr(at, "_spatial_get", lambda name, *args: payload[name])
    chat, turns = fake_model(reply(
        ("getLayerReferences", {}), ("getLayersList", {}), ("getLayerFields", {"layerId": "c0"}),
        ("getLayerStatistics", {"layerId": "c0", "field": "vol"}),
        ("getLayerDiagnostics", {"layerId": "c0"}),
    ), reply())
    res = run(chat)
    assert res["status"] == "completed"
    assert "PRIVATE" not in json.dumps([turns, res])
    answers = {m["name"]: json.loads(m["content"])["result"] for m in turns[1]["messages"]
               if m["role"] == "tool"}
    assert answers["getLayerReferences"] == [REFERENCE]
    assert answers["getLayerStatistics"] == {"count": 5, "sum": 120, "mean": 24}
    diag = answers["getLayerDiagnostics"]
    assert diag["filtered"] and diag["isSampled"] and diag["fieldsWithGaps"] == 1


@pytest.mark.parametrize("response", [
    {"sum": 3, "mean": 3, "count": 1},
    {"sum": 3, "mean": 1, "count": 6},
    {"sum": "PRIVATE", "mean": 2, "count": 3},
    {"sum": float("inf"), "mean": 2, "count": 3},
])
def test_small_or_malformed_aggregates_not_forwarded(monkeypatch, response):
    monkeypatch.setattr(at, "_spatial_get", Mock(side_effect=[[REFERENCE], response]))
    chat, turns = fake_model(reply(("getLayerStatistics", {"layerId": "c0", "field": "vol"})), reply())
    assert run(chat)["status"] == "failed"
    assert "PRIVATE" not in json.dumps(turns)


@pytest.mark.parametrize("response", [
    [], [REFERENCE, REFERENCE], [{**REFERENCE, "type": "raster"}],
    [{**REFERENCE, "id": "unknown"}], [{**REFERENCE, "featureCount": 10001}],
])
def test_require_matching_id_and_bounded_size_for_statistics(monkeypatch, response):
    get = Mock(return_value=response)
    monkeypatch.setattr(at, "_spatial_get", get)
    chat, _ = fake_model(reply(("getLayerStatistics", {"layerId": "c0", "field": "vol"})), reply())
    assert run(chat)["status"] == "failed"
    get.assert_called_once_with("getLayerReferences", {}, at.DEFAULT_BRIDGE_URL)


@pytest.mark.parametrize("label", ["/PRIVATE/file", r"C:\PRIVATE\test", {"name": "PRIVATE"}, "PRIVATE\nline"])
def test_filtered_names(monkeypatch, label):
    monkeypatch.setattr(at, "_spatial_get", Mock(return_value=[label]))
    chat, turns = fake_model(reply(("getLayersList", {})), reply())
    assert run(chat)["status"] == "failed"
    assert "PRIVATE" not in json.dumps(turns)


@pytest.mark.parametrize("url", [
    "http://example.test:8157", "http://localhost:9000/private", "http://127.0.0.1:0",
    "http://127.0.0.1:8157@other.test", "https://127.0.0.1:8157",
])
def test_never_forward_local_credential_to_other_origins(url):
    chat, _ = fake_model(reply(("getLayersList", {})), reply())
    assert run(chat, bridge_url=url)["status"] == "failed"
    at.http.client.HTTPConnection.assert_not_called()


def test_local_get_url_encoded_no_proxy_and_no_redirect(monkeypatch):
    connection = Mock()
    transport = Mock(return_value=connection)
    monkeypatch.setattr(at.http.client, "HTTPConnection", transport)
    response = connection.getresponse.return_value
    response.status = 200
    response.read.return_value = b'{"ok":true,"result":"{\\"count\\":12}"}'
    value = at._spatial_get("getLayerStatistics", {"field": "A&B ?"}, "http://localhost:8123")
    assert value == {"count": 12}
    transport.assert_called_once_with("127.0.0.1", 8123, timeout=20)
    request = connection.request.call_args
    assert request.args == ("GET", "/api/qgis/getLayerStatistics?field=A%26B+%3F")
    headers = request.kwargs["headers"]
    assert headers["X-QGISIA-Token"] == "test-token"
    assert headers["Origin"] == "http://localhost:8123"
    response.status = 307
    with pytest.raises(ValueError):
        at._spatial_get("getLayersList", {}, "http://localhost:8123")
    assert connection.request.call_count == connection.close.call_count == 2


def test_gemini_preserves_only_thought_signature_on_resume():
    turn = reply(ASK)
    signature = "YWJjZA=="
    turn["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {
        "google": {"thought_signature": signature, "other": "PRIVATE"}, "ignored": "PRIVATE",
    }
    chat, calls = fake_model(turn, reply())
    pause = run(chat, model="gemini/demo")
    assert at.resume_tool_loop(pause["session_id"], "Avant")["status"] == "completed"
    assert signature in json.dumps(calls[-1]["messages"])
    assert "PRIVATE" not in json.dumps(calls[-1]["messages"])
    assert signature not in json.dumps(pause)


@pytest.mark.parametrize(
    "sig", ["", ["bad"], 20, "a b", "a" * 131073], ids=["empty", "list", "number", "space", "oversize"]
)
def test_invalid_gemini_signature_prevents_calls(sig):
    turn = reply(ASK)
    turn["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {
        "google": {"thought_signature": sig},
    }
    chat, _ = fake_model(turn)
    assert run(chat, model="gemini/demo")["reason"] == "invalid_tool_batch"
    at.execute_native_tool.assert_not_called()
