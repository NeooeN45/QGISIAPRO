"""Contract tests for the entry point shared by the browser and the desktop."""
import json
from unittest.mock import Mock

import pytest

from QGISIA2.local_assistant import LocalAssistant, plan_request


def vector(name="Routes", uid="A", count=3):
    return {"type": "vector", "id": uid, "name": name, "featureCount": count, "crs": "EPSG:2154"}


def diagnostic(**kwargs):
    return dict({"layerId": "A", "layerType": "vector", "featureCount": 3,
                 "sampledFeatureCount": 3, "isSampled": False, "crs": "EPSG:2154",
                 "invalidGeometryCount": 0, "emptyGeometryCount": 0,
                 "uncheckedGeometryCount": 0, "fieldDiagnostics": [], "subsetString": ""}, **kwargs)


def compare():
    return {"ok": True, "status": "completed", "review_reasons": [],
            "counts": {"before": 2, "after": 3, "added": 1, "removed": 0, "geometry_only": 1,
                       "properties_only": 0, "geometry_and_properties": 1, "unchanged": 0},
            "schema": {"added": 0, "removed": 0, "type_changed": 0, "compared": 1}}


@pytest.mark.parametrize("text,metres", [
    ("Crée un tampon de 25 m autour de Routes", 25),
    ("Crée une zone tampon de 0,5 km autour des Routes", 500),
    ("Create a 1.5 km buffer around Roads", 1500),
    ("Buffer 80 m", 80),
    ("Crée un tampon de 10 m sur la couche Parcelles 2026", 10),
])
def test_local_metric(text, metres):
    assert plan_request(text)["distance"] == metres


@pytest.mark.parametrize("text", ["Ne crée pas de tampon de 50 m", "Crée un tampon de -2 m",
                                 "Crée un tampon de 12 pieds", "Buffer 500 m et exporte en PDF",
                                 "Create a 100 m buffer around X then save it", "Buffer 30 or 60 m",
                                 "Comment créer un tampon de 10 m ?", "Crée un tampon de 0 m", "x" * 2000])
def test_no_local_write(text):
    plan = plan_request(text)
    assert plan is None or plan["action"].startswith("clarify")


def test_two_similar_names_never_match_silently():
    bridge = Mock(return_value=[vector(), vector("Routes", "B")])
    assistant = LocalAssistant(bridge)
    paused = assistant.run(plan_request("Crée un tampon de 10 m autour de Routes"))
    assert paused["paused"] and len(paused["options"]) == 2
    assert "error" in assistant.resume(paused["session_id"], "nouveau")
    assert bridge.call_count == 1
    bridge.return_value = [vector("Routes", "third")]
    choice = paused["options"][0]
    assert assistant.resume(paused["session_id"], choice)["status"] == "failed"
    assert "error" in assistant.resume(paused["session_id"], choice)
    assert bridge.call_count == 2


def test_storage_bounded_and_expires(monkeypatch):
    agent = LocalAssistant(Mock(return_value=[vector(), vector("Routes", "B")]))
    for _ in range(35):
        paused = agent.run(plan_request("Contrôle Routes"))
    assert len(agent.pending) == 32
    monkeypatch.setattr("QGISIA2.local_assistant.time.monotonic", lambda: 10**15)
    assert "error" in agent.resume(paused["session_id"], paused["options"][0])


@pytest.mark.parametrize("changes", [
    {"isSampled": True}, {"featureCount": -1}, {"featureCount": 20},
    {"invalidGeometryCount": 1}, {"emptyGeometryCount": 1}, {"uncheckedGeometryCount": 1},
    {"fieldDiagnostics": [{"nullCount": 1}]}, {"subsetString": "PRIVATE"},
    {"featureCount": 0, "sampledFeatureCount": 0}, {"crs": ""},
])
def test_audit_no_false_success(changes):
    agent = LocalAssistant(Mock(side_effect=[[vector()], diagnostic(**changes)]))
    r = agent.run(plan_request("Contrôle les Routes avant livraison"))
    assert r["status"] == "review"
    assert "PRIVATE" not in json.dumps(r)


def test_wrong_layer_rejected():
    agent = LocalAssistant(Mock(side_effect=[[vector()], diagnostic(layerId="B")]))
    assert agent.run(plan_request("Contrôle Routes"))["status"] == "failed"


def test_list_bound():
    r = LocalAssistant(Mock(return_value=[vector(uid=str(i)) for i in range(51)])).run(plan_request("Liste les couches"))
    assert r["evidence"] == {"count": 51, "truncated": True}


def test_select_key_rechecks_catalog():
    catalog = [vector("Avant", "B", 2), vector("Après", "A")]
    bridge = Mock(side_effect=[catalog, ["ref", "old"], ["ref", "new"], catalog, compare()])
    local = LocalAssistant(bridge)
    q = local.run(plan_request("Compare Avant et Après"))
    assert q["options"] == ["ref"]
    r = local.resume(q["session_id"], "ref")
    assert r["status"] == "completed" and r["model_calls"] == 0
    bridge.assert_called_with("compareLayerVersions", "B", "A", "ref")


def test_numbers_checked_before_delivery():
    report = compare()
    report["counts"]["added"] = 4
    local = LocalAssistant(Mock(side_effect=[[vector(), vector("Après", "B")], report]))
    assert local.run(plan_request("Compare Routes et Après par id"))["status"] == "failed"


def test_delivery_aggregates_only():
    bridge = Mock(side_effect=[[vector("Secret 1", "B", 2), vector("Secret 2")],
                               compare(), diagnostic(fieldDiagnostics=[{"name": "Secret", "nullCount": 1}])])
    r = LocalAssistant(bridge).run(plan_request("Prépare le bilan de livraison de Secret 1 vers Secret 2 par Secret"))
    assert r["status"] == "review" and "obligatoires" in r["report_markdown"]
    assert "Secret" not in json.dumps(r)


def test_changed_during_delivery():
    bridge = Mock(side_effect=[[vector("Avant", "B", 2), vector("Après")], compare(), diagnostic(featureCount=4)])
    r = LocalAssistant(bridge).run(plan_request("Prépare le bilan de livraison de Avant vers Après par ref"))
    assert r["reason"] == "layer_changed" and "report_markdown" not in r


@pytest.mark.parametrize("output,expected", [
    ([vector(uid="new")], "completed"), ([], "review"), ([vector(uid="new", count=0)], "review"),
    ([vector(uid="A")], "review"),
])
def test_verified_buffer(output, expected):
    ack = {"ok": True, "layer_id": "new", "features": 3, "distance_m": 25,
           "crs": "EPSG:2154", "input_features": 3}
    bridge = Mock(side_effect=[[vector()], ack, output])
    r = LocalAssistant(bridge).run(plan_request("Crée un tampon de 25 m autour de Routes"))
    assert r["status"] == expected
    assert bridge.call_count == 3


def test_timeout_never_replayed():
    bridge = Mock(side_effect=[[vector()], TimeoutError()])
    r = LocalAssistant(bridge).run(plan_request("Crée un tampon de 25 m autour de Routes"))
    assert r["reason"] == "timeout" and bridge.call_count == 2


def test_package_uses_one_bridge_state():
    from QGISIA2 import agent_tools, bridge_http, mcp_server
    assert agent_tools.dispatch_tool_call is mcp_server.dispatch_tool_call
    assert mcp_server.bridge_http is bridge_http


def test_polite_local_command():
    plan = plan_request("Peux-tu créer une zone tampon de 0,25 km autour de Routes ?")
    assert plan == {"action": "buffer", "target": "Routes", "distance": 250}
