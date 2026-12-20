"""Deterministic tests for the QgisBridge metric-buffer adapter.

Unit cases do not import PyQGIS. The real QGIS smoke is explicitly opt-in:
QT_QPA_PLATFORM=offscreen GSIE_REAL_QGIS_TEST=1 python -m pytest -q tests/test_metric_buffer.py
"""
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "QGISIA2"))
import metric_buffer as mb  # noqa: E402

METERS = 0
FEET = 2
DEGREES = 6
PROJECTED = 6
GEOCENTRIC = 2
POLYGON = 3
MULTIPOLYGON = 6


@dataclass(frozen=True)
class FakeCrs:
    valid: bool = True
    geographic: bool = False
    units: int = METERS
    kind: int = PROJECTED
    authority: str = "EPSG:2154"
    wkt: str = 'PROJCS["Test"]'

    def isValid(self): return self.valid
    def isGeographic(self): return self.geographic
    def mapUnits(self): return self.units
    def type(self): return self.kind
    def authid(self): return self.authority
    def toWkt(self): return self.wkt


@dataclass(frozen=True)
class FakeField:
    field_name: str
    def name(self): return self.field_name
    def type(self): return 10
    def length(self): return 50
    def precision(self): return 0
    def subType(self): return 0


class FakeGeometry:
    def __init__(self, *, null=False, empty=False, valid=True, wkb=POLYGON, conversion=True, buffer_result=None, last_error=""):
        self.null = null
        self.empty = empty
        self.valid = valid
        self.wkb = wkb
        self.conversion = conversion
        self.buffer_result = buffer_result
        self.last_error = last_error
        self.buffer_calls = []

    def isNull(self): return self.null
    def isEmpty(self): return self.empty
    def isGeosValid(self): return self.valid
    def wkbType(self): return self.wkb
    def lastError(self): return self.last_error

    def buffer(self, distance, segments):
        self.buffer_calls.append((distance, segments))
        return self.buffer_result if self.buffer_result is not None else FakeGeometry()

    def convertToMultiType(self):
        if self.conversion:
            if self.wkb == POLYGON:
                self.wkb = MULTIPOLYGON
            return True
        return False


class FakeFeature:
    def __init__(self, fields=None, attrs=None, geometry=None, fid=0):
        self.attrs = list(attrs or [])
        self.geom = geometry
        self.fid = fid
    def attributes(self): return list(self.attrs)
    def geometry(self): return self.geom
    def id(self): return self.fid
    def setAttributes(self, attrs): self.attrs = list(attrs)
    def setGeometry(self, geometry): self.geom = geometry


class FakeVectorLayer:
    def __init__(self, *, id="source-id", name="layer name", crs=None, valid=True, fields=None, features=None, wkb=POLYGON, count=None):
        self.layer_id = id
        self.layer_name = name
        self.layer_crs = FakeCrs() if crs is None else crs
        self.valid = valid
        self.layer_fields = [FakeField("label")] if fields is None else fields
        self.features = list(features if features is not None else [FakeFeature(attrs=["private"], geometry=FakeGeometry(), fid=7)])
        self.wkb = wkb
        self.count_override = count
        self.provider = None
        self.updated_extent = False

    def id(self): return self.layer_id
    def name(self): return self.layer_name
    def crs(self): return self.layer_crs
    def isValid(self): return self.valid
    def fields(self): return self.layer_fields
    def featureCount(self): return len(self.features) if self.count_override is None else self.count_override
    def getFeatures(self): return iter(self.features)
    def wkbType(self): return self.wkb
    def dataProvider(self): return self.provider
    def updateExtents(self): self.updated_extent = True


class FakeProvider:
    def __init__(self, output, behavior):
        self.output = output
        self.behavior = behavior
        self.add_calls = []

    def name(self): return "memory"

    def addFeatures(self, features):
        self.add_calls.append(len(features))
        if self.behavior == "reject":
            return False, []
        if self.behavior == "raise":
            raise RuntimeError("private error details")
        inserted = []
        for feat in features:
            fid = len(self.output.features) + 1
            feat.fid = fid
            inserted.append(feat)
            if self.behavior == "drop":
                continue
            stored = FakeFeature(attrs=feat.attributes(), geometry=feat.geometry(), fid=fid)
            if self.behavior == "alter_attrs":
                stored.attrs = ["altered"]
            if self.behavior == "alter_geometry":
                stored.geom = FakeGeometry(valid=False, wkb=MULTIPOLYGON)
            self.output.features.append(stored)
        if self.behavior == "partial":
            return True, inserted[:-1]
        return True, inserted


class FakeProject:
    def __init__(self, source):
        self.layers = {source.id(): source} if isinstance(source, FakeVectorLayer) else {"source-id": source}
        self.lookups = []
        self.added = []
        self.removed = []
        self.registration = "ok"

    def mapLayer(self, ref):
        self.lookups.append(ref)
        return self.layers.get(ref)

    def mapLayersByName(self, _):
        pytest.fail("must never resolve by name")

    def addMapLayer(self, candidate):
        self.added.append(candidate.id())
        if self.registration == "reject":
            return None
        self.layers[candidate.id()] = candidate
        if self.registration == "raise_after_add":
            raise RuntimeError("private error")
        return candidate

    def removeMapLayer(self, id):
        self.removed.append(id)
        self.layers.pop(id)


class FakeRuntime:
    def __init__(self, source, behavior="ok", legacy=False):
        self.project = FakeProject(source)
        self.behavior = behavior
        self.output = None
        self.qgis = SimpleNamespace(
            DistanceUnit=SimpleNamespace(Meters=METERS),
            WkbType=SimpleNamespace(MultiPolygon=MULTIPOLYGON),
            CrsType=SimpleNamespace(Projected=PROJECTED),
        )
        if legacy:
            self.qgis = SimpleNamespace()
        self.core = SimpleNamespace(
            QgsProject=SimpleNamespace(instance=lambda: self.project),
            Qgis=self.qgis,
            QgsUnitTypes=SimpleNamespace(DistanceMeters=METERS),
            QgsWkbTypes=SimpleNamespace(MultiPolygon=MULTIPOLYGON),
            QgsMemoryProviderUtils=SimpleNamespace(createMemoryLayer=self.create_memory),
            QgsFeature=FakeFeature,
            QgsVectorLayer=FakeVectorLayer,
        )

    def create_memory(self, name, fields, wkb, crs):
        self.output = FakeVectorLayer(id="output-id", name=name, crs=crs, fields=list(fields), wkb=wkb, features=[])
        self.output.provider = FakeProvider(self.output, self.behavior)
        if self.behavior == "schema":
            self.output.layer_fields = []
        if self.behavior == "wrong_crs":
            self.output.layer_crs = FakeCrs(authority="EPSG:3857")
        return self.output


def run(monkeypatch, source=None, *, ref="source-id", distance=12, name="output", behavior="ok", legacy=False, registration="ok"):
    source = FakeVectorLayer() if source is None else source
    runtime = FakeRuntime(source, behavior=behavior, legacy=legacy)
    runtime.project.registration = registration
    monkeypatch.setattr(mb, "_load_core", lambda: runtime.core)
    result = mb.create_metric_buffer(object(), ref, distance, name)
    return result, runtime


@pytest.mark.parametrize("value", [None, False, True, 0, -1, "nan", "inf", float("inf"), float("nan"), "", "1_000", "5m", [], {}])
def test_invalid_distance(monkeypatch, value):
    result, runtime = run(monkeypatch, distance=value)
    assert result["code"] == "INVALID_DISTANCE"
    assert runtime.output is None and not runtime.project.added


def test_only_id_resolution_and_success_contract(monkeypatch):
    source = FakeVectorLayer()
    result, runtime = run(monkeypatch, source, distance="12,5")
    assert result == {"ok": True, "layer": "output", "layer_id": "output-id", "features": 1,
                      "input_features": 1, "distance_m": 12.5, "crs": "EPSG:2154",
                      "distance_model": "planar_source_crs", "temporary": True}
    assert runtime.project.lookups[0] == source.id()
    assert runtime.project.added == ["output-id"]
    assert runtime.project.layers[source.id()] is source
    assert source.features[0].attributes() == runtime.output.features[0].attributes()
    assert source.features[0].geometry().wkbType() == POLYGON
    assert runtime.output.features[0].geometry().wkbType() == MULTIPOLYGON
    assert source.features[0].geometry().buffer_calls == [(12.5, mb.SEGMENTS_PER_QUADRANT)]
    assert runtime.output.updated_extent


def test_name_is_not_a_valid_lookup(monkeypatch):
    result, runtime = run(monkeypatch, ref="layer name")
    assert result["code"] == "LAYER_NOT_FOUND"
    assert runtime.project.lookups == ["layer name"] and runtime.output is None


@pytest.mark.parametrize("crs, expected", [
    (FakeCrs(valid=False), "UNKNOWN_CRS"),
    (FakeCrs(geographic=True, units=DEGREES), "NON_METRIC_CRS"),
    (FakeCrs(units=FEET), "NON_METRIC_CRS"),
    (FakeCrs(units=DEGREES), "NON_METRIC_CRS"),
    (FakeCrs(kind=GEOCENTRIC), "UNSUPPORTED_CRS"),
    (FakeCrs(authority="", wkt=""), "UNKNOWN_CRS"),
])
def test_crs_preflight(monkeypatch, crs, expected):
    result, runtime = run(monkeypatch, FakeVectorLayer(crs=crs))
    assert not result["ok"] and result["code"] == expected
    assert runtime.output is None and not runtime.project.added


def test_custom_projected_crs_retained(monkeypatch):
    crs = FakeCrs(authority="", wkt='PROJCRS["Custom"]')
    result, runtime = run(monkeypatch, FakeVectorLayer(crs=crs))
    assert result["ok"] and result["crs"] == crs.wkt and runtime.output.crs() is crs


def test_legacy_qgis_enum_and_wkt_projected_fallback(monkeypatch):
    result, runtime = run(monkeypatch, legacy=True)
    assert result["ok"]
    result, runtime = run(monkeypatch, FakeVectorLayer(crs=FakeCrs(wkt='GEOCCS["Test"]')), legacy=True)
    assert result["code"] == "UNSUPPORTED_CRS" and runtime.output is None


@pytest.mark.parametrize("source, expected", [
    (object(), "INVALID_VECTOR_LAYER"),
    (FakeVectorLayer(valid=False), "INVALID_VECTOR_LAYER"),
    (FakeVectorLayer(features=[]), "EMPTY_INPUT"),
    (FakeVectorLayer(features=[], count=-1), "EMPTY_INPUT"),
    (FakeVectorLayer(count=mb.MAX_INPUT_FEATURES + 1), "INPUT_LIMIT"),
    (FakeVectorLayer(count=2), "SOURCE_COUNT_MISMATCH"),
])
def test_invalid_source(monkeypatch, source, expected):
    result, runtime = run(monkeypatch, source)
    assert result["code"] == expected and not runtime.project.added


@pytest.mark.parametrize("geometry, expected", [
    (None, "INVALID_SOURCE_GEOMETRY"),
    (FakeGeometry(null=True), "INVALID_SOURCE_GEOMETRY"),
    (FakeGeometry(empty=True), "INVALID_SOURCE_GEOMETRY"),
    (FakeGeometry(valid=False), "INVALID_SOURCE_GEOMETRY"),
    (FakeGeometry(buffer_result=FakeGeometry(empty=True)), "INVALID_BUFFER_GEOMETRY"),
    (FakeGeometry(buffer_result=FakeGeometry(valid=False)), "INVALID_BUFFER_GEOMETRY"),
    (FakeGeometry(buffer_result=FakeGeometry(conversion=False)), "INVALID_BUFFER_GEOMETRY"),
    (FakeGeometry(buffer_result=FakeGeometry(wkb=777)), "INVALID_BUFFER_GEOMETRY"),
    (FakeGeometry(buffer_result=FakeGeometry(last_error="private")), "INVALID_BUFFER_GEOMETRY"),
])
def test_bad_geometries_no_partial_publication(monkeypatch, geometry, expected):
    src = FakeVectorLayer(features=[FakeFeature(attrs=["ok"], geometry=FakeGeometry(), fid=1),
                                    FakeFeature(attrs=["sensitive"], geometry=geometry, fid=2)])
    monkeypatch.setattr(mb, "WRITE_BATCH_SIZE", 1)  # first feature already written privately
    result, runtime = run(monkeypatch, src)
    assert result["code"] == expected
    assert not runtime.project.added and set(runtime.project.layers) == {src.id()}
    assert "sensitive" not in result["error"] and "private" not in result["error"]


@pytest.mark.parametrize("behavior, expected", [
    ("reject", "PROVIDER_REJECTED_FEATURES"),
    ("raise", "PROVIDER_REJECTED_FEATURES"),
    ("partial", "PROVIDER_REJECTED_FEATURES"),
    ("drop", "OUTPUT_COUNT_MISMATCH"),
    ("alter_attrs", "OUTPUT_ATTRIBUTES_MISMATCH"),
    ("alter_geometry", "INVALID_OUTPUT_GEOMETRY"),
    ("schema", "OUTPUT_SCHEMA_MISMATCH"),
    ("wrong_crs", "INVALID_OUTPUT_LAYER"),
])
def test_provider_and_readback_refusals(monkeypatch, behavior, expected):
    result, runtime = run(monkeypatch, behavior=behavior)
    assert result["code"] == expected
    assert not runtime.project.added and set(runtime.project.layers) == {"source-id"}
    assert "private" not in result["error"]


@pytest.mark.parametrize("registration", ["reject", "raise_after_add"])
def test_registration_rolls_back_only_new_output(monkeypatch, registration):
    result, runtime = run(monkeypatch, registration=registration)
    assert result["code"] == "OUTPUT_REGISTRATION_FAILED"
    assert set(runtime.project.layers) == {"source-id"}
    assert all(id == "output-id" for id in runtime.project.removed)


def test_unknown_source_count_counts_actual_reads(monkeypatch):
    source = FakeVectorLayer(count=-1, features=[FakeFeature(attrs=["a"], geometry=FakeGeometry(), fid=1),
                                                 FakeFeature(attrs=["b"], geometry=FakeGeometry(), fid=2)])
    monkeypatch.setattr(mb, "WRITE_BATCH_SIZE", 1)
    result, runtime = run(monkeypatch, source)
    assert result["ok"] and result["features"] == 2 and result["input_features"] == 2
    assert runtime.output.provider.add_calls == [1, 1]


def test_no_fields_is_valid(monkeypatch):
    source = FakeVectorLayer(fields=[], features=[FakeFeature(attrs=[], geometry=FakeGeometry())])
    result, runtime = run(monkeypatch, source, name="")
    assert result["ok"] and result["layer"] == "layer name_buffer_12m"


def test_failed_attribute_schema_is_not_registered(monkeypatch):
    source = FakeVectorLayer(features=[FakeFeature(attrs=[], geometry=FakeGeometry())])
    result, runtime = run(monkeypatch, source)
    assert result["code"] == "SOURCE_SCHEMA_MISMATCH" and not runtime.project.added


@pytest.mark.skipif(os.environ.get("GSIE_REAL_QGIS_TEST") != "1", reason="QGIS headless smoke is opt-in")
def test_real_qgis_headless_metric_buffer_and_rejections():
    core = pytest.importorskip("qgis.core")
    app = core.QgsApplication.instance() or core.QgsApplication([], False)
    app.initQgis()
    project = core.QgsProject.instance()
    created = []
    try:
        for epsg, accepted in [(2154, True), (4326, False), (2277, False), (4978, False)]:
            source = core.QgsVectorLayer(f"Point?crs=EPSG:{epsg}&field=label:string(20)&field=value:integer", "sample", "memory")
            assert source.isValid()
            feat = core.QgsFeature(source.fields())
            feat.setAttributes(["sample", 7])
            feat.setGeometry(core.QgsGeometry.fromWkt("POINT(100 100)"))
            assert source.dataProvider().addFeatures([feat])[0]
            source.updateExtents()
            project.addMapLayer(source)
            created.append(source.id())
            before = set(project.mapLayers())
            result = mb.create_metric_buffer(None, source.id(), 12, "temporary_buffer")
            assert result["ok"] is accepted
            assert source.featureCount() == 1
            assert next(source.getFeatures()).attributes() == ["sample", 7]
            if accepted:
                created.append(result["layer_id"])
                output = project.mapLayer(result["layer_id"])
                readback = next(output.getFeatures())
                assert readback.attributes() == ["sample", 7]
                assert readback.geometry().isGeosValid()
                assert readback.geometry().boundingBox().width() == pytest.approx(24)
                assert output.crs() == source.crs()
                assert set(project.mapLayers()) - before == {output.id()}
                assert output.dataProvider().name() == "memory"
            else:
                assert set(project.mapLayers()) == before
    finally:
        for id in reversed(created):
            project.removeMapLayer(id)
