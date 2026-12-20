"""One-shot OpenAI-compatible requests for GSIE Spatial, using only the stdlib.

The API key is supplied by the session owner on each call. There are no calls
at import time, custom hosts, environmental proxies, retries or redirects.
The model catalogue can be public. Its contents cannot prove that inference
is enabled or that the user's account has credit.
"""
from __future__ import annotations

import http.client
import json
import math
import re
import ssl
import time

try:
    from . import llm_gateway as _gateway
except ImportError:  # standalone tests
    import llm_gateway as _gateway


PROVIDERS = {
    "nvidia_nim": {"label": "NVIDIA NIM", "default": "meta/llama-3.3-70b-instruct"},
    "gemini": {"label": "Google Gemini", "default": "gemini-3.1-flash-lite"},
    "openrouter": {"label": "OpenRouter", "default": "openai/gpt-5-mini"},
    "openai": {"label": "OpenAI", "default": "gpt-5-mini"},
}

# The key and model can never alter these origins or request paths.
_TARGETS = {
    "nvidia_nim": ("integrate.api.nvidia.com", "/v1"),
    "gemini": ("generativelanguage.googleapis.com", "/v1beta/openai"),
    "openrouter": ("openrouter.ai", "/api/v1"),
    "openai": ("api.openai.com", "/v1"),
}

_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,191}")
_MAX_REQUEST = 2 * 1024 * 1024
_MAX_RESULT = 2 * 1024 * 1024
_MAX_CATALOGUE = 8 * 1024 * 1024


class ApiError(RuntimeError):
    """Fixed public message, never including a key, prompt or server response."""


def _validate(provider, model, key):
    if not isinstance(provider, str) or provider not in _TARGETS:
        raise ApiError("Fournisseur d’API inconnu.")
    if (not isinstance(model, str) or not _MODEL.fullmatch(model)
            or ".." in model or "//" in model or model.endswith("/")):
        raise ApiError("Identifiant de modèle invalide.")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._~+/\-=]{8,4096}", key):
        raise ApiError("Saisissez une clé valide sans espace.")
    if key in model:
        raise ApiError("La clé ne doit pas figurer dans le nom du modèle.")


def _encode(data):
    try:
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ApiError("Données de conversation invalides.") from None
    if len(payload) > _MAX_REQUEST:
        raise ApiError("Conversation trop volumineuse. Ouvrez une nouvelle discussion.")
    return payload


def _object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def _reject_constant(_):
    raise ValueError


def _read(connection, response, limit, deadline):
    """Bound the entire response, including chunked and close-delimited bodies."""
    data = bytearray()
    if response.length is not None and response.length > limit:
        raise ApiError("Réponse du fournisseur trop volumineuse.")
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if connection.sock:
            connection.sock.settimeout(remaining)
        chunk = response.read1(min(65536, limit + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > limit:
            raise ApiError("Réponse du fournisseur trop volumineuse.")
    if response.length:
        raise ApiError("Réponse du fournisseur incomplète.")
    return data


def _request(provider, key, payload=None):
    """Use a fresh TLS connection. No urllib handlers, cookies or redirects."""
    host, prefix = _TARGETS[provider]
    catalogue = payload is None
    path = "/models/user" if provider == "openrouter" else "/models"
    limit = _MAX_CATALOGUE if catalogue else _MAX_RESULT
    headers = {"Accept": "application/json", "Authorization": "Bearer " + key}
    if not catalogue:
        path = "/chat/completions"
        headers["Content-Type"] = "application/json"
    connection = None
    timeout = 10 if catalogue else 90
    deadline = time.monotonic() + timeout
    try:
        connection = http.client.HTTPSConnection(
            host, timeout=timeout, context=ssl.create_default_context()
        )
        connection.set_debuglevel(0)
        connection.request("GET" if catalogue else "POST", prefix + path,
                           body=payload, headers=headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise ApiError("Accès refusé. Vérifiez la clé et les autorisations du fournisseur.")
        if response.status == 429:
            raise ApiError("Limite du fournisseur atteinte. Vérifiez votre quota.")
        if response.status == 402:
            raise ApiError("Crédit insuffisant chez le fournisseur.")
        if response.status != 200:
            raise ApiError("Réponse inattendue du fournisseur. Aucun nouvel essai automatique.")
        raw = _read(connection, response, limit, deadline)
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_reject_constant)
        if not isinstance(result, dict) or result.get("error"):
            raise ApiError("Réponse du fournisseur invalide.")
        if not catalogue and key in json.dumps(result, ensure_ascii=False):
            raise ApiError("Réponse bloquée car elle contient une clé.")
        return result
    except TimeoutError:
        raise ApiError("Délai du fournisseur dépassé. Aucun nouvel essai automatique.") from None
    except (http.client.HTTPException, OSError, UnicodeError, ValueError, RecursionError, OverflowError):
        raise ApiError("Réponse API illisible ou connexion indisponible. Aucun nouvel essai automatique.") from None
    finally:
        if connection is not None:
            connection.close()


def check_model(provider, model, key):
    """Check exact catalogue membership via GET, without sending chat data."""
    _validate(provider, model, key)
    entries = _request(provider, key).get("data")
    if not isinstance(entries, list):
        raise ApiError("Catalogue de modèles illisible.")
    for item in entries:
        if isinstance(item, dict) and item.get("id") == model:
            return True
    raise ApiError("Modèle absent du catalogue reçu. Vérifiez son identifiant et vos accès.")


def _billed_cost(provider, response):
    # OpenRouter reports the request cost in USD in usage.cost. Never quote a
    # zero estimate for an unpriced response from another provider.
    usage = response.get("usage")
    if provider == "openrouter" and isinstance(usage, dict):
        cost = usage.get("cost")
        if type(cost) in (float, int) and 0 <= cost < 1e20 and math.isfinite(cost):
            return float(cost)
    return None


def chat(model, messages, api_keys, stream=False, temperature=None, max_tokens=None, tools=None):
    """Non-streaming chat_fn for agent_tools.run_tool_loop, no provider fallback."""
    if not isinstance(model, str) or "/" not in model:
        raise ApiError("Fournisseur et modèle requis.")
    provider, name = model.split("/", 1)
    if not isinstance(api_keys, dict) or set(api_keys) != {provider}:
        raise ApiError("Une seule clé est requise pour le fournisseur choisi.")
    key = api_keys[provider]
    _validate(provider, name, key)
    if stream is not False:
        raise ApiError("Le mode flux n’est pas disponible pour ce connecteur.")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        raise ApiError("Conversation absente ou invalide.")
    body = {"model": name, "messages": messages, "stream": False}
    if temperature is not None:
        if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
            raise ApiError("Température invalide.")
        body["temperature"] = temperature
    tokens = 2048 if max_tokens is None else max_tokens
    if type(tokens) is not int or not 1 <= tokens <= 4096:
        raise ApiError("Limite de sortie invalide.")
    token_field = "max_completion_tokens" if provider in ("openai", "openrouter") else "max_tokens"
    body[token_field] = tokens
    if tools is not None:
        if not isinstance(tools, list) or len(tools) > 128:
            raise ApiError("Catalogue d’outils invalide.")
        if tools:
            body["tools"] = tools
    if provider == "openrouter":
        body["provider"] = {"allow_fallbacks": False}
    if provider == "openai":
        body["store"] = False
    payload = _encode(body)
    if key.encode("ascii") in payload:
        raise ApiError("Envoi bloqué car la conversation contient la clé du fournisseur.")

    cfg = _gateway.load_config()
    _gateway.budget_status(cfg)
    cap = _gateway._limit(cfg.get("budgets", {}).get("per_request_max_usd"))
    if cap == 0:
        raise _gateway.BudgetExceededError("Budget par requête nul.")
    response = _request(provider, key, payload)
    cost = _billed_cost(provider, response)
    _gateway._budget.add(model, cost)
    _gateway._check_request_cost(cost, cap)
    choices = response.get("choices")
    if (not isinstance(choices, list) or len(choices) != 1
            or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message"), dict)):
        raise ApiError("La réponse ne contient pas de message exploitable.")
    if choices[0].get("finish_reason") not in (None, "stop", "tool_calls"):
        raise ApiError("Réponse interrompue. Vérifiez la limite de sortie du modèle.")
    message = choices[0]["message"]
    calls = message.get("tool_calls") or []
    content = message.get("content")
    if (message.get("role", "assistant") != "assistant" or not isinstance(calls, list)
            or (calls and not tools) or (not calls and (not isinstance(content, str) or not content.strip()))):
        raise ApiError("La réponse du modèle ne peut pas être utilisée.")
    return {"choices": choices, "_gateway": {"model_used": model, "cost_usd": cost,
            "budget": _gateway.budget_status(cfg, enforce=False)}}
