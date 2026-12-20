"""Read-only comparison contract with fake PyQGIS objects, no desktop needed."""
import json
import sys
from datetime import date
from types import ModuleType, SimpleNamespace

import pytest

from QGISIA2 import layer_comparison as compare


class Geometry:
    def __init__(self, value):
        self.value = value

    def isNull(self):
        return self.value is None

    def isEmpty(self):
        return self.value == b"empty"

    def asWkb(self):
        return self.value


class Feature:
    def __init__(self, identifier, label="unchanged", wkb=b"secret-geometry"):
        self.values = [identifier, label]
        self.geom = Geometry(wkb)

    def geometry(self):
        return self.geom

    def attributes(self):
        return list(self.values)

    def isValid(self):
        return True


class Layer:
    def __init__(self, identifier, crs):
        self.identifier = identifier
        self.columns = [("stable-id", "string"), ("private-column", "string")]
        self.rows = [Feature("secret-key")]
        self.reference = crs
        self.closed = False

    def crs(self):
        return self.reference

    def id(self):
        return self.identifier

    def isValid(self):
        return True

    def featureCount(self):
        return len(self.rows)

    def fields(self):
        return [SimpleNamespace(name=lambda n=n: n, type=lambda t=t: t) for n, t in self.columns]

    def getFeatures(self):
        try:
            yield from self.rows
        finally:
            self.closed = True


@pytest.fixture
def layers(monkeypatch):
    crs = SimpleNamespace(isValid=lambda: True)
    a, b = Layer("old", crs), Layer("new", crs)
    project = SimpleNamespace(mapLayer={"old": a, "new": b, "raster": object()}.get)
    module = ModuleType("qgis.core")
    module.QgsProject = SimpleNamespace(instance=lambda: project)
    module.QgsVectorLayer = Layer
    monkeypatch.setitem(sys.modules, "qgis.core", module)
    return a, b


def run():
    return compare.compare_layers("old", "new", "stable-id")


def test_all_change_classes_without_raw_data(layers):
    old, new = layers
    old.rows = [Feature(f"secret-{i}") for i in range(5)]
    new.rows = [
        Feature("secret-added"), Feature("secret-0"),
        Feature("secret-1", wkb=b"changed"), Feature("secret-2", "changed"),
        Feature("secret-3", "changed", b"changed"),
    ]
    report = run()
    assert report["ok"] and report["status"] == "review"
    assert report["counts"] == dict(before=5, after=5, added=1, removed=1,
                                    unchanged=1, geometry_only=1, properties_only=1,
                                    geometry_and_properties=1)
    assert report["review_reasons"] == ["features_removed"]
    assert old.closed and new.closed
    assert all(s not in json.dumps(report) for s in ("secret", "private-column", "stable-id"))
    assert new.rows[2].geometry().asWkb() == b"changed"


def test_reorder_by_name_ignore_added_and_removed_attributes(layers):
    old, new = layers
    old.columns.append(("a", "int"))
    old.rows[0].values.append(0)
    new.columns = [("b", "str"), ("private-column", "string"), ("stable-id", "string")]
    new.rows[0].values = ["anything", "unchanged", "secret-key"]
    report = run()
    assert report["status"] == "review"
    assert report["schema"] == dict(added=1, removed=1, type_changed=0, compared=1)
    assert report["counts"]["unchanged"] == 1


def test_reordered_fields_and_rows_do_not_trigger_changes(layers):
    old, new = layers
    old.rows.append(Feature("second"))
    new.rows.insert(0, Feature("second"))
    new.columns.reverse()
    for feature in new.rows:
        feature.values.reverse()
    report = run()
    assert report["counts"]["unchanged"] == 2
    assert report["status"] == "completed"


def test_schema_type_change_is_reported_even_for_nulls(layers):
    old, new = layers
    new.columns[1] = ("private-column", "int")
    old.rows[0].values[1] = new.rows[0].values[1] = None
    report = run()
    assert report["schema"]["type_changed"] == 1
    assert report["review_reasons"] == ["schema_changed"]


@pytest.mark.parametrize("old_value,new_value", [
    (True, 1), (2, 2.0), ("22", 22), ("", None), ("N", None), (b"a", "a"),
    (date(2026, 1, 1), "2026-01-01"),
])
def test_properties_are_typed(layers, old_value, new_value):
    old, new = layers
    old.rows[0].values[1], new.rows[0].values[1] = old_value, new_value
    assert run()["counts"]["properties_only"] == 1


@pytest.mark.parametrize("value", [None, b"empty"])
def test_missing_geometry_requires_review(layers, value):
    layers[0].rows[0].geom = Geometry(value)
    report = run()
    assert report["counts"]["geometry_only"] == 1
    assert report["review_reasons"] == ["missing_geometry"]


def test_no_features_is_not_silent_success(layers):
    for layer in layers:
        layer.rows.clear()
    assert run()["review_reasons"] == ["empty_layer"]


@pytest.mark.parametrize("identifier,code", [
    (None, "empty_key"), ("   ", "empty_key"), ("", "empty_key"),
    (SimpleNamespace(isNull=lambda: True), "empty_key"),
    (False, "key_type"), (1.0, "key_type"), (123, "key_type"),
])
def test_bad_keys_stop_without_publishing_counts(layers, identifier, code):
    layers[1].rows[0].values[0] = identifier
    report = run()
    assert not report["ok"] and report["code"] == code
    assert "counts" not in report and layers[1].closed


@pytest.mark.parametrize("side", [0, 1])
def test_duplicate_ids(layers, side):
    layers[side].rows.append(Feature("secret-key"))
    assert run()["code"] == "duplicate_key"


def test_zero_is_valid_integer_key(layers):
    for layer in layers:
        layer.rows[0].values[0] = 0
        layer.columns[0] = ("stable-id", "int")
    assert run()["counts"]["unchanged"] == 1


def test_reject_incompatible_declared_key_type(layers):
    layers[0].columns[0] = ("stable-id", "int")
    assert run()["code"] == "key_type"


@pytest.mark.parametrize("args,code", [
    (("old", "old", "stable-id"), "same_layer"),
    (("old", "missing", "stable-id"), "invalid_layer"),
    (("old", "raster", "stable-id"), "invalid_layer"),
    (("old", "new", "STABLE-ID"), "missing_key"),
    (("old", "new", ""), "invalid_arguments"),
    ((False, "new", "stable-id"), "invalid_arguments"),
])
def test_strict_inputs(layers, args, code):
    assert compare.compare_layers(*args)["code"] == code


def test_reject_different_crs(layers):
    layers[1].reference = SimpleNamespace(isValid=lambda: True)
    assert run()["code"] == "crs_mismatch"


def test_invalid_crs(layers):
    layers[0].reference.isValid = lambda: False
    assert run()["code"] == "crs_mismatch"


@pytest.mark.parametrize("count,code", [
    (-1, "unknown_count"), (0, "incomplete_read"), (2, "incomplete_read"),
    (compare.MAX_FEATURES + 1, "feature_limit"),
])
def test_incomplete_or_excessive_count(layers, count, code):
    layers[1].featureCount = lambda: count
    assert run()["code"] == code


def test_combined_byte_limit(layers, monkeypatch):
    monkeypatch.setattr(compare, "MAX_BYTES", 50)
    assert run()["code"] == "byte_limit"
    assert all(layer.closed for layer in layers)


def test_field_limit(layers, monkeypatch):
    monkeypatch.setattr(compare, "MAX_FIELDS", 1)
    assert run()["code"] == "field_limit"


def test_partial_attributes_are_never_compared(layers):
    layers[1].rows[0].values.pop()
    assert run()["code"] == "incomplete_read"


def test_invalid_geometry_serialization_is_not_an_empty_geometry(layers):
    layers[0].rows[0].geom = Geometry(b"")
    assert run()["code"] == "incomplete_read"


def test_failed_provider_message_stays_private(layers):
    def fail():
        raise RuntimeError("private credentials")
    layers[0].rows[0].attributes = fail
    report = run()
    assert report["code"] == "read_error"
    assert "private" not in json.dumps(report)
    assert layers[0].closed


def test_non_finite_attribute_rejected(layers):
    layers[0].rows[0].values[1] = float("nan")
    assert run()["code"] == "unsupported_attribute"


def test_no_qgis_installation(monkeypatch):
    monkeypatch.setitem(sys.modules, "qgis.core", None)
    assert run()["code"] == "qgis_unavailable"


@pytest.mark.parametrize("both_gpkg,expected", [(True, 1), (False, 0)])
def test_technical_ids_may_be_regenerated_on_export(layers, both_gpkg, expected):
    for i, layer in enumerate(layers):
        layer.columns.append(("fid", "int"))
        layer.rows[0].values.append(100 + i)
        layer.storageType = lambda: "GPKG"
        layer.primaryKeyAttributes = lambda: [2]
    if not both_gpkg:
        layers[1].storageType = lambda: "Other"
    report = run()
    assert report["counts"]["unchanged"] == expected
    assert bool(report["schema"].get("excluded_geopackage_fid")) is both_gpkg
