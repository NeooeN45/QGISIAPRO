"""Opt-in native Atlas smoke test. Run directly under a fresh PyQGIS interpreter."""
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class NativePanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from qgis.core import QgsApplication
        except ImportError:
            raise unittest.SkipTest("Requires PyQGIS")
        if QgsApplication.instance() is not None:
            raise unittest.SkipTest("Use a fresh PyQGIS interpreter")
        cls.app = QgsApplication([], True)
        cls.app.initQgis()

    @classmethod
    def tearDownClass(cls):
        cls.app.exitQgis()

    def setUp(self):
        from QGISIA2 import bridge_http
        from QGISIA2.spatial_native import SpatialNativePanel
        from QGISIA2.spatial_sessions import SpatialSessions, SessionError

        self.sessions = SpatialSessions()
        self.epoch = 0
        self.switches = []
        self.pending = threading.Event()
        target = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, data, status=200):
                data["epoch"] = target.epoch
                data["model"] = {"mode": "tools", "label": "Outils locaux"}
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                assert bridge_http.guard_request(self, self.server.token, "GET").ok
                url = urlsplit(self.path)
                assert url.path == "/api/spatial/state"
                since = parse_qs(url.query).get("since", [-1])[0]
                self.answer(target.sessions.snapshot(int(since)))

            def do_POST(self):
                assert bridge_http.guard_request(self, self.server.token, "POST").ok
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/spatial/switch":
                    assert payload == {"view": "aurore"}
                    target.switches.append(target.sessions.snapshot())
                    return self.answer({"ok": True})
                assert self.path == "/api/spatial/session"
                try:
                    state = target.sessions.apply(payload)
                except SessionError as exc:
                    return self.answer({"ok": False, "error": str(exc)}, exc.status)
                if payload["action"] == "draft" and target.pending.is_set():
                    time.sleep(.1)
                self.answer(state, 202 if "request_id" in payload else 200)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.token = bridge_http.generate_token()
        self.server.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.03,), daemon=True)
        self.thread.start()
        self.panel = SpatialNativePanel(self.server)
        self.panel.resize(420, 650)
        self.panel.show()
        self.wait(lambda: self.panel.version == 0)

    def tearDown(self):
        self.panel.shutdown()
        self.panel.close()
        self.panel.deleteLater()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def wait(self, ready):
        deadline = time.monotonic() + 4
        while not ready():
            self.app.processEvents()
            if time.monotonic() > deadline:
                self.fail("Panel timeout. " + self.panel.alert.text())
            time.sleep(.002)

    def test_roundtrip(self):
        p = self.panel
        self.assertIn("Outils locaux", p.status.text())
        p.editor.setPlainText("Liste les couches")
        p.browser_button.click()
        self.wait(lambda: self.switches and p._writer is None)
        self.assertEqual(self.switches[0]["conversations"][0]["draft"], "Liste les couches")
        self.sessions.apply({"action": "draft", "id": p.active, "version": p.version, "draft": "Contrôle"})
        p.poll()
        self.wait(lambda: p.editor.toPlainText() == "Contrôle")
        p.send_button.click()
        self.wait(lambda: p._running)
        self.assertFalse(p.send_button.isEnabled())
        self.assertEqual(p.editor.toPlainText(), "")
        turn = self.sessions.snapshot()["conversations"][0]["turns"][0]
        self.assertEqual(turn["query"], "Contrôle")
        self.sessions.finish(p.active, turn["request_id"], {
            "paused": True, "session_id": "session-1", "question": "Quelle couche ?",
            "options": ["Bois", "Routes"],
        })
        p.poll()
        self.wait(lambda: p.options.count() == 2)
        p.options.setCurrentIndex(1)
        p.choice.click()
        self.wait(lambda: p._running)
        turn = self.sessions.snapshot()["conversations"][0]["turns"][-1]
        self.assertEqual(turn["query"], "Routes")
        self.sessions.finish(p.active, turn["request_id"], {
            "status": "review", "content": "<b>À contrôler</b>", "report_markdown": "# Rapport",
        })
        p.poll()
        self.wait(lambda: "Bilan de livraison" in p.log.toPlainText())
        self.assertIn("<b>À contrôler</b>", p.log.toPlainText())
        self.assertIn("Consulter le bilan complet dans Aurore", p.log.toPlainText())
        self.assertNotIn("# Rapport", p.log.toPlainText())
        from qgis.PyQt.QtCore import QUrl
        p.log.anchorClicked.emit(QUrl("gsie:aurore"))
        self.wait(lambda: len(self.switches) == 2 and p._writer is None)
        before = p.active
        p.new_button.click()
        self.wait(lambda: p.active != before)
        self.assertEqual(p.history.count(), 2)
        p.history.activated.emit(0)
        self.wait(lambda: p.active == before)
        self.assertIn("Bilan de livraison", p.log.toPlainText())
        self.assertNotIn("# Rapport", p.log.toPlainText())

    def test_remote_conflict(self):
        p = self.panel
        self.sessions.apply({"action": "draft", "id": "browser", "version": 0, "draft": "Texte Aurore"})
        p.editor.setPlainText("Texte Atlas")
        p.send_button.click()
        self.wait(lambda: p.restore.isVisible())
        self.assertEqual(p.editor.toPlainText(), "Texte Aurore")
        self.assertEqual(self.sessions.snapshot()["conversations"][0]["turns"], [])
        p.restore.click()
        self.assertEqual(p.editor.toPlainText(), "Texte Aurore\nTexte Atlas")
        self.wait(lambda: p.version == 2)

    def test_typing_during_draft_save(self):
        p = self.panel
        self.pending.set()
        p.editor.setPlainText("Liste")
        self.wait(lambda: p._writer is not None)
        p.editor.setPlainText("Liste les couches")
        p.send_button.click()
        self.wait(lambda: p._running)
        turns = self.sessions.snapshot()["conversations"][0]["turns"]
        self.assertEqual([item["query"] for item in turns], ["Liste les couches"])
        self.assertEqual(p.editor.toPlainText(), "")

    def test_project_change_drops_unsaved_text(self):
        p = self.panel
        self.assertIsNone(p.active)
        p.editor.setPlainText("Brouillon du précédent projet")
        p._backup = "Copie du précédent projet"
        p.restore.show()
        self.epoch += 1
        self.sessions.clear()
        p.poll()
        self.wait(lambda: p.version == 1)
        self.assertEqual(p.editor.toPlainText(), "")
        self.assertFalse(p._debounce.isActive())
        self.assertFalse(p.restore.isVisible())
        self.assertEqual(p._backup, "")
        self.assertEqual(self.sessions.snapshot()["conversations"], [])

    def test_project_change_clears_undo_history(self):
        p = self.panel
        p.editor.insertPlainText("Parcelle confidentielle")
        p.editor.selectAll()
        p.editor.textCursor().removeSelectedText()
        self.assertEqual(p.editor.toPlainText(), "")
        self.assertTrue(p.editor.document().isUndoAvailable())
        self.epoch += 1
        self.sessions.clear()
        p.poll()
        self.wait(lambda: p.version == 1)
        self.assertFalse(p.editor.document().isUndoAvailable())

    def test_pending_request_disables_sending_in_other_chats(self):
        p = self.panel
        self.sessions.apply({"action": "start", "version": 0, "id": "browser",
                             "request_id": "job", "query": "Liste les couches"})
        self.sessions.apply({"action": "new", "version": 1, "id": "second"})
        p.poll()
        self.wait(lambda: p.active == "second")
        p.editor.setPlainText("Ma prochaine question")
        self.assertFalse(p.send_button.isEnabled())
        self.sessions.finish("browser", "job", {"content": "Terminé"})
        p.poll()
        self.wait(lambda: p.send_button.isEnabled())
        self.assertEqual(p.editor.toPlainText(), "Ma prochaine question")


if __name__ == "__main__":
    unittest.main()
