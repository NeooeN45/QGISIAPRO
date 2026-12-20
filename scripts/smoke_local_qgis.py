"""Run only in a fresh, standalone PyQGIS interpreter. No model or live data."""
from __future__ import annotations

import concurrent.futures
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import urllib.request
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer, Qgis
    if QgsApplication.instance() is not None:
        raise RuntimeError("Run as a standalone script, never in the QGIS console.")
    app = QgsApplication([], False)
    app.initQgis()
    from QGISIA2 import geoai_assistant as ga
    from QGISIA2.bridge_http import local_client_headers
    project = QgsProject.instance()
    assert not project.mapLayers()

    def layer(name, records, crs="EPSG:2154"):
        source = QgsVectorLayer(f"Point?crs={crs}&field=ref:integer&field=code:string", name, "memory")
        rows = []
        for key, x, value in records:
            feature = QgsFeature(source.fields())
            if x is not None:
                feature.setGeometry(QgsGeometry.fromWkt(f"POINT ({420000 + x} 6550000)"))
            feature.setAttributes([key, value])
            rows.append(feature)
        assert source.dataProvider().addFeatures(rows)[0]
        project.addMapLayer(source)
        return source

    before = layer("Parcelles 2025", [(i, i, "value-not-for-report") for i in range(1, 6)])
    after = layer("Parcelles 2026", [(1, 1, "value-not-for-report"), (2, 8, "value-not-for-report"),
                                   (3, 3, "new"), (4, 9, "new"), (6, 6, "new")])
    ll = layer("GPS", [(1, 1, "test")], "EPSG:4326")
    layer("Doublons", [(1, 1, "a"), (1, 2, "b")])
    layer("Incomplet", [(1, None, None)])
    layer("Sans clé", [(None, 1, "a")])
    layer("Extrait", [(i, i, "test") for i in range(1501)])
    layer("Homonyme", [(1, 1, "a")])
    layer("Homonyme", [(2, 2, "b")])
    initial = set(project.mapLayers())
    bridge = ga.QgisBridge(None)
    executor = ga.MainThreadExecutor()

    with tempfile.TemporaryDirectory() as tmp, concurrent.futures.ThreadPoolExecutor(1) as pool:
        server = ga.ThreadedAssetServer(tmp, bridge, executor)
        origin = f"http://127.0.0.1:{server.start()}"
        calls = []

        def post(body, path="/api/llm/agent"):
            req = urllib.request.Request(origin + path, json.dumps(body).encode(), local_client_headers(origin))
            request = pool.submit(urllib.request.build_opener(urllib.request.ProxyHandler({})).open, req, timeout=15)
            deadline = time.monotonic() + 20
            while not request.done():
                app.processEvents()
                if time.monotonic() >= deadline:
                    raise TimeoutError("local server")
                time.sleep(0.001)
            with request.result() as response:
                raw = response.read().decode()
            assert "value-not-for-report" not in raw
            if body.get("stream"):
                assert raw.endswith("data: [DONE]\n\n")
                events = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: {")]
                assert events[-1]["type"] == "final"
                return events[-1]
            return json.loads(raw)["result"]

        def ask(text, **kw):
            result = post({"query": text, "local_only": True, **kw})
            assert result["model_calls"] == 0
            calls.append([text, result["status"]])
            return result

        try:
            with patch.object(ga, "_stored_api_keys", side_effect=AssertionError("unexpected credential lookup")):
                assert ask("Liste les couches", stream=True)["evidence"]["count"] == len(initial)
                assert ask("Contrôle la couche Incomplet")["evidence"]["empty"] == 1
                audit = ask("Contrôle Extrait")
                assert audit["status"] == "review" and audit["evidence"]["inspected"] == 1500
                result = ask("Prépare le bilan de livraison de Parcelles 2025 vers Parcelles 2026 par ref")
                assert result["status"] == "review", result
                counts = result["evidence"]["counts"]
                assert counts == {"before": 5, "after": 5, "added": 1, "removed": 1, "unchanged": 1,
                                  "geometry_only": 1, "properties_only": 1, "geometry_and_properties": 1}
                assert result["evidence"]["audit"]["inspected"] == 5
                ask_key = ask("Compare Parcelles 2025 et Parcelles 2026", stream=True)
                assert ask_key["paused"] and "ref" in ask_key["options"]
                choice = post({"selected_option": "ref", "session_id": ask_key["session_id"]}, "/api/llm/agent/respond")
                assert choice["evidence"]["counts"] == counts
                assert ask("Compare Parcelles 2025 et Doublons par ref")["reason"] == "duplicate_key"
                assert ask("Compare Parcelles 2025 et Sans clé par ref")["reason"] == "empty_key"
                assert ask("Compare Parcelles 2025 et GPS par ref")["reason"] == "crs_mismatch"
                assert ask("Crée un tampon de 25 m autour de GPS")["reason"] == "NON_METRIC_CRS"
                assert ask("Crée un tampon de 25 m autour de Homonyme")["paused"]
                assert ask("Explique le fonctionnement du GPS")["status"] == "needs_input"
                assert set(project.mapLayers()) == initial
                result = ask("Crée une zone tampon de 0,025 km autour de Parcelles 2026")
                assert result["status"] == "completed", result
                buff = project.mapLayer(result["evidence"]["layer_id"])
                assert buff.featureCount() == 5 and buff.crs() == after.crs()
                assert set(project.mapLayers()) == initial | {buff.id()}
                assert all(math.isclose(f.geometry().area(), math.pi*25**2, rel_tol=0.005)
                           for f in buff.getFeatures())
                assert all(x.featureCount() == n for x, n in [(before, 5), (after, 5), (ll, 1)])
                assert next(after.getFeatures()).geometry().asWkt().startswith("Point")
                assert post({"beforeId": before.id(), "afterId": after.id(), "key": "ref"},
                            "/api/qgis/compareLayerVersions")["counts"] == counts
                assert all("subsetString" not in x for x in post({}, "/api/qgis/getLayerReferences"))
                print(json.dumps({"qgis": Qgis.QGIS_VERSION, "counts": counts, "calls": calls,
                                  "buffer_features": buff.featureCount(), "model_calls": 0}, ensure_ascii=False))
        finally:
            server.stop()
            project.clear()
    app.exitQgis()


if __name__ == "__main__":
    main()
