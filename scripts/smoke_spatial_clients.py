"""Cross-client acceptance test for the installed GSIE Spatial plugin.

Run with a standalone GUI-capable PyQGIS interpreter and Processing on
PYTHONPATH. Set GSIE_BROWSER_PYTHON to a Python with playwright installed
(default: python on PATH), GSIE_CHROMIUM to the Chromium executable. Both
clients use one ephemeral loopback bridge; no accounts or model keys are needed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

CATALOG = "Liste les couches"
COMPARE = "Compare Parcelles 2025 et Parcelles 2026"
AUDIT = "Contrôle Parcelles 2026"
REPORT = "Prépare le bilan de livraison de Parcelles 2025 vers Parcelles 2026 par ref"


def browser_client(port):
    """Run in the Playwright interpreter. No PyQGIS or private bridge access."""
    from playwright.sync_api import expect, sync_playwright

    origin = f"http://127.0.0.1:{port}"
    issues = []

    def restrict(route):
        parts = urlsplit(route.request.url)
        if parts.scheme == "http" and parts.hostname == "127.0.0.1" and parts.port == port:
            return route.continue_()
        issues.append("Off-origin request")
        route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            executable_path=os.environ.get("GSIE_CHROMIUM") or shutil.which("chromium"),
        )
        context = browser.new_context(service_workers="block")
        context.route("**/*", restrict)
        page = context.new_page()
        page.set_default_timeout(12000)
        page.on("pageerror", lambda e: issues.append(e.name))
        page.on("console", lambda m: issues.append(m.type) if m.type == "error" else None)
        page.on("response", lambda r: issues.append(f"HTTP {r.status}") if r.status >= 400 else None)
        expect.set_options(timeout=12000)
        response = page.goto(origin + "/spatial/index.html?view=aurore")
        assert response.ok
        prompt = page.locator("#prompt")
        send = page.locator("#send")
        transcript = page.locator("#conversation")
        expect(page.locator("#where")).to_contain_text("Synchronisé")
        # Switch immediately: force transmission of an uncommitted draft.
        prompt.fill(CATALOG)
        page.locator('button[data-view="atlas"]').click()
        print("GSIE:switched", flush=True)
        expect(transcript).to_contain_text("2 couches dans le projet")
        expect(transcript).to_contain_text("Parcelles 2025")
        expect(prompt).to_have_value("")

        prompt.fill(COMPARE)
        send.click()
        expect(page.locator("button[data-option]").filter(has_text=re.compile("^ref$"))).to_be_visible()
        print("GSIE:choose", flush=True)
        expect(transcript).to_contain_text("Ajouts : 1")
        print("GSIE:back", flush=True)
        expect(prompt).to_have_value(AUDIT)
        send.click()
        expect(transcript).to_contain_text("Entités contrôlées")
        prompt.fill(REPORT)
        send.click()
        expect(transcript).to_contain_text("Nouvelle version.")
        with page.expect_download() as downloaded:
            page.locator("button[data-report]").click()
        report = downloaded.value
        assert report.suggested_filename.endswith(".md")
        assert "Bilan de livraison" in report.path().read_text(encoding="utf-8")
        report.delete()
        # Reload the page. A client-only history would disappear here.
        page.reload()
        expect(transcript).to_contain_text(CATALOG)
        expect(transcript).to_contain_text("Nouvelle version.")
        expect(transcript).to_contain_text(AUDIT)
        assert not issues, issues
        print("GSIE:chromium=" + browser.version, flush=True)
        context.close()
        browser.close()


def main():
    os.environ.update(GEOAI_DISABLE_BROWSER_LAUNCH="1", QGIS_PLUGIN_SHOW_DOCK_ON_STARTUP="0", QGISIA_PORT="0")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer, Qgis
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtTest import QTest
    from qgis.PyQt.QtWidgets import QMainWindow, QMenu

    if QgsApplication.instance() is not None:
        raise RuntimeError("Run as a standalone script, never in the QGIS console.")
    app = QgsApplication([], True)
    app.initQgis()
    from QGISIA2 import geoai_assistant as ga
    from QGISIA2.spatial_native import SpatialNativePanel

    ga.QWebEngineView = None  # Test the fallback path even on WebEngine installations.
    project = QgsProject.instance()
    assert not project.mapLayers()
    for year, keys in [(2025, [1, 2, 3]), (2026, [4, 1, 2])]:
        layer = QgsVectorLayer("Polygon?crs=EPSG:2154&field=ref:integer&field=essence:string",
                               f"Parcelles {year}", "memory")
        rows = []
        for key in keys:
            f = QgsFeature(layer.fields())
            x = 450000 + 160 * key
            right = x + (90 if (key == 1 and year == 2025) else 120)
            polygon = (f"POLYGON (({x} 6610000, {right} 6610000, {right} 6610120, "
                       f"{x} 6610120, {x} 6610000))")
            f.setGeometry(QgsGeometry.fromWkt(polygon))
            f.setAttributes([key, "Hêtre" if (key == 2 and year == 2026) else "Chêne"])
            rows.append(f)
        assert layer.isValid() and layer.dataProvider().addFeatures(rows)[0]
        project.addMapLayer(layer)

    window = QMainWindow()
    window.resize(1152, 830)
    menu = QMenu(window)
    iface = SimpleNamespace(
        mainWindow=lambda: window, addDockWidget=window.addDockWidget, removeDockWidget=window.removeDockWidget,
        messageBar=lambda: SimpleNamespace(pushMessage=lambda *a, **kw: print("Notice:", a[:2])),
        addToolBarIcon=lambda a: None, removeToolBarIcon=lambda a: None, pluginMenu=lambda: menu,
    )
    window.show()
    controller = ga.GeoAIAssistant(iface)
    controller.initGui()
    child = None
    signals = queue.Queue()
    diagnostics = []

    def pump():
        with child.stdout as output:
            for line in output:
                if line.startswith("GSIE:"):
                    signals.put(line.strip().split(":", 1)[1])
                else:
                    diagnostics.append(line.rstrip())
        signals.put("exit")

    def wait(fn, phase):
        deadline = time.monotonic() + 22
        while not fn():
            app.processEvents()
            if time.monotonic() > deadline or (child.poll() is not None and child.returncode):
                raise RuntimeError(phase + "\n" + "\n".join(diagnostics[-18:]))
            time.sleep(.003)

    def signal():
        wait(lambda: not signals.empty(), "Browser readiness")
        marker = signals.get_nowait()
        if marker == "exit":
            raise RuntimeError("Browser exited early\n" + "\n".join(diagnostics[-18:]))
        return marker

    try:
        port = controller._ensure_asset_server()
        python = os.environ.get("GSIE_BROWSER_PYTHON") or shutil.which("python") or sys.executable
        env = os.environ.copy()
        env.pop("PYTHONPATH", None)
        child = subprocess.Popen(
            [python, str(Path(__file__).resolve()), "--browser", str(port)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        threading.Thread(target=pump, daemon=True).start()
        assert signal() == "switched"
        wait(lambda: controller.dock is not None and controller.dock.isVisible(), "Opening Atlas")
        panel = controller.view
        assert isinstance(panel, SpatialNativePanel)
        wait(lambda: panel.editor.toPlainText() == CATALOG and panel.send_button.isEnabled(),
             "Aurore draft in Atlas")
        conversation = panel.active
        QTest.keyClick(panel.editor, Qt.Key.Key_Return)
        assert signal() == "choose"
        wait(lambda: panel.options.findText("ref") >= 0 and panel.choice.isEnabled(), "Choice in Atlas")
        panel.options.setCurrentIndex(panel.options.findText("ref"))
        panel.choice.click()
        assert signal() == "back"
        wait(lambda: "Ajouts : 1" in panel.log.toPlainText() and panel.browser_button.isEnabled(),
             "Comparison result in Atlas")
        panel.editor.setPlainText(AUDIT)
        panel.browser_button.click()
        wait(lambda: controller.external_ui_url, "Opening Aurore")
        assert controller.external_ui_url == f"http://127.0.0.1:{port}/spatial/index.html?view=aurore"
        marker = signal()
        assert marker.startswith("chromium=")
        wait(lambda: child.poll() is not None, "Closing browser")
        assert child.returncode == 0, diagnostics[-18:]
        wait(lambda: "Nouvelle version." in panel.log.toPlainText(), "Final result in Atlas")
        state = controller.asset_server.spatial.state()
        assert panel.active == state["active"] == conversation and len(state["conversations"]) == 1
        turns = state["conversations"][0]["turns"]
        assert [x["query"] for x in turns] == [CATALOG, COMPARE, "ref", AUDIT, REPORT]
        assert all(t["result"]["model_calls"] == 0 for t in turns)
        assert turns[1]["result"]["paused"]
        assert turns[2]["result"]["evidence"]["counts"] == {
            "added": 1, "removed": 1, "geometry_only": 1, "properties_only": 1,
            "geometry_and_properties": 0, "before": 3, "after": 3, "unchanged": 0,
        }
        assert turns[3]["result"]["evidence"]["inspected"] == 3
        assert "Bilan de livraison" in turns[4]["result"]["report_markdown"]
        assert turns[4]["result"]["status"] == "review"
        assert len(project.mapLayers()) == 2
        print(json.dumps({"qgis": Qgis.QGIS_VERSION, "chromium": marker.split("=")[1], "atlas": "native",
                          "turns": len(turns), "model_calls": 0, "checks": ["draft_both_ways", "dock",
                          "inventory", "clarification", "compare", "audit", "delivery", "download", "reload"]}))
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        controller.unload()
        window.close()
        project.clear()
        app.processEvents()
        app.exitQgis()


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--browser":
        browser_client(int(sys.argv[2]))
    else:
        main()
