# -*- coding: utf-8 -*-
"""
Gateway LLM unifie (base LiteLLM).

Responsabilites:
- Resoudre un alias (`smart-default`, `vision`, ...) vers un modele concret
- Appeler litellm.completion avec fallback chain
- Streamer en SSE-friendly (generateur de chunks)
- Tracker cout / budget par jour
- Jamais persister les cles API (passees par call)

Ce module est concu pour etre portable :
- Pas d'import QGIS (utilisable en standalone FastAPI plus tard)
- Pas d'etat global (sauf budget tracker thread-safe)
"""
from __future__ import annotations

import json
import math
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional

try:
    from .llm_installer import ensure_vendor_on_path, is_vendor_ready
except ImportError:
    # Fallback pour import absolu (standalone)
    from llm_installer import ensure_vendor_on_path, is_vendor_ready

ensure_vendor_on_path()

CONFIG_PATH = Path(__file__).parent / "config" / "models.json"

# Mapping alias prefix litellm -> provider env var (indicatif)
_PROVIDER_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "huggingface": "HUGGINGFACE_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "nvidia_nim": "NVIDIA_API_KEY",   # NVIDIA NIM (build.nvidia.com)
    "groq": "GROQ_API_KEY",            # Groq LPU (console.groq.com)
    "cerebras": "CEREBRAS_API_KEY",    # Cerebras (cloud.cerebras.ai)
    "mistral": "MISTRAL_API_KEY",      # Mistral direct
    "ollama": None,  # pas de cle
}


@dataclass
class BudgetTracker:
    """Comptabilité de cette instance du plugin uniquement, après réponse."""
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _day: date = field(default_factory=date.today)
    _total_usd: float = 0.0
    _by_model: Dict[str, float] = field(default_factory=dict)
    _request_count: int = 0
    _unpriced_requests: int = 0
    _estimated_requests: int = 0

    def _reset_if_new_day(self) -> None:
        today = date.today()
        if today != self._day:
            self._day = today
            self._total_usd = 0.0
            self._by_model.clear()
            self._request_count = 0
            self._unpriced_requests = 0
            self._estimated_requests = 0

    def add(self, model: str, cost_usd: Optional[float], *, estimated: bool = False) -> None:
        with self._lock:
            self._reset_if_new_day()
            self._request_count += 1
            if cost_usd is None or not math.isfinite(cost_usd) or cost_usd < 0:
                self._unpriced_requests += 1
                return
            if estimated:
                self._estimated_requests += 1
            self._total_usd += cost_usd
            self._by_model[model] = self._by_model.get(model, 0.0) + cost_usd

    def snapshot(self, *, rounded: bool = True) -> Dict[str, Any]:
        with self._lock:
            self._reset_if_new_day()
            return {
                "day": self._day.isoformat(),
                "total_usd": round(self._total_usd, 4) if rounded else self._total_usd,
                "by_model": {k: round(v, 4) for k, v in self._by_model.items()},
                "request_count": self._request_count,
                "unpriced_requests": self._unpriced_requests,
                "estimated_requests": self._estimated_requests,
                "cost_incomplete": bool(self._unpriced_requests),
            }


_budget = BudgetTracker()


class GatewayNotReadyError(RuntimeError):
    pass


class BudgetExceededError(RuntimeError):
    pass


def load_config() -> Dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {"aliases": {}, "budgets": {}, "retry": {}}
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def list_aliases() -> List[Dict[str, Any]]:
    cfg = load_config()
    return [
        {"alias": name, **data}
        for name, data in cfg.get("aliases", {}).items()
    ]


def resolve_alias(alias_or_model: str) -> Dict[str, Any]:
    """Retourne {primary, fallbacks, temperature, max_cost_usd}."""
    cfg = load_config()
    aliases = cfg.get("aliases", {})
    if alias_or_model in aliases:
        return aliases[alias_or_model]
    # Considere comme un nom de modele direct
    return {"primary": alias_or_model, "fallbacks": []}


def _extract_provider(model_name: str) -> str:
    """'openrouter/anthropic/claude-...' -> 'openrouter'."""
    if "/" in model_name:
        raw = model_name.split("/", 1)[0]
        # Alias nvidia -> nvidia_nim (NVIDIA NIM endpoint)
        return "nvidia_nim" if raw == "nvidia" else raw
    return ""


def build_vision_messages(prompt: str, image_b64: str, mime: str = "image/png") -> List[Dict[str, Any]]:
    """Construit des messages OpenAI multimodaux (texte + image base64) pour un VLM.

    L'image est passee en data URL ; LiteLLM la transmet au provider (NVIDIA NIM via
    openai/). Utilise par la boucle vision (critique d'un rendu cartographique).
    """
    return [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ],
    }]


def _build_completion_kwargs(
    model: str,
    messages: List[Dict[str, Any]],
    api_keys: Dict[str, str],
    stream: bool,
    temperature: Optional[float],
    max_tokens: Optional[int],
    tools: Optional[List[Dict[str, Any]]],
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": stream,
        "num_retries": 0,  # Le budget des tentatives est géré par la passerelle.
    }
    if stream:
        kwargs["stream_options"] = {"include_usage": True}
    if temperature is not None:
        kwargs["temperature"] = temperature
    if max_tokens is not None:
        kwargs["max_tokens"] = max_tokens
    if tools:
        kwargs["tools"] = tools
    if timeout is not None:
        # litellm propage `timeout` au client HTTP du provider.
        kwargs["timeout"] = timeout

    provider = _extract_provider(model)
    api_key = api_keys.get(provider)

    # ── NVIDIA NIM ─────────────────────────────────────────────────────────────
    # Une clé NIM ne doit jamais détourner un modèle local ou un fournisseur
    # explicite. Garder la compatibilité des anciens noms NIM (meta/..., etc.).
    # L'API NVIDIA NIM est 100 % OpenAI-compatible ; on prefixe avec 'openai/'.
    nvidia_key = api_keys.get("nvidia_nim")
    if nvidia_key and (provider == "nvidia_nim" or provider not in _PROVIDER_ENV):
        # Retire le prefixe nvidia_nim/ si present (ex: alias smart-default
        # resout vers "nvidia_nim/nvidia/..." -> on veut "openai/nvidia/...")
        model_for_nvidia = model.removeprefix("nvidia_nim/") if model.startswith("nvidia_nim/") else model
        kwargs["model"] = f"openai/{model_for_nvidia}"
        kwargs["api_base"] = "https://integrate.api.nvidia.com/v1"
        kwargs["api_key"] = nvidia_key
        if tools:
            kwargs["tool_choice"] = "auto"
        return kwargs

    # ── OpenRouter (fallback) ─────────────────────────────────────────────────
    # Providers non natifs routes via openrouter/...
    _OPENROUTER_PROVIDERS = {"mistralai", "anthropic", "meta-llama", "perplexity", "deepseek", "qwen", "google"}
    if provider in _OPENROUTER_PROVIDERS and not api_key:
        kwargs["model"] = f"openrouter/{model}"
        openrouter_key = api_keys.get("openrouter")
        if openrouter_key:
            kwargs["api_key"] = openrouter_key
        if tools:
            kwargs["tool_choice"] = "auto"
        return kwargs

    if api_key:
        kwargs["api_key"] = api_key
    # Ollama : URL par defaut, surchargeable
    if provider == "ollama":
        kwargs["api_base"] = api_keys.get("ollama_base_url", "http://localhost:11434")
    if tools:
        kwargs["tool_choice"] = "auto"
    return kwargs


def _limit(value: Any) -> Optional[float]:
    """Une limite invalide ne doit pas désactiver silencieusement le suivi."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Limite de budget invalide.")
    if not math.isfinite(value) or value < 0:
        raise ValueError("Limite de budget invalide.")
    return float(value)


def budget_status(cfg: Dict[str, Any], *, enforce: bool = True) -> Dict[str, Any]:
    """Vérifie les montants non arrondis. Un tarif inconnu déclenche une alerte."""
    budgets = cfg.get("budgets", {})
    daily_max = _limit(budgets.get("daily_max_usd"))
    warn_at = _limit(budgets.get("warn_at_percent", 80))
    snap = _budget.snapshot(rounded=False)
    spent = snap["total_usd"]
    reached = daily_max is not None and spent >= daily_max
    if enforce and reached:
        raise BudgetExceededError(f"Budget quotidien atteint: {spent:.6f}$ / {daily_max}$")
    percent = round((spent / daily_max) * 100, 1) if daily_max else None
    return {
        "spent_usd": round(spent, 6),
        "daily_max_usd": daily_max,
        "percent": percent,
        "limit_reached": reached,
        "unpriced_requests": snap["unpriced_requests"],
        "estimated_requests": snap["estimated_requests"],
        "cost_incomplete": snap["cost_incomplete"],
        "warning": reached or snap["cost_incomplete"] or (
            percent is not None and warn_at is not None and percent >= warn_at
        ),
    }


def _check_budget(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return budget_status(cfg)


def _bounded(value: Any, default: float, lower: float, upper: float) -> float:
    try:
        if not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number):
                return max(lower, min(upper, number))
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def _attempts(cfg, resolved, messages, api_keys, stream, temperature, max_tokens, tools):
    """Réévalue le solde avant chaque envoi, y compris le démarrage différé d'un flux."""
    retry = cfg.get("retry", {})
    candidates = list(dict.fromkeys([resolved["primary"], *resolved.get("fallbacks", [])]))
    count = int(_bounded(retry.get("max_attempts"), 3, 1, 5))
    timeout = _bounded(retry.get("request_timeout_seconds"), 120, 1, 300)
    delays = retry.get("backoff_seconds")
    for attempt, candidate in enumerate(candidates[:count]):
        if attempt and isinstance(delays, list) and delays:
            delay = _bounded(delays[min(attempt - 1, len(delays) - 1)], 0, 0, 30)
            if delay:
                time.sleep(delay)
        _check_budget(cfg)
        kwargs = _build_completion_kwargs(
            model=candidate, messages=messages, api_keys=api_keys, stream=stream,
            temperature=temperature if temperature is not None else resolved.get("temperature"),
            max_tokens=max_tokens, tools=tools, timeout=timeout,
        )
        yield attempt, candidate, kwargs


def _check_provider_budget(error: Exception) -> None:
    # Les erreurs du fournisseur peuvent contenir en clair URL, corps et clé API.
    if isinstance(error, BudgetExceededError) or type(error).__name__ == "BudgetExceededError":
        raise BudgetExceededError("Plafond du fournisseur atteint.") from None


def _as_dict(response: Any) -> Dict[str, Any]:
    try:
        data = response.model_dump() if hasattr(response, "model_dump") else dict(response)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    raise RuntimeError("Réponse du fournisseur illisible.")


def chat(
    model: str,
    messages: List[Dict[str, Any]],
    api_keys: Optional[Dict[str, str]] = None,
    stream: bool = False,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
) -> Any:
    """
    Chat unifie avec fallback chain.

    - stream=False : retourne dict OpenAI ChatCompletion
    - stream=True  : retourne un generateur de chunks (format OpenAI delta)
    """
    if not is_vendor_ready():
        raise GatewayNotReadyError(
            "Gateway IA non initialise. Lancez l'installation via llm_installer."
        )

    import litellm  # import tardif: vendor doit etre pret
    litellm.drop_params = True  # tolere params non-supportes par le provider
    litellm.suppress_debug_info = True

    api_keys = api_keys or {}
    cfg = load_config()
    _check_budget(cfg)
    resolved = resolve_alias(model)
    limits = [_limit(cfg.get("budgets", {}).get("per_request_max_usd")),
              _limit(resolved.get("max_cost_usd"))]
    cap = min((n for n in limits if n is not None), default=None)
    if cap == 0:
        raise BudgetExceededError("Budget par requête nul.")
    attempts = _attempts(cfg, resolved, messages, api_keys, stream, temperature, max_tokens, tools)
    if stream:
        return _stream_with_tracking(attempts, cap)

    for attempt, candidate, kwargs in attempts:
        start = time.monotonic()
        try:
            response = litellm.completion(**kwargs)
        except Exception as exc:
            _check_provider_budget(exc)
            continue

        # Une réponse reçue peut déjà être facturée. Aucun repli après ce point.
        cost = _track_cost(candidate, response)
        _check_request_cost(cost, cap)
        response_dict = _as_dict(response)
        response_dict["_gateway"] = {
            "model_used": candidate,
            "attempt": attempt,
            "latency_ms": int((time.monotonic() - start) * 1000),
            "cost_usd": cost,
            "budget": budget_status(cfg, enforce=False),
        }
        return response_dict
    raise RuntimeError("Échec des modèles disponibles. Vérifiez le fournisseur et sa configuration.")


def _check_request_cost(cost: Optional[float], cap: Optional[float]) -> None:
    # Le prix n'est disponible qu'après exécution. La facturation reste possible.
    if cap is not None and cost is not None and cost > cap:
        raise BudgetExceededError("Coût de la requête supérieur au plafond après exécution.")


def _stream_with_tracking(attempts, cap) -> Generator[Dict[str, Any], None, None]:
    """Ne rejoue jamais un flux déjà commencé, même si le client se déconnecte."""
    from litellm import completion

    for _, model, kwargs in attempts:
        stream = None
        started = finished = False
        usage_chunk = None
        text = []
        size = 0
        try:
            stream = completion(**kwargs)
            for chunk in stream:
                started = True
                data = _as_dict(chunk)
                if data.get("usage"):
                    usage_chunk = chunk
                # Estimation de secours uniquement pour du texte complet et borné.
                choices = data.get("choices") or []
                if choices and text is not None:
                    delta = choices[0].get("delta") or {}
                    content = delta.get("content") or ""
                    if (len(choices) > 1 or delta.get("tool_calls") or delta.get("function_call")
                            or not isinstance(content, str) or size + len(content) > 65536):
                        text = None
                    elif content:
                        text.append(content)
                        size += len(content)
                yield data
            finished = True
        except Exception as exc:
            _check_provider_budget(exc)
            if started:
                raise RuntimeError("Flux du fournisseur interrompu.") from None
        finally:
            if stream is not None:
                with suppress(Exception):
                    stream.close()
            if started:
                estimate = None
                if finished and text and not kwargs.get("tools"):
                    estimate = (kwargs["messages"], "".join(text))
                cost = _track_cost(model, usage_chunk, estimate)
        if started:
            _check_request_cost(cost, cap)
            return
    raise RuntimeError("Aucun flux disponible auprès des fournisseurs.")


def _track_cost(model: str, response: Any, estimate=None) -> Optional[float]:
    """Enregistre le coût calculé, estimé ou inconnu sans masquer les échecs de tarif."""
    import litellm

    sources = []
    if response is not None:
        sources.append({"completion_response": response})
    if estimate is not None:
        sources.append({"model": model, "messages": estimate[0], "completion": estimate[1]})
    for source in sources:
        try:
            raw = litellm.completion_cost(**source)
            cost = float(raw)
            if not isinstance(raw, bool) and math.isfinite(cost) and cost >= 0:
                _budget.add(model, cost, estimated="completion" in source)
                return cost
        except Exception:
            continue
    _budget.add(model, None)
    return None


def get_budget() -> Dict[str, Any]:
    cfg = load_config()
    snap = _budget.snapshot()
    snap["limits"] = cfg.get("budgets", {})
    return snap


def health() -> Dict[str, Any]:
    return {
        "vendor_ready": is_vendor_ready(),
        "config_loaded": CONFIG_PATH.exists(),
        "aliases": list(load_config().get("aliases", {}).keys()),
    }
