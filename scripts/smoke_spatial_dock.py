"""Standalone integration check for the real Atlas dock and an Aurore HTTP peer.

Run only in an empty standalone PyQGIS interpreter with the processing plugin.
Uses Qt offscreen. The browser-launch hook is disabled, HTTP is real loopback.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
import urllib.request
from uuid import uuid4


def main():
    os.environ["GEOAI_DISABLE_BROWSER_LAUNCH"] = "1"
    os.environ["QGIS_PLUGIN_SHOW_DOCK_ON_STARTUP"] = "0"
    os.environ["QGISIA_PORT"] = "0"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry, Qgis
    from qgis.PyQt.QtWidgets import QMainWindow, QMenu

    if QgsApplication.instance() is not None:
        raise RuntimeError("Run as a standalone script, never in the QGIS console.")
    app = QgsApplication([], True)
    app.initQgis()
    from QGISIA2 import geoai_assistant as ga, bridge_http
    from QGISIA2.spatial_native import SpatialNativePanel

    ga.QWebEngineView = None  # exercise the native path even on WebEngine installations
    project = QgsProject.instance()
    assert not project.mapLayers()
    for year in (2025, 2026):
        layer = QgsVectorLayer("Point?crs=EPSG:2154&field=ref:integer", f"Parcelles {year}", "memory")
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromWkt(f"POINT (450000 {6610000 + year})"))
        f.setAttributes([1])
        assert layer.dataProvider().addFeatures([f])[0]
        project.addMapLayer(layer)

    window = QMainWindow()
    window.resize(980, 740)
    menu = QMenu(window)
    iface = SimpleNamespace(
        mainWindow=lambda: window, addDockWidget=window.addDockWidget, removeDockWidget=window.removeDockWidget,
        messageBar=lambda: SimpleNamespace(pushMessage=lambda *a, **kw: print("Notice:", a[:2])),
        addToolBarIcon=lambda a: None, removeToolBarIcon=lambda a: None,
        pluginMenu=lambda: menu,
    )
    window.show()
    controller = ga.GeoAIAssistant(iface)
    controller.initGui()
    controller.run()
    panel = controller.view
    assert isinstance(panel, SpatialNativePanel)
    server = controller.asset_server
    origin = f"http://127.0.0.1:{server.port}"
    browser = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def wait(check, where):
        deadline = time.monotonic() + 8
        while not check():
            app.processEvents()
            if time.monotonic() > deadline:
                raise TimeoutError(where + " · " + panel.alert.text())
            time.sleep(.002)

    with ThreadPoolExecutor(1) as pool:
        def http(path, data=None):
            request = urllib.request.Request(origin + "/api/spatial/" + path,
                                             json.dumps(data).encode() if data else None, headers)
            pending = pool.submit(browser.open, request, timeout=7)
            wait(pending.done, path)
            with pending.result() as response:
                return json.load(response)

        def completed():
            state = http("state")
            return state["conversations"][0]["turns"][-1]["result"]

        try:
            wait(lambda: panel.version is not None, "Atlas initialisation")
            query = "Compare Parcelles 2025 et Parcelles 2026"
            panel.editor.setPlainText(query)
            panel.browser_button.click()
            wait(lambda: controller.external_ui_url and panel._writer is None, "handoff to Aurore")
            url = controller.external_ui_url
            assert url == origin + "/spatial/index.html?view=aurore"
            with browser.open(url, timeout=5) as response:
                raw = response.read().decode()
                assert response.headers["Cache-Control"] == "no-store"
            token = re.search('<meta name="qgisia-bridge-token" content="([^"]+)">', raw)
            assert token and token.group(1) == server.token
            headers = bridge_http.local_client_headers(origin, token.group(1))
            controller.dock.close()
            state = http("state")
            assert state["conversations"][0]["draft"] == query
            cid = state["active"]
            http("session", dict(action="start", request_id=uuid4().hex, version=state["version"], id=cid, query=query))
            wait(completed, "Aurore question")
            assert "ref" in completed()["options"]
            assert http("switch", {"view": "atlas"})["ok"]
            assert controller.asset_server is server and controller.view is panel and controller.dock.isVisible()
            wait(lambda: panel.options.findText("ref") >= 0, "Atlas options")
            panel.options.setCurrentIndex(panel.options.findText("ref"))
            panel.choice.click()
            wait(lambda: len(http("state")["conversations"][0]["turns"]) == 2, "Atlas response")
            wait(completed, "QGIS comparison")
            result = completed()
            assert result["evidence"]["counts"]["geometry_only"] == 1
            assert result["model_calls"] == 0
            wait(lambda: "géométrie seule" in panel.log.toPlainText(), "Atlas report")

            panel.editor.setPlainText("Crée un tampon de 25 m autour de Parcelles 2026")
            panel.send_button.click()
            wait(lambda: len(http("state")["conversations"][0]["turns"]) == 3, "Atlas request")
            wait(completed, "QGIS buffer")
            result = completed()
            assert result["status"] == "completed" and result["evidence"]["distance_m"] == 25
            assert len(project.mapLayers()) == 3 and result["model_calls"] == 0
            last_version = http("state")["version"]
            wait(lambda: panel.version == last_version and not panel._running, "Atlas final result")
            project.clear()
            state = http("state")
            assert state["active"] is None and not state["conversations"]
            wait(lambda: panel.version == state["version"] and panel.active is None, "Atlas reset")
            assert not panel.editor.toPlainText() and query not in panel.log.toPlainText()
            assert not any(panel.history.itemData(i) for i in range(panel.history.count()))
            print(json.dumps({"qgis": Qgis.QGIS_VERSION, "atlas": "native", "aurore": "HTTP peer",
                              "checks": ["draft", "open", "ask", "return", "choose", "compare",
                                         "buffer_25m", "reset"], "model_calls": 0}))
        finally:
            controller.unload()
            window.close()
            app.processEvents()
            app.exitQgis()


if __name__ == "__main__":
    main()
