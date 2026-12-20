"""Fail-closed, ID-only, planar metric buffer for QgisBridge.

This is a non-destructive operation on a projected CRS whose unit is metres.
It does not automatically reproject or claim geodesic ground-distance accuracy.
Call on QGIS's main thread. A successful result registers one temporary,
2-D MultiPolygon layer; the source layers are never edited or removed. No
output layer is registered until all features and attributes have been checked.
"""
from __future__ import annotations

import math
import re

SEGMENTS_PER_QUADRANT = 12
MAX_INPUT_FEATURES = 100_000
WRITE_BATCH_SIZE = 256


class _BufferFailure(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str):
    raise _BufferFailure(code, message)


def _load_core():
    # Lazy import lets the preflight/result contract run against offline doubles.
    from qgis import core
    return core


def _parse_distance(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        _fail("INVALID_DISTANCE", "Distance en mètres strictement positive requise.")
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
            _fail("INVALID_DISTANCE", "Distance en mètres strictement positive requise.")
        value = text
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        _fail("INVALID_DISTANCE", "Distance en mètres strictement positive requise.")
    if not math.isfinite(result) or result <= 0:
        _fail("INVALID_DISTANCE", "Distance en mètres strictement positive et finie requise.")
    return result


def _enum(core, modern_enum, member, legacy_type, legacy_member):
    """The enum names moved from QgsUnitTypes/QgsWkbTypes in QGIS 3."""
    modern = getattr(getattr(core, "Qgis", None), modern_enum, None)
    value = getattr(modern, member, None)
    if value is not None:
        return value
    value = getattr(getattr(core, legacy_type, None), legacy_member, None)
    if value is None:
        _fail("QGIS_API_UNAVAILABLE", "Enum QGIS requise indisponible.")
    return value


def _metric_crs(core, layer):
    crs = layer.crs()
    if crs is None or not crs.isValid():
        _fail("UNKNOWN_CRS", "SCR source inconnu ou invalide : définissez-le avant le buffer.")
    if crs.isGeographic():
        _fail("NON_METRIC_CRS", "SCR géographique : reprojetez explicitement la couche vers un SCR projeté adapté en mètres.")
    meters = _enum(core, "DistanceUnit", "Meters", "QgsUnitTypes", "DistanceMeters")
    if crs.mapUnits() != meters:
        _fail("NON_METRIC_CRS", "Les unités du SCR source ne sont pas des mètres.")

    # Geographic false + metre units alone also matches geocentric/vertical
    # CRSs. QGIS >= 3.34 exposes the CRS type directly; older releases expose
    # WKT, from which we require a positive projected CRS root declaration.
    crs_types = getattr(getattr(core, "Qgis", None), "CrsType", None)
    projected = getattr(crs_types, "Projected", None)
    to_wkt = getattr(crs, "toWkt", None)
    if projected is not None and callable(getattr(crs, "type", None)):
        allowed_types = [projected]
        derived = getattr(crs_types, "DerivedProjected", None)
        if derived is not None:
            allowed_types.append(derived)
        projected_ok = crs.type() in allowed_types
    else:
        wkt = str(to_wkt() if callable(to_wkt) else "")
        projected_ok = bool(re.match(r"\s*(?:PROJCS|PROJCRS|PROJECTEDCRS)\s*\[", wkt, re.I))
    if not projected_ok:
        _fail("UNSUPPORTED_CRS", "SCR non projeté ou type non vérifiable : buffer métrique refusé.")

    # A custom projected CRS can be defined by WKT without an authority ID.
    crs_id = str(crs.authid() or "").strip()
    if not crs_id and callable(to_wkt):
        crs_id = str(to_wkt() or "").strip()
    if not crs_id:
        _fail("UNKNOWN_CRS", "Définition du SCR source introuvable.")
    return crs, crs_id


def _field_signature(fields):
    # Preserve names, ordering, type, precision, length and subtype. Fail
    # rather than silently accepting a memory provider's lossy schema change.
    return [(
        f.name(), f.type(), f.length(), f.precision(),
        f.subType() if callable(getattr(f, "subType", None)) else None,
    ) for f in fields]


def _usable_geometry(geom):
    return geom is not None and not geom.isNull() and not geom.isEmpty() and geom.isGeosValid()


def _equal_attributes(core, expected, actual):
    if len(expected) != len(actual):
        return False
    is_null = getattr(getattr(core, "QgsVariantUtils", None), "isNull", None)
    for left, right in zip(expected, actual):
        if callable(is_null) and is_null(left) and is_null(right):
            continue
        if isinstance(left, float) and isinstance(right, float) and math.isnan(left) and math.isnan(right):
            continue
        if left != right:
            return False
    return True


def _write_batch(provider, batch, expected_by_fid):
    if not batch:
        return
    originals = [list(f.attributes()) for f in batch]
    try:
        result = provider.addFeatures(batch)
    except Exception:
        _fail("PROVIDER_REJECTED_FEATURES", "Le fournisseur mémoire a rejeté des entités du buffer.")
    if not isinstance(result, (tuple, list)) or len(result) != 2 or not result[0]:
        _fail("PROVIDER_REJECTED_FEATURES", "Le fournisseur mémoire a rejeté des entités du buffer.")
    inserted = list(result[1])
    if len(inserted) != len(batch):
        _fail("PROVIDER_REJECTED_FEATURES", "Nombre d'entités acceptées par le fournisseur incohérent.")
    for feat, attributes in zip(inserted, originals):
        fid = feat.id()
        if fid in expected_by_fid:
            _fail("PROVIDER_REJECTED_FEATURES", "Identifiants des entités de sortie incohérents.")
        expected_by_fid[fid] = attributes
    batch.clear()


def _register(project, output):
    output_id = output.id()
    if not output_id or project.mapLayer(output_id) is not None:
        _fail("OUTPUT_REGISTRATION_FAILED", "Identifiant de couche temporaire indisponible.")
    try:
        registered = project.addMapLayer(output)
        if registered is None or registered.id() != output_id or project.mapLayer(output_id) is None:
            raise RuntimeError("Registration not confirmed")
    except Exception:
        # Only roll back the just-created ID, never a pre-existing source.
        try:
            if project.mapLayer(output_id) is not None:
                project.removeMapLayer(output_id)
            if project.mapLayer(output_id) is not None:
                raise RuntimeError("Rollback not confirmed")
        except Exception:
            _fail("PROJECT_ROLLBACK_FAILED", "Le buffer a échoué ; le retrait de la nouvelle couche temporaire n'a pas pu être confirmé.")
        _fail("OUTPUT_REGISTRATION_FAILED", "Impossible d'ajouter la couche temporaire au projet QGIS.")
    return output_id


def create_metric_buffer(bridge, layer_ref, distance_m, output_name="") -> dict:
    """Create a positive planar buffer in explicitly metre-unit projected CRS.

    ``bridge`` is the calling QgisBridge (retained for its call contract). This
    function never uses its name-based lookup or registration helpers. It also
    avoids emitting UI notifications; the caller can report the result.
    """
    try:
        if not isinstance(layer_ref, str) or not layer_ref.strip():
            _fail("INVALID_LAYER_ID", "Identifiant exact de couche QGIS requis.")
        distance = _parse_distance(distance_m)
        if output_name is not None and not isinstance(output_name, str):
            _fail("INVALID_OUTPUT_NAME", "Nom de couche de sortie invalide.")
        try:
            core = _load_core()
        except ImportError:
            _fail("QGIS_UNAVAILABLE", "API QGIS indisponible.")
        project = core.QgsProject.instance()
        source = project.mapLayer(layer_ref.strip())  # ID only: no name fallback
        if source is None:
            _fail("LAYER_NOT_FOUND", "Couche introuvable : utilisez son identifiant exact dans le projet QGIS.")
        if not isinstance(source, core.QgsVectorLayer) or not source.isValid():
            _fail("INVALID_VECTOR_LAYER", "Une couche vectorielle QGIS valide est requise.")
        crs, crs_id = _metric_crs(core, source)
        source_count = source.featureCount()
        if source_count == 0:
            _fail("EMPTY_INPUT", "La couche source ne contient aucune entité.")
        if source_count > MAX_INPUT_FEATURES:
            _fail("INPUT_LIMIT", "Trop d'entités pour ce buffer temporaire : utilisez un traitement dédié.")
        name = (output_name or "").strip() or f"{source.name()}_buffer_{distance:g}m"
        if len(name) > 512 or any(ord(char) < 32 for char in name):
            _fail("INVALID_OUTPUT_NAME", "Nom de couche de sortie invalide ou trop long.")

        wkb = _enum(core, "WkbType", "MultiPolygon", "QgsWkbTypes", "MultiPolygon")
        source_fields = _field_signature(source.fields())
        # Preserve the actual CRS, including custom definitions, without URI
        # interpolation or fallback to an unrelated coordinate system.
        output = core.QgsMemoryProviderUtils.createMemoryLayer(name, source.fields(), wkb, crs)
        if output is None or not output.isValid() or output.crs() != crs:
            _fail("INVALID_OUTPUT_LAYER", "Impossible de créer une couche temporaire dans le SCR source.")
        if _field_signature(output.fields()) != source_fields or output.wkbType() != wkb:
            _fail("OUTPUT_SCHEMA_MISMATCH", "Le fournisseur mémoire ne conserve pas le schéma et les types requis.")
        provider = output.dataProvider()
        if provider is None or provider.name() != "memory":
            _fail("INVALID_OUTPUT_LAYER", "Fournisseur mémoire QGIS indisponible.")

        input_count = 0
        batch = []
        expected_by_fid = {}
        for feat in source.getFeatures():
            input_count += 1
            if input_count > MAX_INPUT_FEATURES:
                _fail("INPUT_LIMIT", "Trop d'entités pour ce buffer temporaire.")
            geometry = feat.geometry()
            if not _usable_geometry(geometry):
                _fail("INVALID_SOURCE_GEOMETRY", "Une entité source possède une géométrie nulle, vide ou invalide.")
            buffered = geometry.buffer(distance, SEGMENTS_PER_QUADRANT)
            if (not _usable_geometry(buffered)
                    or (callable(getattr(buffered, "lastError", None)) and buffered.lastError())):
                _fail("INVALID_BUFFER_GEOMETRY", "Le buffer d'une entité est vide ou invalide.")
            if not buffered.convertToMultiType() or buffered.wkbType() != wkb or not _usable_geometry(buffered):
                _fail("INVALID_BUFFER_GEOMETRY", "Le buffer n'est pas un MultiPolygon 2D valide.")
            attributes = list(feat.attributes())
            if len(attributes) != len(source_fields):
                _fail("SOURCE_SCHEMA_MISMATCH", "Les attributs d'une entité source ne correspondent pas au schéma.")
            candidate = core.QgsFeature(output.fields())
            candidate.setAttributes(attributes)
            candidate.setGeometry(buffered)
            batch.append(candidate)
            if len(batch) >= WRITE_BATCH_SIZE:
                _write_batch(provider, batch, expected_by_fid)
        _write_batch(provider, batch, expected_by_fid)

        if not input_count:
            _fail("EMPTY_INPUT", "Aucune entité source n'a été lue.")
        if source_count >= 0 and input_count != source_count:
            _fail("SOURCE_COUNT_MISMATCH", "Le nombre d'entités source a changé ou n'a pas pu être confirmé.")
        output.updateExtents()
        if output.featureCount() != input_count or len(expected_by_fid) != input_count:
            _fail("OUTPUT_COUNT_MISMATCH", "Le nombre d'entités de sortie ne correspond pas au nombre d'entrées.")

        actual_count = 0
        for result in output.getFeatures():
            actual_count += 1
            expected = expected_by_fid.pop(result.id(), None)
            if expected is None or not _equal_attributes(core, expected, list(result.attributes())):
                _fail("OUTPUT_ATTRIBUTES_MISMATCH", "Le fournisseur n'a pas conservé les attributs de sortie.")
            geom = result.geometry()
            if not _usable_geometry(geom) or geom.wkbType() != wkb:
                _fail("INVALID_OUTPUT_GEOMETRY", "Une géométrie relue dans la couche de sortie est vide ou invalide.")
        if actual_count != input_count or expected_by_fid:
            _fail("OUTPUT_COUNT_MISMATCH", "Le décompte après relecture de la couche ne correspond pas aux entrées.")
        output_id = _register(project, output)
        return {
            "ok": True,
            "layer": name,
            "layer_id": output_id,
            "features": actual_count,
            "input_features": input_count,
            "distance_m": distance,
            "crs": crs_id,
            "distance_model": "planar_source_crs",
            "temporary": True,
        }
    except _BufferFailure as exc:
        return {"ok": False, "code": exc.code, "error": exc.message}
    except Exception:
        # Do not leak provider paths, source attributes, or arbitrary Qt errors.
        # The output was not registered, unless _register reports rollback failure.
        return {"ok": False, "code": "BUFFER_FAILED", "error": "Le buffer métrique a échoué ; aucune sortie validée n'a été publiée."}
