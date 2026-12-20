"""Integration tests with real Qt widgets and a disposable QGIS project.

Run from a fresh interpreter, never in the QGIS console:
QT_QPA_PLATFORM=offscreen GSIE_REAL_QGIS_TEST=1 python tests/test_spatial_dock.py
Requires PyQGIS and the QGIS processing plugin in PYTHONPATH. No desktop browser
or remote service is launched. The WebEngine and native child widgets are
stand-ins to exercise the controller independently of optional dependencies.
"""

from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("GSIE_REAL_QGIS_TEST") == "1", "requires standalone PyQGIS")
class SpatialDockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from qgis.core import QgsApplication, QgsProject
        from qgis.PyQt.QtWidgets import QMainWindow, QMenu, QWidget

        if QgsApplication.instance() is not None:
            raise unittest.SkipTest("fresh standalone QGIS interpreter required")
        cls.app = QgsApplication([], True)
        cls.app.initQgis()
        cls.project = QgsProject.instance()
        cls.MainWindow = QMainWindow
        cls.Menu = QMenu
        cls.Widget = QWidget
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from QGISIA2 import geoai_assistant as ga
        cls.ga = ga

    @classmethod
    def tearDownClass(cls):
        cls.app.processEvents()
        cls.app.exitQgis()

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {
            "QGIS_PLUGIN_SHOW_DOCK_ON_STARTUP": "0",
            "GEOAI_DISABLE_BROWSER_LAUNCH": "0",
        }))
        self.window = self.MainWindow()
        self.menu = self.Menu(self.window)
        self.bar = Mock()
        self.iface = SimpleNamespace(
            mainWindow=lambda: self.window,
            addDockWidget=self.window.addDockWidget,
            removeDockWidget=self.window.removeDockWidget,
            messageBar=lambda: self.bar,
            pluginMenu=lambda: self.menu,
            addToolBarIcon=Mock(),
            removeToolBarIcon=Mock(),
            removePluginMenu=Mock(),
        )

        class Native(self.Widget):
            def __init__(self, server, parent):
                super().__init__(parent)
                self.server = server
                self.shutdown = Mock()

        stack.enter_context(patch.dict(sys.modules, {"QGISIA2.spatial_native": SimpleNamespace(
            SpatialNativePanel=Native
        )}))
        stack.enter_context(patch.object(self.ga, "QWebEngineView", None))
        self.desktop = stack.enter_context(patch.object(self.ga, "QDesktopServices"))
        self.desktop.openUrl.return_value = True
        self.server = SimpleNamespace(start=Mock(return_value=57217), stop=Mock(),
                                      spatial=SimpleNamespace(reset=Mock()))
        self.make_server = stack.enter_context(patch.object(self.ga, "ThreadedAssetServer", return_value=self.server))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        (root / "icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><circle cx="4" cy="4" r="3"/></svg>',
            encoding="utf-8",
        )
        for folder in ("web", "spatial"):
            (root / folder).mkdir()
            (root / folder / "index.html").write_text("<html></html>", encoding="utf-8")
        self.controller = self.ga.GeoAIAssistant(self.iface)
        self.controller.plugin_dir = str(root)
        self.controller.initGui()

    def tearDown(self):
        self.controller.unload()
        self.window.close()
        self.app.processEvents()

    def test_round_trip_reuses_the_server_and_dock(self):
        c = self.controller
        c.run()
        self.assertIsNotNone(c.dock)
        self.assertIs(c.view.server, self.server)
        self.desktop.openUrl.assert_not_called()
        original = c.dock
        c.dock.close()
        self.assertTrue(c.dock.isHidden())
        self.assertEqual(self.server.spatial_switch("aurore"), {"ok": True, "view": "aurore", "engine": "browser"})
        self.assertEqual(self.desktop.openUrl.call_args.args[0].toString(),
                         "http://127.0.0.1:57217/spatial/index.html?view=aurore")
        self.assertTrue(self.server.spatial_switch("settings")["ok"])
        self.assertTrue(c.external_ui_url.endswith("?view=aurore#settings"))
        self.assertEqual(self.server.spatial_switch("atlas")["engine"], "native")
        self.assertIs(c.dock, original)
        self.assertFalse(c.dock.isHidden())
        self.make_server.assert_called_once()
        self.assertEqual(self.server.spatial.reset.call_count, 0)
        self.project.clear()
        self.server.spatial.reset.assert_called_once()
        panel = c.view
        c.unload()
        panel.shutdown.assert_called_once()
        self.server.stop.assert_called_once()
        self.assertIsNone(self.server.spatial_switch)
        self.project.clear()
        self.server.spatial.reset.assert_called_once()
        self.assertFalse(c.switch_spatial("atlas")["ok"])

    def test_webengine_uses_atlas_and_falls_back_on_failed_load(self):
        from qgis.PyQt.QtCore import pyqtSignal

        class Web(self.Widget):
            loadFinished = pyqtSignal(bool)

            def setUrl(self, url):
                self.loaded = url.toString()

            def stop(self):
                pass

        c = self.controller
        with patch.object(self.ga, "QWebEngineView", Web):
            self.assertEqual(c.switch_spatial("atlas")["engine"], "webengine")
        self.assertEqual(c.view.loaded, "http://127.0.0.1:57217/spatial/index.html?view=atlas")
        original = c.dock
        web = c.view
        web.loadFinished.emit(False)
        self.assertIs(c.dock, original)
        self.assertEqual(c.switch_spatial("atlas")["engine"], "native")
        self.assertIs(c.view.server, self.server)
        self.assertIsNot(c.view, web)
        self.desktop.openUrl.assert_not_called()

    def test_only_known_views_on_gui_thread(self):
        c = self.controller
        for target in ("classic", None, "file:///untrusted", "https://example.org"):
            self.assertFalse(c.switch_spatial(target)["ok"])
        with ThreadPoolExecutor(1) as pool:
            self.assertFalse(pool.submit(c.switch_spatial, "aurore").result()["ok"])
        self.make_server.assert_not_called()
        self.desktop.openUrl.assert_not_called()

    def test_refused_browser_keeps_existing_dock(self):
        c = self.controller
        c.run()
        original = c.view
        self.desktop.openUrl.return_value = False
        self.assertFalse(c.switch_spatial("aurore")["ok"])
        self.assertIs(c.view, original)
        self.assertIsNone(c.external_ui_url)

    def test_launcher_menu_and_incomplete_packages(self):
        c = self.controller
        actions = {a.text(): a for a in c.geoai_menu.actions()}
        actions["Aurore · Navigateur"].trigger()
        self.assertEqual(c.external_ui_url, "http://127.0.0.1:57217/spatial/index.html?view=aurore")
        actions["Interface classique"].trigger()
        self.assertEqual(c.external_ui_url, "http://127.0.0.1:57217/index.html?bridge=http")
        actions["Paramètres..."].trigger()
        self.assertEqual(c.external_ui_url, "http://127.0.0.1:57217/spatial/index.html?view=aurore#settings")
        Path(c._spatial_entrypoint()).unlink()
        Path(c._web_entrypoint()).unlink()
        self.desktop.openUrl.reset_mock()
        c.run()
        self.desktop.openUrl.assert_not_called()
        self.bar.pushMessage.assert_called()


if __name__ == "__main__":
    unittest.main()
