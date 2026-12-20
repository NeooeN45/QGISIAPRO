"""Measure the local assistant on synthetic in-memory QGIS polygons, no model."""
import json
import os
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def main():
    from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer, Qgis
    if QgsApplication.instance() is not None:
        raise RuntimeError("Run as a standalone script, never in the QGIS console.")
    app = QgsApplication([], False)
    app.initQgis()
    from QGISIA2.geoai_assistant import QgisBridge
    from QGISIA2.local_assistant import LocalAssistant, plan_request
    project = QgsProject.instance()
    assert not project.mapLayers()
    bridge = QgisBridge(None)
    agent = LocalAssistant(lambda cmd, *args: getattr(bridge, cmd)(*args))
    plan = plan_request("Prépare le bilan de livraison de Avant vers Après par ref")
    for size in (100, 1000, 10000, 10001):
        for name in ("Avant", "Après"):
            layer = QgsVectorLayer("Polygon?crs=EPSG:2154&field=ref:integer&field=code:string", name, "memory")
            batch = []
            for n in range(size):
                x, y = 450000 + (n % 100) * 50, 6600000 + (n // 100) * 50
                f = QgsFeature(layer.fields())
                f.setGeometry(QgsGeometry.fromWkt(
                    f"POLYGON (({x} {y},{x+40} {y},{x+40} {y+40},{x} {y+40},{x} {y}))"))
                f.setAttributes([n, "changed" if name == "Après" and n % 10 == 0 else "original"])
                batch.append(f)
            assert layer.dataProvider().addFeatures(batch)[0]
            project.addMapLayer(layer)
        times = []
        for _ in range(5):
            start = time.perf_counter()
            result = agent.run(plan)
            times.append(round(1000 * (time.perf_counter() - start), 2))
            if size > 10000:
                assert result["status"] == "failed" and result["reason"] == "feature_limit", result
            else:
                assert result["evidence"]["counts"]["properties_only"] == size // 10
                assert result["evidence"]["counts"]["unchanged"] == size - size // 10
                assert result["status"] == ("review" if size > 1500 else "completed")
        print(json.dumps({"qgis": Qgis.QGIS_VERSION, "per_layer": size, "samples_ms": times,
                          "median_ms": statistics.median(times), "status": result["status"]}), flush=True)
        project.clear()
    app.exitQgis()


if __name__ == "__main__":
    main()
