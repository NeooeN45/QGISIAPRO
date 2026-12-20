"""One in-memory transcript per plugin server, shared by QGIS and the browser.

Only the HTTP handler starts/resumes a turn. It reserves a slot with apply()
before calling QGIS or an LLM, then calls finish() exactly once, even on error.
Neither the lock nor a client-supplied transcript crosses that execution boundary.
"""
from __future__ import annotations

import copy
import json
import re
import threading
import time
from collections import OrderedDict

MAX_CHATS = 12
MAX_TURNS = 64
MAX_TEXT = 8192
MAX_RESULT_BYTES = 64 * 1024
MAX_CHAT_BYTES = 384 * 1024
MAX_RECEIPTS = 4096
MAX_HISTORY_CHARS = 24000
MAX_HISTORY_PAIRS = 12
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}")
_SECRET = re.compile(
    r"(?i)(?:\b(?:nvapi-|sk-|AIza|ghp_|hf_|eyJ)[a-z0-9_.-]{8,}"
    r"|\bbearer\s+\S+|\b(?:api[_-]?key|access[_-]?token|password|authorization)[\"']?\s*[:=]\s*\S+)"
)
_FIELDS = {"new": set(), "select": set(), "delete": set(), "draft": {"draft"},
           "start": {"request_id", "query"}, "respond": {"request_id", "selected_option"}}
_TEXT_FIELDS = ("status", "reason", "engine", "action", "model", "answer", "content", "message",
                "summary", "final_answer", "text", "error", "report_markdown")
# Only aggregate fields produced by the local QGIS workflows may cross the bridge.
_EVIDENCE = frozenset("""
    ok status count truncated layer layer_id features input_features distance_m crs distance_model
    temporary before after added removed unchanged geometry_only properties_only geometry_and_properties
    type_changed compared excluded_geopackage_fid total inspected invalid empty unchecked
    fields_with_gaps incomplete filtered crs_known
""".split())


class SessionError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value) or _SECRET.search(value):
        raise SessionError(400, "Identifiant de discussion ou de demande invalide.")
    return value


def _text(value, *, blank=False):
    if not isinstance(value, str) or not (blank or value.strip()) or len(value) > MAX_TEXT:
        raise SessionError(400, "Texte absent ou trop long.")
    if "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise SessionError(400, "Texte invalide.")
    if _SECRET.search(value):
        raise SessionError(400, "Ne collez pas de secret dans la conversation.")
    return value


def _size(data):
    return len(json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _evidence(data, root=True):
    out = {}
    for key in _EVIDENCE.intersection(data):
        value = data[key]
        if value is None or type(value) in (bool, float, int, str):
            out[key] = value
    if root:
        for key in ("counts", "schema", "audit"):
            if isinstance(data.get(key), dict):
                out[key] = _evidence(data[key], False)
        reasons = data.get("review_reasons")
        if isinstance(reasons, list):
            out["review_reasons"] = [s for s in reasons[:32] if isinstance(s, str)]
    return out


def _public_result(result):
    """Never copy provider envelopes, traces, headers, raw tool data or credentials."""
    if not isinstance(result, dict):
        raise ValueError
    out = {k: result[k] for k in _TEXT_FIELDS if isinstance(result.get(k), str)}
    for k in ("iterations", "model_calls", "tool_calls"):
        if type(result.get(k)) is int:
            out[k] = result[k]
    if isinstance(result.get("evidence"), dict):
        out["evidence"] = _evidence(result["evidence"])
    if result.get("paused") is True or out.get("status") == "paused":
        opts = result.get("options")
        if not isinstance(opts, list) or not 1 <= len(opts) <= 40:
            raise ValueError
        # The local and model backends require byte-exact selection labels.
        opts = [_text(label) for label in opts]
        if len(set(opts)) != len(opts):
            raise ValueError
        out.update(status="paused", paused=True, session_id=_identifier(result.get("session_id")),
                   question=_text(result.get("question")), options=opts)
    if not any(out.get(k) for k in ("content", "message", "answer", "final_answer", "text",
                                    "question", "error", "summary", "report_markdown")):
        raise ValueError
    if "error" in out:
        out.setdefault("status", "failed")
    if _size(out) > MAX_RESULT_BYTES:
        raise ValueError
    serialized = json.dumps(out, ensure_ascii=False)
    if _SECRET.search(serialized) or "Traceback (most recent call last)" in serialized:
        raise ValueError
    return out


class SpatialSessions:
    def __init__(self, *, ttl=12 * 3600, clock=time.monotonic):
        self._clock = clock
        self._ttl = ttl
        self._lock = threading.Lock()
        self._version = 0
        self._active = None
        self._chats = {}
        self._touched = {}
        # A deleted conversation must not turn a retried write into a fresh request.
        self._receipts = OrderedDict()

    def clear(self):
        """Invalidate open clients and discard every transcript on project change."""
        with self._lock:
            self._chats.clear()
            self._touched.clear()
            self._active = None
            self._version += 1
            return self._state()

    def touch(self):
        """Invalidate stale clients when the server changes providers."""
        with self._lock:
            self._expire(self._clock())
            self._version += 1
            return self._state()

    def expire_pauses(self, ids):
        """Retire unresolved choices once their server-side context is gone."""
        with self._lock:
            changed = False
            for chat in self._chats.values():
                turns = chat["turns"]
                if not turns:
                    continue
                pending = turns[-1]["result"]
                if pending and pending.get("paused") and pending["session_id"] in ids:
                    turns[-1]["result"] = {
                        "status": "failed", "reason": "clarification_expired",
                        "content": pending["question"] + " Ce choix a expiré. Relancez la demande.",
                    }
                    changed = True
            if changed:
                self._version += 1

    def _remove(self, cid):
        del self._chats[cid], self._touched[cid]
        if cid == self._active:
            self._active = next(reversed(self._chats), None)

    def _expire(self, now):
        for cid, last in list(self._touched.items()):
            if now - last >= self._ttl:
                self._remove(cid)
                self._version += 1
        while self._receipts and now - next(iter(self._receipts.values())) >= self._ttl:
            self._receipts.popitem(last=False)

    def _state(self):
        return {"version": self._version, "active": self._active,
                "conversations": copy.deepcopy(list(self._chats.values()))}

    def snapshot(self, since=None):
        """Polling is read-only and does not keep inactive conversations alive."""
        with self._lock:
            self._expire(self._clock())
            if type(since) is int and since == self._version:
                return {"version": self._version}
            return self._state()

    def apply(self, payload):
        if not isinstance(payload, dict):
            raise SessionError(400, "Requête de discussion invalide.")
        op = payload.get("action")
        if not isinstance(op, str) or op not in _FIELDS or set(payload) != _FIELDS[op] | {"action", "id", "version"}:
            raise SessionError(400, "Action ou champs de discussion non autorisés.")
        cid = _identifier(payload["id"])
        version = payload["version"]
        if type(version) is not int or version < 0:
            raise SessionError(400, "Version invalide.")
        with self._lock:
            now = self._clock()
            self._expire(now)
            if version != self._version:
                raise SessionError(409, "La discussion a changé. Actualisez-la avant de continuer.")
            chat = self._chats.get(cid)
            if chat is None:
                if op not in ("new", "start") and not (op == "draft" and self._active is None):
                    raise SessionError(404, "Discussion expirée ou inconnue.")
                if len(self._chats) >= MAX_CHATS:
                    raise SessionError(409, "Supprimez une ancienne discussion avant d’en créer une autre.")
                chat = {"id": cid, "draft": "", "turns": []}
            elif op == "new":
                raise SessionError(409, "Cette discussion existe déjà.")
            turns = chat["turns"]
            if op in ("start", "respond", "delete") and turns and turns[-1]["result"] is None:
                raise SessionError(409, "Une demande est déjà en cours dans cette discussion.")
            if op == "delete":
                self._remove(cid)
            else:
                if op == "draft":
                    chat["draft"] = _text(payload["draft"], blank=True)
                if op in ("start", "respond"):
                    self._reserve(chat, op, payload, now)
                self._chats[cid] = chat
                self._touched[cid] = now
                self._active = cid
            self._version += 1
            return self._state()

    def _reserve(self, chat, op, payload, now):
        rid = _identifier(payload["request_id"])
        turns = chat["turns"]
        if rid in self._receipts or any(t["request_id"] == rid for t in turns):
            raise SessionError(409, "Cette demande a déjà été reçue.")
        if len(self._receipts) >= MAX_RECEIPTS:
            raise SessionError(429, "Trop de demandes récentes. Réessayez plus tard.")
        if op == "respond":
            pending = turns[-1]["result"] if turns else {}
            if not pending.get("paused"):
                raise SessionError(409, "Aucune clarification en attente.")
            query = _text(payload["selected_option"])
            if query not in pending["options"]:
                raise SessionError(400, "Sélectionnez une des réponses proposées.")
        else:
            query = _text(payload["query"])
        turn = {"request_id": rid, "query": query, "result": None}
        # Reserve enough space to commit a result even if other chats are busy.
        if len(turns) >= MAX_TURNS or _size(turns) + _size(turn) + MAX_RESULT_BYTES > MAX_CHAT_BYTES:
            raise SessionError(409, "Discussion pleine. Ouvrez une nouvelle discussion.")
        self._receipts[rid] = now
        turns.append(turn)
        if op == "start":
            chat["draft"] = ""

    def finish(self, id, request_id, result):
        """Complete a reserved turn, independent of which client is now active."""
        cid = _identifier(id)
        rid = _identifier(request_id)
        try:
            public = _public_result(result)
        except (ValueError, TypeError, OverflowError):
            # A malformed response must not leave the write pending or suggest retry.
            public = {"status": "review", "reason": "unavailable_result",
                      "content": "Réponse indisponible. Vérifiez le projet avant toute nouvelle tentative."}
        with self._lock:
            now = self._clock()
            self._expire(now)
            turns = self._chats.get(cid, {}).get("turns")
            if not turns or turns[-1]["request_id"] != rid or turns[-1]["result"] is not None:
                raise SessionError(409, "Demande expirée, déjà terminée ou inconnue.")
            turns[-1]["result"] = public
            self._touched[cid] = now
            self._version += 1
            return self._state()

    def history(self, id, since=0):
        """Complete pairs after skipping 'since' turns, e.g. on provider changes."""
        cid = _identifier(id)
        if type(since) is not int or since < 0:
            raise SessionError(400, "Décalage d’historique invalide.")
        with self._lock:
            self._expire(self._clock())
            if cid not in self._chats:
                raise SessionError(404, "Discussion expirée ou inconnue.")
            remaining = MAX_HISTORY_CHARS
            messages = []
            for t in reversed(self._chats[cid]["turns"][since:]):
                result = t["result"]
                if not result or result.get("status") == "failed" or result.get("error"):
                    continue
                reply = next((result[x] for x in ("content", "question", "answer", "final_answer",
                                                  "text", "message", "summary") if result.get(x)), "")
                if not reply:
                    continue
                remaining -= len(t["query"]) + len(reply)
                if remaining < 0 or len(messages) >= 2 * MAX_HISTORY_PAIRS:
                    break
                messages.extend([{"role": "assistant", "content": reply},
                                 {"role": "user", "content": t["query"]}])
            return messages[::-1]
