"""Atlas for QGIS installations without QtWebEngine.

All mutations go through the same authenticated loopback API as Aurore.
No message, draft or credential is written to disk by this widget.
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path
from uuid import uuid4

from qgis.PyQt.QtCore import Qt, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPixmap
from qgis.PyQt.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest
from qgis.PyQt.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSizePolicy,
    QTextBrowser, QVBoxLayout, QWidget,
)

from .bridge_http import local_client_headers


_ASSETS = Path(__file__).parent / "spatial"
_CSS = """
QLabel { color: #e8edff; background: transparent; }
QLabel#brand { font-size: 18px; font-weight: bold; }
QLabel#status { color: #bee4ff; }
QLabel#alert { color: #ffdaaa; }
QPushButton, QComboBox, QPlainTextEdit, QTextBrowser {
    border: 1px solid #394266; background: #101933; color: #edf2ff;
    border-radius: 10px; padding: 8px; selection-background-color: #485eaa;
    selection-color: white;
}
QPlainTextEdit { background: #111a36; padding: 10px; font-size: 14px; }
QTextBrowser { background: rgba(8,14,34,150); border-color: #303e62; font-size: 14px; }
QComboBox QAbstractItemView { background: #0e162f; color: white; selection-background-color: #394b80; }
QComboBox { padding-right: 17px; }
QPushButton:enabled:hover, QComboBox:enabled:hover { background: #202a51; }
QPushButton:focus, QComboBox:focus, QPlainTextEdit:focus { border-color: #9dcaff; }
QPushButton:disabled, QComboBox:disabled { color: #95a4c9; }
QPushButton#send:enabled { color: #0a1028; font-weight: bold;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #bbe6ff, stop:1 #c1a8ff);
}
QPushButton#send:enabled:hover { background: #d3deff; }
QPushButton#send:enabled:focus { border-color: white; }
"""


class _Composer(QPlainTextEdit):
    submit = pyqtSignal()

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and event.modifiers() in (Qt.KeyboardModifier.NoModifier,
                                          Qt.KeyboardModifier.ControlModifier)):
            event.accept()
            if not event.isAutoRepeat():
                self.submit.emit()
            return
        super().keyPressEvent(event)


def _text(value):
    return escape(str(value)).replace("\n", "<br>")


def _transcript(turns):
    # All project, model and user text must remain inert in Qt rich text.
    if not turns:
        return (
            '<div align="center"><br><br><span style="font-size:21px;color:#c5d6ff">'
            '<b>Que souhaitez-vous faire<br>dans QGIS ?</b></span><br><br>'
            '<span style="color:#d8e1ff">Retrouvez la même conversation dans Aurore'
            '<br>pendant cette session QGIS.</span></div>'
        )
    output = []
    for turn in turns:
        result = turn["result"]
        output.append('<p style="color:#bdceff"><b>Vous</b><br>' + _text(turn["query"]) + '</p>')
        if result is None:
            output.append('<p style="color:#adeaff">Traitement en cours…</p>')
            continue
        status = {"review": "À vérifier", "partial": "Résultat partiel",
                  "failed": "Échec", "paused": "Choix nécessaire",
                  "needs_input": "Précision nécessaire"}.get(result.get("status"), "")
        text = (result.get("content") or result.get("question") or result.get("error")
                or result.get("answer") or result.get("final_answer") or result.get("text")
                or result.get("message") or result.get("summary") or "Aucune réponse textuelle.")
        label = f' <span style="color:#ffdcab">· {status}</span>' if status else ""
        if result.get("report_markdown"):
            summary = _text(text).replace(" Nouvelle version. ", "<br><b>Nouvelle version.</b> ", 1)
            output.append(
                '<p><b style="color:#9fe0ff;font-size:16px">Bilan de livraison</b>' + label +
                '<br>' + summary + '</p><p><a href="gsie:aurore">'
                '<span style="color:#c8baff">Consulter le bilan complet dans Aurore ↗</span></a></p>'
            )
        else:
            output.append('<p><b style="color:#9fe0ff">GSIE Spatial</b>' + label + '<br>' + _text(text) + '</p>')
    return "".join(output)


class SpatialNativePanel(QWidget):
    """Native companion to Aurore. A single write at a time, never retry a send."""

    def __init__(self, server, parent=None):
        super().__init__(parent)
        self._origin = f"http://127.0.0.1:{int(server.port)}"
        self._headers = local_client_headers(self._origin, server.token)
        self._manager = QNetworkAccessManager(self)
        self._manager.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._manager.finished.connect(self._receive)
        self._stopped = False
        self._reader = self._writer = self._next = None
        self._connected = self._running = False
        self._saved = self._backup = ""
        self._last = None
        self.version = self.active = self._epoch = None
        self._sky = QPixmap(str(_ASSETS / "aurore.webp"))
        self._layout()
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(420)
        self._debounce.timeout.connect(self._flush)
        self._timer = QTimer(self)
        self._timer.setInterval(950)
        self._timer.timeout.connect(self.poll)
        self._controls()
        self.poll()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0a1126"))
        if not self._sky.isNull():
            painter.drawPixmap(self.rect(), self._sky)
        veil = QLinearGradient(0, 0, 0, self.height())
        veil.setColorAt(0, QColor(9, 15, 36, 206))
        veil.setColorAt(.32, QColor(13, 17, 47, 134))
        veil.setColorAt(.80, QColor(9, 14, 33, 248))
        painter.fillRect(self.rect(), veil)
        painter.end()

    def _layout(self):
        self.setStyleSheet(_CSS)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 16, 15, 15)
        layout.setSpacing(10)

        def row(*children):
            box = QHBoxLayout()
            for item in children:
                box.addWidget(item)
            layout.addLayout(box)

        def label(name, text=""):
            item = QLabel(text, self)
            item.setObjectName(name)
            item.setTextFormat(Qt.TextFormat.PlainText)
            return item

        def combo(name):
            item = QComboBox(self)
            item.setAccessibleName(name)
            item.setMinimumContentsLength(8)
            item.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            return item

        logo = label("logo")
        logo.setPixmap(QIcon(str(_ASSETS / "marque.svg")).pixmap(30, 30))
        title = label("brand", "GSIE Spatial")
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.browser_button = QPushButton("Ouvrir Aurore", self)
        self.browser_button.setToolTip("Ouvrir cette conversation dans le navigateur et régler le modèle")
        self.browser_button.clicked.connect(self.open_browser)
        row(logo, title, self.browser_button)
        self.history = combo("Historique des discussions")
        self.history.activated.connect(self._select)
        self.history.setToolTip("Historique des discussions de cette session")
        self.new_button = QPushButton("+ Discussion", self)
        self.new_button.clicked.connect(lambda: self._action("new", id=uuid4().hex))
        row(self.history, self.new_button)
        self.log = QTextBrowser(self)
        self.log.setOpenExternalLinks(False)
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(lambda url: self.open_browser() if url == QUrl("gsie:aurore") else None)
        self.log.setAccessibleName("Conversation")
        self.log.setMinimumHeight(85)
        layout.addWidget(self.log, 1)
        self.list_button = QPushButton("Lister les couches")
        self.check_button = QPushButton("Contrôler une couche")
        self.list_button.clicked.connect(lambda: self._suggest("Liste les couches"))
        self.check_button.clicked.connect(lambda: self._suggest("Contrôle"))
        row(self.list_button, self.check_button)
        self.status = label("status", "Connexion au projet…")
        self.status.setWordWrap(True)
        self.alert = label("alert")
        self.alert.setWordWrap(True)
        self.alert.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.alert)
        self.restore = QPushButton("Récupérer mon texte dans l’éditeur", self)
        self.restore.clicked.connect(self._restore)
        self.restore.hide()
        layout.addWidget(self.restore)
        self.options = combo("Réponse à la demande de précision")
        self.choice = QPushButton("Confirmer", self)
        self.choice.clicked.connect(self._confirm)
        self.options.hide()
        self.choice.hide()
        row(self.options, self.choice)
        self.editor = _Composer(self)
        self.editor.setAccessibleName("Votre demande")
        self.editor.setPlaceholderText("Posez une question ou décrivez une tâche…")
        self.editor.setToolTip("Entrée pour envoyer · Maj + Entrée pour une nouvelle ligne")
        self.editor.setFixedHeight(86)
        self.editor.textChanged.connect(self._edit)
        self.editor.submit.connect(self.send)
        layout.addWidget(self.editor)
        self.model = QPushButton("Modèle dans Aurore", self)
        self.model.setToolTip("Ouvrir le navigateur pour choisir le modèle")
        self.model.clicked.connect(lambda: self._action("switch", view="settings"))
        self.send_button = QPushButton("Envoyer", self)
        self.send_button.setObjectName("send")
        self.send_button.clicked.connect(self.send)
        row(self.model, self.send_button)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._stopped:
            self._timer.start()
            self.poll()

    def hideEvent(self, event):
        self._timer.stop()
        self._flush()
        super().hideEvent(event)

    def shutdown(self):
        self._stopped = True
        self._timer.stop()
        self._debounce.stop()
        for request in (self._reader, self._writer):
            if request is not None:
                request.abort()
        self._headers.clear()

    def _warn(self, message):
        self.alert.setText(message)
        self.alert.setVisible(bool(message))

    def _controls(self):
        editable = self._writer is None or self._writer.property("action") == "draft"
        self.editor.setReadOnly(self.version is None or not editable or self._next is not None)
        ready = editable and self._connected and self._next is None and not self._stopped
        for button in (self.history, self.new_button, self.browser_button, self.model):
            button.setEnabled(ready)
        for button in (self.options, self.choice):
            button.setEnabled(ready and not self._running)
        text = self.editor.toPlainText()
        for button in (self.list_button, self.check_button):
            button.setVisible(bool(self._last and not self._last[1] and not text))
            button.setEnabled(ready)
        self.restore.setEnabled(ready)
        self.send_button.setEnabled(ready and not self._running and bool(text.strip()) and len(text) <= 8192)

    def _suggest(self, query):
        if not self.editor.toPlainText():
            self.editor.setPlainText(query)
            self.editor.setFocus()

    def _edit(self):
        if len(self.editor.toPlainText()) > 8192:
            self._warn("Limitez votre demande à 8 192 caractères.")
        else:
            self._warn("")
            self._debounce.start()
        self._controls()

    def _restore(self):
        text = self.editor.toPlainText()
        self.editor.setPlainText((text + "\n" if text else "") + self._backup)
        self._backup = ""
        self.restore.hide()
        self.editor.setFocus()

    def _request(self, path, body=None):
        request = QNetworkRequest(QUrl(self._origin + "/api/spatial/" + path))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        for key, value in self._headers.items():
            request.setRawHeader(key.encode(), value.encode())
        if body is None:
            reply = self._manager.get(request)
            self._reader = reply
        else:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8", errors="backslashreplace")
            reply = self._manager.post(request, raw)
            self._writer = reply
            reply.setProperty("action", body.get("action", "switch"))
            reply.setProperty("draft", body.get("draft", ""))
        timeout = QTimer(reply)
        timeout.setSingleShot(True)
        timeout.timeout.connect(reply.abort)
        timeout.start(15000)
        self._controls()

    def poll(self):
        if not self._stopped and self._reader is None and self._writer is None:
            path = "state" if self.version is None else f"state?since={self.version}"
            self._request(path)

    def _receive(self, reply):
        reply.deleteLater()
        if self._stopped:
            return
        writing = reply is self._writer
        if writing:
            self._writer = None
        else:
            self._reader = None
            if self._writer is not None:
                return
        action = reply.property("action")
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
        try:
            raw = bytes(reply.readAll()) if reply.isOpen() else b""
            body = json.loads(raw) if raw else {}
            if not 200 <= status < 300 or body.get("ok") is False:
                if writing and body.get("error"):
                    self._warn(str(body["error"])[:240])
                else:
                    self._warn("Connexion indisponible. Vérifiez la discussion avant tout nouvel envoi.")
                self._connected = False
                self._next = None
            elif action == "switch":
                self._warn("")
            else:
                self._sync(body, action, reply.property("draft"))
        except (ValueError, KeyError, TypeError, AttributeError):
            self._warn("Réponse du serveur illisible. Vérifiez le projet.")
            self._connected = False
            self._next = None
        self._controls()
        if writing and self._next:
            pending, self._next = self._next, None
            self._action(**pending)
        elif writing and (not self._connected or self._running):
            self.poll()

    def _sync(self, state, action, sent):
        version = state["version"]
        if self.version is not None and version < self.version:
            return
        self._connected = True
        model = state.get("model")
        if model:
            self.status.setText("Atlas  ·  " + model["label"])
        if "conversations" not in state:
            return
        active = state["active"]
        items = state["conversations"]
        chat = next((item for item in items if item["id"] == active), {})
        turns = chat.get("turns", [])
        draft = chat.get("draft", "")
        local = self.editor.toPlainText()
        epoch = state.get("epoch", self._epoch)
        reset = self._epoch is not None and epoch != self._epoch
        if reset:
            # A new QGIS project invalidates local text even when both projects
            # had no active discussion. Never offer to restore the prior one.
            self._next = None
            self._debounce.stop()
            self._backup = ""
            self.restore.hide()
            self._warn("")
            replace = True
        elif action == "draft":
            # Never discard keystrokes that arrived after this write started.
            replace = local == sent
        else:
            replace = bool(action) or local == self._saved
            if not replace and (active != self.active or draft != self._saved) and draft != local:
                self._backup = (self._backup + "\n" if self._backup else "") + local
                self.restore.show()
                self._warn("Le navigateur a modifié la discussion. Votre texte est récupérable.")
                self._next = None
                replace = True
        if replace and (reset or draft != local):
            self.editor.blockSignals(True)
            self.editor.setPlainText(draft)
            self.editor.blockSignals(False)
        self._saved = draft
        self.active, self.version, self._epoch = active, version, epoch
        self.history.clear()
        for item in items:
            first = item["turns"][0]["query"] if item["turns"] else "Nouvelle discussion"
            self.history.addItem(first.replace("\n", " ")[:60], item["id"])
        if not items:
            self.history.addItem("Nouvelle discussion", None)
        self.history.setCurrentIndex(self.history.findData(active) if active else 0)
        last = turns[-1]["result"] if turns else {}
        self._running = any(item["turns"] and item["turns"][-1]["result"] is None for item in items)
        if self._last != (active, turns):
            self._last = active, turns
            self.log.setHtml(_transcript(turns))
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())
            self.options.clear()
            if last and last.get("paused"):
                self.options.addItems(last.get("options") or [])
            self.options.setVisible(self.options.count() > 0)
            self.choice.setVisible(self.options.count() > 0)
        if self.editor.toPlainText() != draft:
            self._debounce.start()

    def _flush(self):
        if self._stopped or self._writer is not None or not self._connected:
            return
        draft = self.editor.toPlainText()
        if draft != self._saved and len(draft) <= 8192:
            self._request("session", {"action": "draft", "version": self.version,
                                       "id": self.active or uuid4().hex, "draft": draft})

    def _action(self, action, **args):
        if self._stopped or not self._connected or self._next is not None:
            return
        self._debounce.stop()
        self._warn("")
        local = self.editor.toPlainText()
        if len(local) > 8192:
            self._warn("Limitez votre demande à 8 192 caractères.")
            return
        if self._writer is not None or (action != "start" and local != self._saved):
            self._next = dict(action=action, **args)
            self._flush()
            self._controls()
            return
        if action == "switch":
            self._request("switch", {"view": args.get("view", "aurore")})
        else:
            self._request("session", {"action": action, "version": self.version,
                                      "id": args.pop("id", self.active or uuid4().hex), **args})

    def _select(self, index):
        target = self.history.itemData(index)
        self.history.setCurrentIndex(self.history.findData(self.active))
        if target and target != self.active:
            self._action("select", id=target)

    def open_browser(self):
        self._action("switch")

    def send(self):
        if self.send_button.isEnabled():
            self._action("start", query=self.editor.toPlainText(), request_id=uuid4().hex)

    def _confirm(self):
        if self.options.count():
            self._action("respond", selected_option=self.options.currentText(), request_id=uuid4().hex)
