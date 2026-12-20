"""Fresh standalone PyQGIS only. Real bridge + fake loopback Ollama, no inference."""
from __future__ import annotations

import concurrent.futures
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import uuid


def _assistant(text="", name=None, **args):
    message = {"role": "assistant", "content": text}
    if name:
        message["tool_calls"] = [{"function": {"name": name, "arguments": args}}]
    return {"message": message, "done": True, "done_reason": "stop"}


class _Provider(BaseHTTPRequestHandler):
    """Scripted transport fixture. No language model runs here."""

    def log_message(self, *_):
        pass

    def do_GET(self):
        self._reply({"models": [{"name": "qwen3:4b"}]}, 200 if self.path == "/api/tags" else 404)

    def _reply(self, data, status=200):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        assert b"private-attribute" not in raw
        assert "Authorization" not in self.headers and "X-QGISIA-Token" not in self.headers
        body = json.loads(raw)
        assert body["model"] == "qwen3:4b"
        if self.path == "/api/show":
            return self._reply({"capabilities": ["completion", "tools"]})
        if self.path != "/api/chat":
            return self._reply({}, 404)
        assert body["stream"] is False
        functions = {t["function"]["name"] for t in body["tools"]}
        assert {"ask_user", "getLayerReferences"} <= functions
        assert not functions.intersection({"runScript", "geocode", "weather", "exportAtlas"})
        self.server.calls += 1
        msgs = body["messages"]
        n = self.server.calls
        if n == 1:
            return self._reply(_assistant(name="getLayerReferences"))
        if n == 2:
            assert msgs[-1]["tool_name"] == "getLayerReferences"
            records = json.loads(msgs[-1]["content"])["result"]
            assert len(records) == 1 and records[0]["id"] == self.server.layer_id
            assert records[0]["featureCount"] == 3 and records[0]["crs"] == "EPSG:2154"
            assert "source" not in records[0]
            return self._reply(_assistant(records[0]["name"] + " · 3 points."))
        if n == 3:
            assert any(m["role"] == "assistant" and self.server.layer_name in m["content"] for m in msgs)
            return self._reply(_assistant(name="ask_user", question="Quel format ?", options=["Court", "Long"]))
        if n == 4:
            assert msgs[-1]["tool_name"] == "ask_user" and "Court" in msgs[-1]["content"]
            return self._reply(_assistant("Format court."))
        return self._reply({"error": "private-attribute"}, 503)


def run():
    from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer, Qgis
    if QgsApplication.instance() is not None:
        raise RuntimeError("Run as a standalone script, never in the QGIS console.")
    app = QgsApplication([], False)
    app.initQgis()
    from QGISIA2 import geoai_assistant as ga, spatial_ollama
    from QGISIA2.bridge_http import local_client_headers

    project = QgsProject.instance()
    assert not project.mapLayers()
    name = "Essai-" + uuid.uuid4().hex[:8]
    layer = QgsVectorLayer("Point?crs=EPSG:2154&field=code:string", name, "memory")
    rows = []
    for i in range(3):
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromWkt(f"POINT ({430000+i} 6550000)"))
        f.setAttributes(["private-attribute"])
        rows.append(f)
    assert layer.dataProvider().addFeatures(rows)[0]
    project.addMapLayer(layer)
    provider = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    provider.calls = 0
    provider.layer_name, provider.layer_id = name, layer.id()
    runner = threading.Thread(target=provider.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
    runner.start()
    bridge = ga.QgisBridge(None)
    executor = ga.MainThreadExecutor()
    with tempfile.TemporaryDirectory() as tmp, concurrent.futures.ThreadPoolExecutor(1) as pool, \
            patch.object(spatial_ollama, "_PORT", provider.server_port), \
            patch.object(ga, "_stored_api_keys", return_value={}):
        server = ga.ThreadedAssetServer(tmp, bridge, executor)
        port = server.start()
        headers = local_client_headers(f"http://127.0.0.1:{port}")

        def fetch(path, payload):
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                data = None if payload is None else json.dumps(payload).encode()
                client.request("GET" if data is None else "POST", "/api/spatial/" + path, data, headers)
                response = client.getresponse()
                raw = response.read()
                assert b"private-attribute" not in raw
                return response.status, json.loads(raw)
            finally:
                client.close()

        def call(path="state", payload=None, expected=200):
            work = pool.submit(fetch, path, payload)
            while not work.done():
                app.processEvents()
                time.sleep(.002)
            code, state = work.result()
            assert code == expected, (path, code, state)
            return state

        def turn(**fields):
            req = {"id": "test", "action": "start", "request_id": uuid.uuid4().hex,
                   "version": call()["version"], **fields}
            call("session", req, 202)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                state = call()
                active = next(c for c in state["conversations"] if c["id"] == "test")
                t = active["turns"][-1]
                assert t["request_id"] == req["request_id"]
                if t["result"] is not None:
                    return t["result"]
                time.sleep(.01)
            raise TimeoutError("Turn did not finish")

        try:
            state = call("model", {"version": call()["version"], "mode": "ollama", "name": "qwen3:4b"})
            assert state["model"]["mode"] == "ollama" and provider.calls == 0
            read = turn(query="Résume la composition du projet en une phrase.")
            assert read["status"] == "completed" and read["content"] == name + " · 3 points.", read
            assert provider.calls == 2 and "trace" not in read
            ask = turn(query="Peux-tu me proposer deux formats de restitution ?")
            assert ask["paused"] and ask["options"] == ["Court", "Long"], ask
            resumed = turn(action="respond", selected_option="Court")
            assert resumed["status"] == "completed" and resumed["content"] == "Format court.", resumed
            catalog = turn(query="Liste les couches")
            assert catalog["model_calls"] == 0 and catalog["evidence"]["count"] == 1
            assert provider.calls == 4
            failure = turn(query="Explique ce que signifie un système de coordonnées.")
            assert failure["status"] == "failed" and provider.calls == 5, failure
            assert list(project.mapLayers()) == [layer.id()] and layer.featureCount() == 3
            print(json.dumps({"qgis": Qgis.QGIS_VERSION, "ollama": "simulated HTTP, no inference",
                              "http_chat_calls": provider.calls, "layer_features": layer.featureCount(),
                              "history": True, "clarification": True, "local_bypass": True, "error_checked": True}))
        finally:
            server.stop()
            provider.shutdown()
            provider.server_close()
            runner.join(timeout=1)
            project.clear()
    app.exitQgis()


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run without -O so assertions are active.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    with tempfile.TemporaryDirectory() as root:
        os.environ.update(HOME=root, XDG_CONFIG_HOME=root, XDG_RUNTIME_DIR=root)
        run()
