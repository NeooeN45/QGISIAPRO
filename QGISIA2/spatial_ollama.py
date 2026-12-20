"""Client Ollama local de GSIE Spatial, sans SDK, proxy ou repli distant.

Ce client ne reçoit ni URL ni clé du navigateur. Les actions QGIS restent
exécutées et vérifiées par la boucle d'outils du plugin.
"""
from __future__ import annotations

import http.client
import json
import math
import re
import socket
import time
import uuid

_PORT = 11434
_MAX_REPLY = 4 * 1024 * 1024
_MAX_BODY = 4 * 1024 * 1024
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*(?::[a-zA-Z0-9._-]+)?")
_FUNCTION = re.compile(r"[a-zA-Z0-9_-]{1,128}")


class OllamaError(RuntimeError):
    """Erreur publique sans corps HTTP, modèle renvoyé ni clé."""


def _object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError
        data[key] = value
    return data


def _reject(_value):
    raise ValueError


def _decode(raw):
    try:
        data = json.loads(raw, object_pairs_hook=_object, parse_constant=_reject)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError, UnicodeError):
        pass
    raise OllamaError("Réponse JSON Ollama invalide.")


def _timeout(value):
    if (type(value) not in (float, int) or not 0 < value <= 300
            or not math.isfinite(value)):
        raise OllamaError("Délai Ollama invalide.")
    return value


def _request(path, payload=None, *, timeout):
    if path not in ("/api/tags", "/api/show", "/api/chat"):
        raise OllamaError("Opération Ollama inconnue.")
    body = None
    if payload is not None:
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise OllamaError("Requête Ollama invalide.") from None
        if len(body) > _MAX_BODY:
            raise OllamaError("Conversation trop volumineuse pour le modèle local.")
    # HTTPConnection n'interprète ni HTTP_PROXY ni les redirections HTTP 3xx.
    conn = http.client.HTTPConnection("127.0.0.1", _PORT, timeout=_timeout(timeout))
    deadline = time.monotonic() + timeout
    try:
        conn.request("GET" if body is None else "POST", path, body=body,
                     headers={"Accept": "application/json", "Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise OllamaError(f"Ollama a refusé la requête (HTTP {response.status}).")
            if response.length is not None and not 0 <= response.length <= _MAX_REPLY:
                raise OllamaError("Réponse Ollama trop volumineuse.")
            data = bytearray()
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                if conn.sock:
                    conn.sock.settimeout(left)
                chunk = response.read1(min(65536, _MAX_REPLY + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > _MAX_REPLY:
                    raise OllamaError("Réponse Ollama trop volumineuse.")
            if response.length:
                raise OllamaError("Réponse Ollama incomplète.")
            result = _decode(data)
            if result.get("error"):
                raise OllamaError("Ollama a signalé un problème avec ce modèle.")
            return result
    except (socket.timeout, TimeoutError):
        raise OllamaError("Délai dépassé. Vérifiez le chargement du modèle local.") from None
    except (OSError, http.client.HTTPException):
        raise OllamaError("Ollama est inaccessible sur ce poste. Démarrez Ollama puis réessayez.") from None
    finally:
        conn.close()


def _is_local(name, info):
    if (not isinstance(name, str) or not 0 < len(name) <= 256
            or not _NAME.fullmatch(name) or ".." in name or "//" in name
            or name.endswith("/") or re.search(r"(?:^|[:./_-])cloud(?:$|[:./_-])", name, re.I)):
        return False
    details = info.get("details", {})
    return (isinstance(details, dict)
            and not any(obj.get(k) for obj in (info, details)
                        for k in ("remote_host", "remote_model", "remote", "cloud")))


def list_models(timeout=2.0):
    """Noms de modèles installés, sans téléchargement ni démarrage du service."""
    models = _request("/api/tags", timeout=timeout).get("models")
    if not isinstance(models, list):
        raise OllamaError("Inventaire des modèles Ollama invalide.")
    names = []
    for item in models:
        if isinstance(item, dict):
            name = item.get("name") or item.get("model")
            if _is_local(name, item):
                names.append(name)
    return list(dict.fromkeys(names))


def _inspect(name, timeout):
    if not _is_local(name, {}) or name not in list_models(timeout=timeout):
        raise OllamaError("Sélectionnez un modèle local déjà installé dans Ollama.")
    info = _request("/api/show", {"model": name}, timeout=timeout)
    if not info or not _is_local(name, info):
        raise OllamaError("Ce modèle ne peut pas être confirmé comme modèle local.")
    capabilities = info.get("capabilities")
    if capabilities is not None and (not isinstance(capabilities, list)
                                     or "completion" not in capabilities):
        raise OllamaError("Ce modèle Ollama ne permet pas la conversation.")
    return capabilities


def check_model(name, timeout=3.0):
    """Confirme l'installation et les capacités déclarées, sans lancer d'inférence."""
    _inspect(name, timeout)
    return name


def _function(call):
    if not isinstance(call, dict) or call.get("type", "function") != "function":
        raise OllamaError("Type d’appel Ollama invalide.")
    f = call.get("function")
    if (not isinstance(f, dict) or not isinstance(f.get("name"), str)
            or not _FUNCTION.fullmatch(f["name"])):
        raise OllamaError("Nom d’outil Ollama invalide.")
    args = f.get("arguments")
    if isinstance(args, str):
        args = _decode(args)
    if not isinstance(args, dict):
        raise OllamaError("Arguments d’outil Ollama invalides.")
    return {"name": f["name"], "arguments": args}


def _messages(messages):
    """Adapter les messages OpenAI de la boucle au format natif Ollama."""
    out = []
    if not isinstance(messages, list) or not messages:
        raise OllamaError("Conversation vide.")
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant", "tool"):
            raise OllamaError("Rôle de message invalide.")
        content = m.get("content")
        if content is None and m.get("tool_calls"):
            content = ""
        if not isinstance(content, str):
            raise OllamaError("Ce mode Ollama accepte les messages texte.")
        item = {"role": m["role"], "content": content}
        if item["role"] == "tool":
            if not isinstance(m.get("name"), str) or not _FUNCTION.fullmatch(m["name"]):
                raise OllamaError("Nom du résultat d’outil invalide.")
            item["tool_name"] = m["name"]
        if item["role"] == "assistant" and m.get("tool_calls"):
            item["tool_calls"] = [{"function": _function(call)} for call in m["tool_calls"]]
        out.append(item)
    return out


def chat(model, messages, api_keys=None, stream=False, tools=None, *, timeout=120):
    """Transport à fournir comme chat_fn à run_tool_loop, exclusivement local."""
    if not isinstance(model, str) or not model.startswith("ollama/"):
        raise OllamaError("Un modèle local Ollama explicite est requis.")
    if stream or api_keys:
        raise OllamaError("Le mode local n’accepte ni clé ni flux direct.")
    name = model[len("ollama/"):]
    capabilities = _inspect(name, min(_timeout(timeout), 4.0))
    payload = {"model": name, "messages": _messages(messages), "stream": False}
    use_tools = bool(tools) and (capabilities is None or "tools" in capabilities)
    if use_tools:
        payload["tools"] = tools
    elif tools:
        payload["messages"].insert(0, {
            "role": "system",
            "content": "Discussion seule. Vous n’avez accès à aucun outil ni au projet. Ne prétendez pas avoir agi.",
        })
    native = _request("/api/chat", payload, timeout=timeout)
    answer = native.get("message")
    if (native.get("done") is not True or native.get("done_reason") not in (None, "stop")
            or not isinstance(answer, dict) or answer.get("role") != "assistant"):
        raise OllamaError("Réponse Ollama incomplète ou interrompue.")
    calls = answer.get("tool_calls", [])
    text = answer.get("content", "")
    if (not isinstance(text, str) or not isinstance(calls, list) or len(calls) > 16
            or (calls and not use_tools) or (not calls and not text.strip())):
        raise OllamaError("Réponse du modèle local inexploitable.")
    message = {"role": "assistant", "content": text}
    if calls:
        # L'API Ollama native ne garantit pas de fournir d'identifiant pour chaque appel.
        message["tool_calls"] = [
            {"id": call.get("id", "ollama-" + uuid.uuid4().hex) if isinstance(call, dict) else "",
             "type": "function", "function": _function(call)}
            for call in calls
        ]
    elif tools and not use_tools:
        message["content"] = "Discussion seule · aucun outil QGIS exécuté par ce modèle.\n\n" + text
    return {"choices": [{"message": message}]}
