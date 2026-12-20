"""Read-only comparison of two vector layers in the current QGIS project.

Call on the QGIS thread. Exact WKB equality is sensitive to vertex order and
precision. Attribute changes concern common fields only. Schema drift is
reported separately, so a new column does not mark every feature as changed.
"""
import math
import struct
from datetime import date, time


MAX_FEATURES = 10_000  # Per layer.
MAX_FIELDS = 128
MAX_BYTES = 32 * 1024 * 1024  # Combined WKB, keys and encoded attributes.


class _Failure(Exception):
    """Fixed codes and messages only, never provider diagnostics or attributes."""


def _resolve(project, vector_type, identifier):
    layer = project.mapLayer(identifier)
    if not isinstance(layer, vector_type) or not layer.isValid() or layer.id() != identifier:
        raise _Failure("invalid_layer", "Choisissez une couche vectorielle valide par son identifiant.")
    return layer


def _schema(layer, key):
    fields = layer.fields()
    if len(fields) > MAX_FIELDS:
        raise _Failure("field_limit", "Le nombre de champs dépasse la limite.")
    schema = {field.name(): (i, field.type()) for i, field in enumerate(fields)}
    if len(schema) != len(fields):
        raise _Failure("ambiguous_fields", "Plusieurs champs portent le même nom.")
    if key not in schema:
        raise _Failure("missing_key", "Choisissez un champ commun aux deux couches.")
    return schema


def _is_null(value):
    # NULL in PyQGIS may be a null QVariant instead of Python None.
    return value is None or (hasattr(value, "isNull") and value.isNull())


def _attribute(value):
    """Encode common PyQGIS scalar types without stringifying unknown objects."""
    if _is_null(value):
        return b"N"
    if type(value) is str:
        return b"S" + value.encode("utf-8")
    if type(value) is bool:
        return b"B1" if value else b"B0"
    if type(value) is int:
        return b"I" + str(value).encode("ascii")
    if type(value) is float and math.isfinite(value):
        return b"F" + struct.pack(">d", value)
    if isinstance(value, bytes) or type(value).__name__ == "QByteArray":
        return b"X" + bytes(value)
    if type(value).__name__ == "QUuid":
        return b"U" + value.toString().encode("ascii")
    for convert in ("toPyDateTime", "toPyDate", "toPyTime"):
        if hasattr(value, convert):
            value = getattr(value, convert)()
            break
    if isinstance(value, (date, time)):
        return (type(value).__name__ + ":" + value.isoformat()).encode("ascii")
    raise _Failure("unsupported_attribute", "Un attribut ne peut pas être comparé sans perte.")


def _snapshot(layer, key_index, indexes, budget, key_type):
    expected = layer.featureCount()
    if expected < 0:
        raise _Failure("unknown_count", "Le nombre d’entités ne peut pas être vérifié.")
    if expected > MAX_FEATURES:
        raise _Failure("feature_limit", "Le nombre d’entités dépasse la limite.")
    field_count = len(layer.fields())
    rows = {}
    missing_geometry = False
    iterator = layer.getFeatures()
    try:
        for feature in iterator:
            if len(rows) >= expected or not feature.isValid():
                raise _Failure("incomplete_read", "Nombre ou état des entités incohérent.")
            values = feature.attributes()
            if len(values) != field_count:
                raise _Failure("incomplete_read", "Lecture incomplète des attributs.")
            value = values[key_index]
            if _is_null(value) or (isinstance(value, str) and not value.strip()):
                raise _Failure("empty_key", "Chaque entité doit avoir une clé renseignée.")
            if type(value) not in (int, str) or (key_type is not None and type(value) is not key_type):
                raise _Failure("key_type", "Utilisez une clé texte ou entière de même type partout.")
            key_type = type(value)
            if value in rows:
                raise _Failure("duplicate_key", "La clé doit être unique dans chaque couche.")
            budget -= len(_attribute(value))
            geometry = feature.geometry()
            wkb = None
            if geometry.isNull():
                missing_geometry = True
            else:
                missing_geometry |= geometry.isEmpty()
                wkb = bytes(geometry.asWkb())
                if not wkb:
                    raise _Failure("incomplete_read", "Géométrie illisible.")
                budget -= len(wkb)
            if budget < 0:
                raise _Failure("byte_limit", "Le volume des données dépasse la limite.")
            attributes = bytearray()
            for index in indexes:
                data = _attribute(values[index])
                budget -= 4 + len(data)
                if budget < 0:
                    raise _Failure("byte_limit", "Le volume des données dépasse la limite.")
                attributes.extend(struct.pack(">I", len(data)))
                attributes.extend(data)
            rows[value] = (wkb, attributes)
    finally:
        iterator.close()
    if len(rows) != expected or layer.featureCount() != expected:
        raise _Failure("incomplete_read", "La couche a changé ou sa lecture est incomplète.")
    return rows, budget, key_type, missing_geometry


def _technical_fid(layer, schema):
    """Only recognize a confirmed GeoPackage primary key, never a business field by name."""
    return ("fid" in schema and getattr(layer, "storageType", lambda: "")() == "GPKG"
            and list(layer.primaryKeyAttributes()) == [schema["fid"][0]])


def _compare(before, after, key):
    crs = before.crs()
    if not crs.isValid() or not after.crs().isValid() or crs != after.crs():
        raise _Failure("crs_mismatch", "Choisissez deux couches dans le même SCR valide.")
    old = _schema(before, key)
    new = _schema(after, key)
    if old[key][1] != new[key][1]:
        raise _Failure("key_type", "Les types déclarés de la clé diffèrent.")
    common = sorted((old.keys() & new.keys()) - {key})
    skip_fid = ("fid" in common and _technical_fid(before, old) and _technical_fid(after, new))
    if skip_fid:
        common.remove("fid")
    schema = {
        "added": len(new.keys() - old.keys()),
        "removed": len(old.keys() - new.keys()),
        "type_changed": sum(old[name][1] != new[name][1] for name in common),
        "compared": len(common),
    }
    if skip_fid:
        schema["excluded_geopackage_fid"] = True
    left, remaining, key_type, missing_left = _snapshot(
        before, old[key][0], [old[name][0] for name in common], MAX_BYTES, None
    )
    right, _, _, missing_right = _snapshot(
        after, new[key][0], [new[name][0] for name in common], remaining, key_type
    )
    counts = {
        "before": len(left), "after": len(right),
        "added": len(right.keys() - left.keys()), "removed": len(left.keys() - right.keys()),
        "unchanged": 0, "geometry_only": 0, "properties_only": 0, "geometry_and_properties": 0,
    }
    classes = {
        (False, False): "unchanged",
        (True, False): "geometry_only",
        (False, True): "properties_only",
        (True, True): "geometry_and_properties",
    }
    for identifier in left.keys() & right.keys():
        geometry, attributes = left[identifier]
        new_geometry, new_attributes = right[identifier]
        change = (geometry != new_geometry, attributes != new_attributes)
        counts[classes[change]] += 1
    review = []
    if schema["added"] or schema["removed"] or schema["type_changed"]:
        review.append("schema_changed")
    if any(getattr(layer, "subsetString", lambda: "")() for layer in (before, after)):
        review.append("active_filter")
    if any(getattr(layer, "isEditable", lambda: False)() for layer in (before, after)):
        review.append("edit_session")
    if key == "fid" and (_technical_fid(before, old) or _technical_fid(after, new)):
        review.append("technical_key")
    if counts["removed"]:
        review.append("features_removed")
    if not left or not right:
        review.append("empty_layer")
    if missing_left or missing_right:
        review.append("missing_geometry")
    return {
        "ok": True, "status": "review" if review else "completed",
        "counts": counts, "schema": schema, "review_reasons": review,
    }


def compare_layers(before_id: str, after_id: str, key: str) -> dict:
    """Compare by exact project IDs and field name, returning aggregates only."""
    try:
        if not all(isinstance(s, str) and s.strip() for s in (before_id, after_id, key)):
            raise _Failure("invalid_arguments", "Renseignez deux identifiants et un champ clé.")
        if before_id == after_id:
            raise _Failure("same_layer", "Choisissez deux couches différentes.")
        try:
            from qgis.core import QgsProject, QgsVectorLayer
        except ImportError:
            raise _Failure("qgis_unavailable", "QGIS est requis pour comparer les couches.") from None
        project = QgsProject.instance()
        before = _resolve(project, QgsVectorLayer, before_id)
        after = _resolve(project, QgsVectorLayer, after_id)
        return _compare(before, after, key)
    except _Failure as exc:
        return {"ok": False, "code": exc.args[0], "error": exc.args[1]}
    except Exception:
        return {"ok": False, "code": "read_error", "error": "La lecture des couches a échoué."}
