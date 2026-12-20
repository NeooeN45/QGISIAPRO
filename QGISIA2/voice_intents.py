"""Conservative FR/EN parsing of single cartographic commands.

This is a deterministic intent hint, not an authorization or an executor.
Buffer distances are returned only when unambiguous and expressed in metres
or kilometres. The caller must still check target, CRS, permissions and
confirmation as appropriate before mutating a project.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation


VALID_ACTIONS = {
    "add_basemap",
    "compute_ndvi",
    "buffer",
    "load_satellite",
    "export_layout",
}

# Fail closed on oversized text and on unsupported distance scales.
_MAX_TEXT_CHARS = 4096
_MIN_DISTANCE_METRES = Decimal("0.001")
_MAX_DISTANCE_METRES = Decimal("1000000")

_TERMS = {
    "buffer": re.compile(r"\b(?:buffers?|zones?\s+tampons?|tampons?|proximity\s+zones?)\b"),
    "compute_ndvi": re.compile(r"\b(?:ndvi|indices?\s+de\s+vegetation)\b"),
    "add_basemap": re.compile(r"\b(?:basemaps?|base\s+maps?|fonds?\s+de\s+carte|fonds?\s+cartographiques?)\b"),
    "load_satellite": re.compile(r"\b(?:satellites?|orthophotos?|orthophotographies?|orthomosaics?)\b"),
    "export_layout": re.compile(r"\b(?:layouts?|mises?\s+en\s+page|pdf)\b"),
}

# A noun mention is insufficient. Support positive imperative/action verbs
# and the concise "buffer 500 m" form, without treating explanations as actions.
_ACTION_VERB = re.compile(
    r"\b(?:cre(?:e|es|ez|er|ons)|fais|faites|faire|fass(?:e|es|iez|ions)|genere[rz]?|construis|construire|"
    r"calcule[rz]?|ajoute[rz]?|charge[rz]?|importe[rz]?|affiche[rz]?|"
    r"exporte[rz]?|applique[rz]?|dessine[rz]?|"
    r"create|make|generate|build|compute|calculate|add|load|import|display|export|apply|draw)\b"
)

_POLITE_PREFIX = re.compile(
    r"^(?:please|stp|s'il\s+(?:te|vous)\s+plait|"
    r"(?:can|could|would)\s+you|"
    r"(?:peux|pourrais|veux)[ -]tu|(?:pouvez|pourriez|voulez)[ -]vous|"
    r"je\s+(?:veux|voudrais|souhaite)\s+que\s+(?:tu|vous)|"
    r"j'aimerais\s+que\s+(?:tu|vous))\b[ ,:-]*"
)
_BUFFER_COMMAND = re.compile(
    r"^(?:buffer|tampon|zone\s+tampon)\b"
    r"(?:$|\s+(?:[0-9.,]|(?:the|this|these|de|of|around|autour)\b))"
)
_NON_ACTION = re.compile(
    r"\b(?:ne|pas|jamais|sans|aucun(?:e|s|es)?|ni|evite[rz]?|interdit|"
    r"not|never|without|avoid|no|cannot|"
    r"what|why|how|meaning|define|definition|explain|explanation|describe|describes|compare|"
    r"explique[rz]?|decri(?:s|re|vez)|definition|signification|"
    r"pourquoi|comment|quand|exemple|example|"
    r"hypothetiquement|hypothetically|supposons|suppose|imagine|"
    r"maybe|perhaps|peut[ -]etre|si|if)\b|\b(?:n'|don'?t\b|doesn'?t\b|"
    r"didn'?t\b|can't\b|won't\b|wouldn't\b|qu'est[- ]ce\b)"
)
_SEQUENCE = re.compile(r"\b(?:then|afterwards|puis|ensuite|ainsi\s+que)\b|[;\n]")
_ALTERNATIVE = re.compile(r"\b(?:or|ou|either|soit|versus)\b")
_AMBIGUOUS_SCALE = re.compile(
    r"\b(?:scale|echelle|diameter|diametre|width|wide|largeur|"
    r"approximately|approx|roughly|environ|approximativement|"
    r"at\s+least|at\s+most|up\s+to|more\s+than|less\s+than|minimum|maximum|between|"
    r"au\s+moins|au\s+plus|plus\s+de|moins\s+de|entre|"
    r"one[ -]sided|single[ -]sided|inward|inside|interieur|un\s+seul\s+cote|"
    r"dissolv(?:e|ed)|dissous|dissoudre|fusionne[rz]?|segments?|"
    r"square|squared|cubic|cube|carre(?:e|es|s)?|"
    r"percent|pourcent|degrees?|degres?)\b|[%<>≤≥]"
)
_NUMBER = re.compile(r"(?:[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)")
_UNIT = re.compile(r"\s*(km|kilomet(?:re|er)s?|m|met(?:re|er)s?)(?![\w/])")


def _normalise(text: str) -> str:
    # Accents/case are linguistic variants, not different actions. Unicode
    # compatibility normalization also handles non-breaking spaces and m² -> m2
    # (the latter is intentionally NOT accepted as a linear distance).
    value = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in value if not unicodedata.combining(char)).replace("’", "'")


def _extract_distance(text: str) -> int | float | None:
    """Return one finite positive distance in metres, or None to clarify.

    No guessed units, thousands separators, ranges, scientific notation,
    angular/imperial/area units, diameters, or ambiguous decimal grouping.
    """
    if _AMBIGUOUS_SCALE.search(text) or _ALTERNATIVE.search(text):
        return None

    # Count ALL numeric expressions: this prevents accidentally interpreting
    # the last part of "1 500 m", a range or a scale/reference as a distance.
    # Any additional user numeric content is conservatively left to clarification.
    numbers = list(_NUMBER.finditer(text))
    if len(numbers) != 1:
        return None

    match = numbers[0]
    raw = match.group()
    if len(raw) > 24 or raw.startswith(","):
        return None
    prior = text[:match.start()].rstrip()
    # Do not silently drop a minus sign or parse a fraction/scientific literal.
    if prior and (prior[-1] in "+-−–—.,/" or prior[-1].isdigit()):
        return None
    if match.start() and text[match.start() - 1].isalnum():
        return None
    unit = _UNIT.match(text, match.end())
    if not unit:
        return None
    # m / s and similar unsupported composite units must not become metres.
    if text[unit.end():].lstrip().startswith(("/", "^", "*")):
        return None
    if re.search(r"\b(?:about|around|approx(?:imately)?|environ)\s*$", prior):
        return None
    raw = raw.replace(",", ".")
    # Between 1,000 and 1.000, the intended value is ambiguous in bilingual
    # input. Reject potential grouping rather than selecting a locale silently.
    if "." in raw:
        integral, fraction = raw.split(".", 1)
        if len(fraction) > 6:
            return None
        if len(fraction) == 3 and 1 <= len(integral) <= 3 and integral.strip("0"):
            return None
    try:
        metres = Decimal(raw)
    except InvalidOperation:
        return None
    if unit.group(1).startswith("k"):
        metres *= 1000
    if not _MIN_DISTANCE_METRES <= metres <= _MAX_DISTANCE_METRES:
        return None
    if metres == metres.to_integral_value():
        return int(metres)
    return float(metres)


def parse_intent(text: str) -> dict[str, str | dict[str, int | float]]:
    """Return exactly {action, params}.

    Negative, informational, hypothetical and multi-action requests return
    unknown. An affirmative single buffer request with an unresolved or
    out-of-range distance returns buffer + empty params (clarify, never
    execute). Distances use metres and are integers or floats, never strings.
    """
    unknown: dict[str, str | dict[str, int | float]] = {"action": "unknown", "params": {}}
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT_CHARS:
        return unknown
    lowered = _normalise(text).strip()
    if len(lowered) > _MAX_TEXT_CHARS or _NON_ACTION.search(lowered) or _SEQUENCE.search(lowered):
        return unknown

    actions = [name for name, terms in _TERMS.items() if terms.search(lowered)]
    if len(actions) != 1:
        return unknown
    action = actions[0]
    # Require command-shaped wording; merely mentioning "buffer" or a
    # cartographic verb somewhere in a descriptive sentence is insufficient.
    command = lowered
    while True:
        prefix = _POLITE_PREFIX.match(command)
        if not prefix:
            break
        command = command[prefix.end():]
    if not _ACTION_VERB.match(command) and not (action == "buffer" and _BUFFER_COMMAND.match(command)):
        return unknown
    # Do not silently execute one sentence of a larger request. Decimal
    # punctuation and final sentence punctuation are the only exceptions.
    body = command.rstrip(".!? ")
    if re.search(r"[.,](?![0-9])|[!?]", body):
        return unknown
    # Alternative actions need clarification; where the sole cartographic
    # intent is a buffer, keep the hint but never produce a distance.
    if _ALTERNATIVE.search(lowered) and action != "buffer":
        return unknown
    if re.search(r"\b(?:and|et)\b", lowered):
        # Conservatively avoid executing only one clause/target of a compound
        # request. Coordinate conjunctions can be handled by the full agent.
        return unknown

    params: dict[str, int | float] = {}
    if action == "buffer":
        distance = _extract_distance(lowered)
        if distance is not None:
            params["distance"] = distance
    return {"action": action, "params": params}


def list_actions() -> list[str]:
    """Liste les actions cartographiques reconnues (contrat inchangé)."""
    return sorted([*VALID_ACTIONS, "unknown"])
