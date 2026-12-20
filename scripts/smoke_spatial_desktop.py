"""Start with qgis --code only in a disposable, empty, isolated CI profile."""
from pathlib import Path
import os
import time
import traceback


def main():
    from qgis.core import Qgis, QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer
    from qgis.PyQt.QtCore import QTimer
    import qgis.utils as u

    root = Path(os.environ["GSIE_DESKTOP_TEST_DIR"]).resolve()
    profile = Path(QgsApplication.qgisSettingsDirPath()).resolve()
    if not (root / ".gsie-disposable").is_file() or root not in profile.parents:
        raise RuntimeError("Disposable QGIS profile required.")
    project, iface = QgsProject.instance(), u.iface
    if project.fileName() or project.mapLayers():
        raise RuntimeError("Start this test in an empty project.")
    log = root / "checks.log"

    def record(data):
        with log.open("a", encoding="utf-8") as file:
            print(data, file=file, flush=True)

    def done():
        project.setDirty(False)
        QTimer.singleShot(100, QgsApplication.quit)

    def scenario():
        record(("QGIS Desktop", Qgis.QGIS_VERSION, profile.name))
        u.updateAvailablePlugins()
        assert "QGISIA2" in u.available_plugins, u.plugin_paths
        assert u.loadPlugin("QGISIA2")
        assert u.startPlugin("QGISIA2")
        ctl = u.plugins["QGISIA2"]
        assert root in Path(ctl.plugin_dir).resolve().parents
        record((ctl.geoai_menu.title(), ctl.action.shortcut().toString()))
        assert ctl.action in ctl.geoai_menu.actions()
        layer = QgsVectorLayer("Point?crs=EPSG:2154&field=id:integer", "Releves", "memory")
        point = QgsFeature(layer.fields())
        point.setGeometry(QgsGeometry.fromWkt("POINT (450000 6610000)"))
        point.setAttributes([1])
        assert layer.dataProvider().addFeatures([point])[0]
        project.addMapLayer(layer)
        iface.mapCanvas().setExtent(layer.extent().buffered(100))
        ctl.action.trigger()
        assert ctl.dock and not ctl.dock.isHidden()
        record(("Atlas", ctl._dock_engine))
        assert ctl._dock_engine == "native"
        panel = ctl.view
        while panel.version is None:
            yield
        panel.editor.setPlainText("Crée un tampon de 25 m autour de Releves")
        while not panel.send_button.isEnabled():
            yield
        panel.send_button.click()
        store = ctl.asset_server.spatial
        while True:
            chats = store.state()["conversations"]
            if chats and chats[0]["turns"] and chats[0]["turns"][0]["result"]:
                break
            yield
        result = chats[0]["turns"][0]["result"]
        record(result)
        assert result["evidence"]["distance_m"] == 25 and len(project.mapLayers()) == 2
        while not panel.model.isEnabled():
            yield
        panel.model.click()
        while not ctl.external_ui_url:
            yield
        assert ctl.external_ui_url.endswith("#settings")
        record("settings OK")
        while panel.editor.isReadOnly():
            yield
        panel.editor.setPlainText("brouillon du projet 1")
        while store.state()["conversations"][0]["draft"] != "brouillon du projet 1":
            yield
        record("draft OK")
        assert iface.mainWindow().grab().save(str(root / "desktop.png"))
        project.setDirty(False)
        project.clear()
        while panel.editor.toPlainText():
            yield
        assert not store.state()["conversations"] and "Releves" not in panel.log.toPlainText()
        record("project.cleared OK")
        assert u.unloadPlugin("QGISIA2")
        record("PASS")

    steps = scenario()
    deadline = time.monotonic() + 40

    def advance():
        try:
            if time.monotonic() > deadline:
                raise TimeoutError("Desktop scenario stalled on line " + str(steps.gi_frame.f_lineno))
            next(steps)
            QTimer.singleShot(100, advance)
        except StopIteration:
            done()
        except Exception:
            record(traceback.format_exc())
            done()

    QTimer.singleShot(600, advance)


main()
