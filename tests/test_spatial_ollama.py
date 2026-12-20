"""Contrat de transport local, aucune clé, aucun poids de modèle requis."""
from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from QGISIA2 import agent_tools, spatial_ollama as ollama  # noqa: E402

NAME = "qwen3:4b"
MODEL = "ollama/" + NAME
MSGS = [{"role": "user", "content": "Bonjour"}]
TOOLS = [{"type": "function", "function": {"name": "getLayerReferences", "parameters": {"type": "object"}}}]


def native(text="", *calls):
    return {"done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": text,
                        "tool_calls": [{"function": {"name": k, "arguments": v}} for k, v in calls]}}


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        size = int(self.headers.get("Content-Length", "0"))
        message = json.loads(self.rfile.read(size)) if size else None
        self.server.requests.append((self.command, self.path, message, self.headers))
        code = self.server.status.get(self.path, 200)
        results = self.server.responses.get(self.path)
        if isinstance(results, list):
            results = results.pop(0)
        data = results if isinstance(results, bytes) else json.dumps(results).encode()
        self.send_response(code)
        if code == 307:
            self.send_header("Location", "/redirect")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET


class LocalOllamaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        cls.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=1)

    def setUp(self):
        self.server.requests = []
        self.server.status = {}
        self.server.responses = {
            "/api/tags": {"models": [{"name": NAME}]},
            "/api/show": {"capabilities": ["completion", "tools"]},
            "/api/chat": native("Réponse locale"),
        }
        port = patch.object(ollama, "_PORT", self.server.server_port)
        port.start()
        self.addCleanup(port.stop)

    def test_inventory_filters_remote_blanks_and_duplicates(self):
        self.server.responses["/api/tags"]["models"].extend([
            {"model": "gemma3:4b"}, {"name": NAME}, {"name": "qwen3:cloud"},
            {"name": "gpt-oss:120b-cloud"}, {"name": "third", "remote_host": "service"},
            {"name": "fourth", "details": {"remote_model": "cloud"}}, {"name": " "}, None,
        ])
        self.assertEqual(ollama.list_models(), [NAME, "gemma3:4b"])
        self.assertEqual(len(self.server.requests), 1)
        self.assertEqual(self.server.requests[0][:3], ("GET", "/api/tags", None))

    def test_no_inference_for_discovery(self):
        self.assertEqual(ollama.check_model(NAME), NAME)
        self.assertEqual([x[1] for x in self.server.requests], ["/api/tags", "/api/show"])
        self.assertEqual(self.server.requests[-1][:3], ("POST", "/api/show", {"model": NAME}))

    def test_unknown_model_never_pulled(self):
        with self.assertRaises(ollama.OllamaError):
            ollama.check_model("absent:latest")
        self.assertEqual([x[1] for x in self.server.requests], ["/api/tags"])

    def test_remote_alias_never_receives_prompt(self):
        for info in ({"remote_model": "test"}, {"remote_host": "service"},
                     {"capabilities": ["embedding"]}, {}, {"details": {"remote_model": "x"}}):
            with self.subTest(info=info), self.assertRaises(ollama.OllamaError):
                self.server.responses["/api/show"] = info
                ollama.chat(MODEL, MSGS)
        self.assertNotIn("/api/chat", [x[1] for x in self.server.requests])

    def test_no_remote_credentials_or_url_overrides(self):
        for kwargs in ({"model": "smart-default"}, {"model": "ollama/test:cloud"},
                       {"model": "ollama/test:32b-cloud"}, {"model": "ollama/../models"},
                       {"model": "ollama/http://test"}, {"model": MODEL, "api_keys": {"gemini": "HIDDEN"}},
                       {"model": MODEL, "stream": True}, {"model": MODEL, "timeout": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ollama.OllamaError):
                ollama.chat(**kwargs, messages=MSGS)
        self.assertFalse(self.server.requests)

    def test_transport_bound_to_loopback_no_proxy_or_authorization(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": "",
                                     "http_proxy": "http://127.0.0.1:1", "no_proxy": ""}):
            response = ollama.chat(MODEL, MSGS, tools=TOOLS)
        self.assertEqual(response["choices"][0]["message"]["content"], "Réponse locale")
        self.assertEqual(self.server.requests[-1][:3], ("POST", "/api/chat", {
            "model": NAME, "messages": MSGS, "stream": False, "tools": TOOLS,
        }))
        for _, _, _, headers in self.server.requests:
            self.assertEqual(headers["Host"], f"127.0.0.1:{self.server.server_port}")
            self.assertNotIn("Authorization", headers)
            self.assertNotIn("X-QGISIA-Token", headers)

    def test_no_redirect_followed_and_no_leak_on_error(self):
        self.server.responses["/api/chat"] = {"error": "HIDDEN"}
        for code in (307, 400, 500, 200):
            self.server.status["/api/chat"] = code
            with self.subTest(code=code), self.assertRaises(ollama.OllamaError) as err:
                ollama.chat(MODEL, MSGS)
            self.assertNotIn("HIDDEN", str(err.exception))
        self.assertEqual([x[1] for x in self.server.requests], ["/api/tags", "/api/show", "/api/chat"] * 4)

    def test_refuse_malformed_truncated_or_duplicate_fields(self):
        for response in (b'{"done":true,"done":false}', b'{"a":NaN}', b"\xff", b"[]",
                         dict(native("texte"), done=False), dict(native("texte"), done_reason="length"),
                         {"done": True, "message": {"role": "user", "content": "usurpation"}},
                         native(), native("", ("getLayerReferences", "{bad")),
                         native("", ("not valid", {})), native("", ("getLayerReferences", "[]"))):
            with self.subTest(response=response), self.assertRaises(ollama.OllamaError):
                self.server.responses["/api/chat"] = response
                ollama.chat(MODEL, MSGS, tools=TOOLS)

    def test_oversize_response(self):
        self.server.responses["/api/chat"] = native("x" * 2048)
        with patch.object(ollama, "_MAX_REPLY", 1024), self.assertRaises(ollama.OllamaError):
            ollama.chat(MODEL, MSGS)

    def test_tools_not_offered_to_chat_only_model(self):
        self.server.responses["/api/show"]["capabilities"] = ["completion"]
        message = ollama.chat(MODEL, MSGS, tools=TOOLS)["choices"][0]["message"]
        self.assertIn("Discussion seule", message["content"])
        self.assertNotIn("tools", self.server.requests[-1][2])
        self.assertEqual(len(MSGS), 1)
        self.server.responses["/api/chat"] = native("", ("getLayerReferences", {}))
        with self.assertRaises(ollama.OllamaError):
            ollama.chat(MODEL, MSGS, tools=TOOLS)

    def test_ids_for_native_tool_calls_and_no_reasoning_field(self):
        d = native("", ("getLayerReferences", {}), ("getLayersList", {}))
        d["message"]["thinking"] = "PRIVATE"
        self.server.responses["/api/chat"] = d
        result = ollama.chat(MODEL, MSGS, tools=TOOLS)
        self.assertNotIn("PRIVATE", json.dumps(result))
        calls = agent_tools.parse_tool_calls(result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len({c["id"] for c in calls}), 2)
        self.assertTrue(all(c["id"] for c in calls))

    def test_agent_loop_native_clarification_and_resume(self):
        args = {"question": "Quelle version ?", "options": ["2025", "2026"]}
        self.server.responses["/api/chat"] = [native("", ("ask_user", args)), native("2026 retenue.")]
        result = agent_tools.run_tool_loop(MSGS, {}, model=MODEL, chat_fn=ollama.chat, max_iters=2)
        self.assertTrue(result["paused"])
        self.assertEqual(result["options"], args["options"])
        resumed = agent_tools.resume_tool_loop(result["session_id"], "2026")
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["content"], "2026 retenue.")
        msgs = self.server.requests[-1][2]["messages"]
        self.assertEqual(msgs[-2]["tool_calls"][0]["function"]["arguments"], args)
        self.assertEqual(msgs[-1]["tool_name"], "ask_user")
        self.assertIn("2026", msgs[-1]["content"])
        self.assertEqual(sum(r[1] == "/api/chat" for r in self.server.requests), 2)

    def test_no_sdk_fallback_on_server_failure(self):
        self.server.status["/api/chat"] = 503
        result = agent_tools.run_tool_loop(MSGS, {}, model=MODEL, chat_fn=ollama.chat, max_iters=3)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "model_error")
        self.assertEqual(sum(r[1] == "/api/chat" for r in self.server.requests), 1)


if __name__ == "__main__":
    unittest.main()
