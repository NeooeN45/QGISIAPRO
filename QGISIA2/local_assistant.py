"""Small, deterministic workflows for the chat bridge. No model or Qt imports."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import OrderedDict

from .delivery_report import delivery_note
from .voice_intents import parse_intent

# A strict grammar keeps questions, conditional requests and multi-action commands
# from being silently reduced to an operation on the wrong layer.
_DIST = r"(?:\d+(?:[,.]\d+)?\s*(?:kilom[eè]t(?:re|er)s?|m[eè]t(?:re|er)s?|km|m))"
_VERB = r"(?:(?:crée|créer|cree|creer|fais|génère|ajoute|create|make|add)\s+)?(?:(?:un|une|a)\s+)?"
_BUF = r"(?:zone\s+tampon|tampon|buffer)"
_TARGET = r"(?:autour (?:de |des |du |d[’'])|sur |around |for |on |of )"
_LAYER = r"(?:(?:la |the )?(?:couche|layer)\s+)?"
_BUFFER = re.compile(
    _VERB + rf"(?:{_BUF}\s+(?:(?:de|of)\s+)?{_DIST}|{_DIST}\s+{_BUF})"
    + rf"(?:\s+{_TARGET}{_LAYER}(.+))?", re.I
)
_AUDIT = re.compile(
    r"(?:diagnostique|audit[e]?|diagnostic(?: de)?|vérifie|verifie|contrôle|controle|check|inspect)"
    r"(?:\s+(?:(?:la|les|mes|the)\s+)?(?:couche\s+|layer\s+)?(.+?))?"
    r"(?:\s+avant livraison)?", re.I
)
_COMPARE = re.compile(
    r"(?:compare|comparer)\s+(?:les couches |the layers )?(.+?)\s+"
    r"(?:et|avec|à|and|with|to|vs\.?)\s+(.+?)"
    r"(?:\s+(?:par|sur|via|avec la clé|avec le champ|by|using|on)\s+(.+))?", re.I
)
_LIST = re.compile(
    r"(?:(?:liste|affiche|montre)(?:-moi)? (?:les |mes )?couches(?: du projet)?|"
    r"quelles (?:sont les )?couches(?: sont chargées)?|(?:list|show) (?:my |the )?(?:project )?layers)", re.I
)
_HINT = re.compile(r"^(?:" + _VERB + _BUF + r"\b|" + _VERB + _DIST + r"\s+" + _BUF + r"\b)", re.I)


def _clean(text):
    return text.strip(' \t«»"“”').strip()


def plan_request(query):
    """Return None only when this isn't a supported local request."""
    if not isinstance(query, str) or not query.strip() or len(query) > 1024:
        return None
    text = " ".join(query.split()).rstrip(".!")
    polite = re.match(r"^(?:peux-tu|pourrais-tu|pouvez-vous|can you|could you|please)\s+", text, re.I)
    if polite:
        text = text[polite.end():].rstrip("?").strip()
    if _LIST.fullmatch(text.rstrip("?").strip()):
        return {"action": "catalog"}
    if text.endswith("?"):
        return None
    delivery = re.fullmatch(
        r"(?:prépare (?:le |un )?bilan(?: de livraison)?|contrôle la livraison|vérifie la livraison)"
        r"\s+(?:de )?(.+?)\s+(?:vers|à|→)\s+(.+?)(?:\s+(?:par|via|avec la clé)\s+(.+))?", text, re.I)
    match = delivery or _COMPARE.fullmatch(text)
    if match:
        before, after, key = (_clean(v or "") for v in match.groups())
        return {"action": "compare", "before": before, "after": after, "key": key, "delivery": bool(delivery)}
    match = _AUDIT.fullmatch(text)
    if match:
        return {"action": "audit", "target": _clean(match[1] or "")}
    match = _BUFFER.fullmatch(text)
    if match:
        # Parse the distance separately from numbers occurring in layer names.
        if match[1] and re.search(r"\b(?:puis|ensuite|et|ou|and|then|or|si|if)\b|[;?]", match[1], re.I):
            return {"action": "clarify_task"}
        command = text[:match.start(1)] if match[1] else text
        intent = parse_intent(command)
        distance = intent["params"].get("distance")
        if intent["action"] == "buffer" and distance and distance > 0:
            return {"action": "buffer", "target": _clean(match[1] or ""), "distance": distance}
    if _HINT.match(text):
        return {"action": "clarify_distance"}
    return None


def _result(status, content, action, **extra):
    return {"status": status, "content": content, "engine": "local", "action": action,
            "model_calls": 0, "iterations": 0, "trace": [], **extra}


def _decode(value):
    return json.loads(value) if isinstance(value, str) else value


def _checked_counts(report):
    counts = report["counts"]
    fields = ("geometry_only", "properties_only", "geometry_and_properties",
              "unchanged", "added", "removed", "before", "after")
    if any(type(counts[k]) is not int or counts[k] < 0 for k in fields):
        raise ValueError("invalid counts")
    common = sum(counts[k] for k in fields[:4])
    if common + counts["added"] != counts["after"] or common + counts["removed"] != counts["before"]:
        raise ValueError("inconsistent comparison")
    return counts


def _audit(diag, layer):
    if diag["layerId"] != layer["id"] or diag["layerType"] != "vector":
        raise ValueError("wrong source")
    total, seen = diag["featureCount"], diag["sampledFeatureCount"]
    bad, empty, unchecked = (diag[k] for k in ("invalidGeometryCount", "emptyGeometryCount",
                                             "uncheckedGeometryCount"))
    if type(total) is not int or any(type(n) is not int or n < 0 for n in (seen, bad, empty, unchecked)):
        raise ValueError("missing counts")
    if bad + empty + unchecked > seen:
        raise ValueError("inconsistent counts")
    incomplete = diag["isSampled"] or seen != total or unchecked > 0
    sparse = sum(f["nullCount"] > 0 for f in diag["fieldDiagnostics"])
    filtered = bool(diag["subsetString"])
    evidence = dict(total=total if total >= 0 else None, inspected=seen,
                    invalid=bad, empty=empty, unchecked=unchecked, fields_with_gaps=sparse,
                    incomplete=incomplete, filtered=filtered, crs_known=bool(diag["crs"]))
    summary = (f"Entités contrôlées : {seen} sur {total if total >= 0 else 'un total inconnu'}. "
               f"Géométries invalides : {bad}, vides : {empty}, non vérifiées : {unchecked}. "
               f"Champs avec des valeurs manquantes : {sparse}.")
    if filtered:
        summary += " Un filtre de couche est actif."
    if incomplete:
        summary += " Contrôle partiel. Vérifie la couche entière avant livraison."
    if not diag["crs"]:
        summary += " Système de coordonnées inconnu."
    if not seen:
        summary += " Aucune entité vérifiable."
    status = "review" if (bad or empty or sparse or filtered or incomplete or not seen or not diag["crs"]) else "completed"
    return _result(status, summary, "audit", evidence=evidence)


class LocalAssistant:
    """One bounded clarification store per QGIS bridge, with single-use choices."""
    def __init__(self, bridge_call):
        self.call = bridge_call
        self.pending = OrderedDict()
        self.lock = threading.Lock()

    def _ask(self, plan, slot, choices, question):
        if not choices or len(choices) > 40:
            return _result("needs_input", question + " Précise le nom exact.", plan["action"])
        sid = "local-" + uuid.uuid4().hex
        with self.lock:
            while self.pending and (len(self.pending) >= 32 or next(iter(self.pending.values()))[0] <= time.monotonic()):
                self.pending.popitem(last=False)
            self.pending[sid] = (time.monotonic() + 300, plan.copy(), slot, choices)
        return _result("paused", question, plan["action"], paused=True, session_id=sid,
                       question=question, options=list(choices))

    def resume(self, sid, choice):
        with self.lock:
            state = self.pending.get(sid)
            if not state or state[0] <= time.monotonic():
                self.pending.pop(sid, None)
                return {"status": "failed", "error": "Choix expiré ou déjà utilisé."}
            _, plan, slot, choices = state
            if not isinstance(choice, str) or choice not in choices:
                return {"status": "failed", "error": "Option inconnue."}
            self.pending.pop(sid)
        plan[slot] = choices[choice]
        return self.run(plan)

    def run(self, plan):
        try:
            return self._run(plan.copy())
        except TimeoutError:
            return _result("review", "Délai dépassé. Vérifie le projet avant toute nouvelle tentative.",
                           plan["action"], reason="timeout")
        except Exception:
            return _result("failed", "Résultat QGIS non vérifiable. Contrôle les couches et réessaie.",
                           plan["action"], reason="unverified_result")

    def _run(self, plan):
        action = plan["action"]
        if action == "clarify_task":
            return _result("needs_input", "Indique une seule couche pour cette opération.", action)
        if action == "clarify_distance":
            return _result("needs_input", "Indique une seule distance positive, par exemple « Crée un tampon de 50 m autour de Routes ».", action)
        catalog = _decode(self.call("getLayersCatalog"))
        if not isinstance(catalog, list):
            raise ValueError("missing catalog")
        if action == "catalog":
            names = [str(x["name"]) for x in catalog]
            return _result("completed", f"{len(names)} couches dans le projet. " + ", ".join(names[:50]),
                           action, evidence={"count": len(names), "truncated": len(names) > 50})
        vectors = [x for x in catalog if x["type"] == "vector" and x["id"]]
        if not vectors:
            return _result("needs_input", "Charge une couche vectorielle dans le projet.", action)
        for label in (("before", "after") if action == "compare" else ("target",)):
            slot = label + "_id"
            if slot in plan:
                matches = [x for x in vectors if x["id"] == plan[slot]]
                if len(matches) != 1:
                    return _result("failed", "La couche choisie a changé. Relance la demande.", action)
                continue
            name = plan[label].casefold()
            matches = [x for x in vectors if not name or name == x["name"].casefold()]
            if len(matches) != 1:
                question = {"before": "Quelle est la version initiale ?", "after": "Quelle est la nouvelle version ?",
                            "target": "Quelle couche veux-tu utiliser ?"}[label]
                options = {f"{i}. {x['name']} · {x['crs']} · {x['featureCount']} entités": x["id"]
                           for i, x in enumerate(matches or vectors, 1)}
                return self._ask(plan, slot, options, question)
            plan[slot] = matches[0]["id"]
        if action == "compare":
            before, after = plan["before_id"], plan["after_id"]
            if before == after:
                return _result("needs_input", "Choisis deux couches distinctes.", action)
            if not plan["key"]:
                common = set(self.call("getLayerFields", before)) & set(self.call("getLayerFields", after))
                if not common:
                    return _result("needs_input", "Aucun champ commun pour identifier les entités.", action)
                return self._ask(plan, "key", {k: k for k in sorted(common) if k},
                                 "Quel champ identifie chaque entité dans les deux versions ?")
            report = _decode(self.call("compareLayerVersions", before, after, plan["key"]))
        elif action == "audit":
            diag = _decode(self.call("getLayerDiagnostics", plan["target_id"]))
            return _audit(diag, matches[0])
        elif action == "buffer":
            report = _decode(self.call("bufferLayer", plan["target_id"], str(plan["distance"]), ""))
        else:
            raise ValueError("unknown plan")
        if report["ok"] is not True:
            return _result("failed", report["error"], action, reason=report["code"])
        if action == "compare":
            c = _checked_counts(report)
            if report["status"] not in ("completed", "review"):
                raise ValueError("unknown status")
            summary = (f"Entités : {c['before']} → {c['after']}. Ajouts : {c['added']}, suppressions : {c['removed']}, "
                       f"inchangées : {c['unchanged']}. Modifications de géométrie seule : {c['geometry_only']}, "
                       f"d’attributs seuls : {c['properties_only']}, des deux : {c['geometry_and_properties']}. "
                       "Comparaison exacte des géométries et des champs communs.")
            if report["status"] == "review":
                summary += " Vérifie les écarts avant livraison."
            if "active_filter" in report["review_reasons"]:
                summary += " Un filtre restreint la comparaison."
            if "edit_session" in report["review_reasons"]:
                summary += " Une couche est en cours de modification."
            schema = report["schema"]
            if schema.get("excluded_geopackage_fid"):
                summary += " Les numéros techniques fid sont exclus."
            if "technical_key" in report["review_reasons"]:
                summary += " Assure-toi que les numéros techniques fid n’ont pas changé lors de l’export."
            if any(schema[k] for k in ("added", "removed", "type_changed")):
                summary += (f" Champs ajoutés {schema['added']}, retirés {schema['removed']}, "
                            f"avec un type modifié {schema['type_changed']}.")
            if plan.get("delivery"):
                diag = _decode(self.call("getLayerDiagnostics", after))
                audit = _audit(diag, {"id": after})
                if audit["evidence"]["total"] != c["after"]:
                    return _result("review", "La couche a changé entre les deux contrôles. Relance le bilan.",
                                   action, reason="layer_changed")
                report["audit"] = audit["evidence"]
                summary += " Nouvelle version. " + audit["content"]
                if audit["status"] == "review":
                    report["status"] = "review"
                    report["review_reasons"].append("audit_attention")
                return _result(report["status"], summary, "delivery", evidence=report,
                               report_markdown=delivery_note(report))
            return _result(report["status"], summary, action, evidence=report)
        # Re-read QGIS instead of relying on the creation acknowledgement.
        live = [x for x in _decode(self.call("getLayersCatalog")) if x["id"] == report["layer_id"]]
        if (len(live) != 1 or live[0]["id"] in {x["id"] for x in catalog}
                or live[0]["type"] != "vector" or live[0]["crs"] != report["crs"]
                or live[0]["featureCount"] != report["features"] or report["features"] <= 0
                or report["features"] != report["input_features"] or report["distance_m"] != plan["distance"]):
            return _result("review", "Impossible de confirmer la sortie temporaire. Vérifie le projet.",
                           action, reason="unverified_output")
        return _result("completed", f"Tampon temporaire de {report['distance_m']:g} m créé. "
                       f"Entités vérifiées : {report['features']} ({report['crs']}). Source inchangée.",
                       action, evidence=report)
