"""Offline regression tests for the release-version gate."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_release_versions import check_versions, main, normalize_version  # noqa: E402


def write_metadata(root, canonical="3.10", plugin="3.10", npm="3.10.0",
                   locked=None, lock_root=None):
    (root / "QGISIA2").mkdir(exist_ok=True)
    (root / "VERSION").write_text(canonical + "\n", encoding="utf-8")
    (root / "QGISIA2" / "metadata.txt").write_text(
        f"[general]\nversion={plugin}\nabout=Progress 100%\n", encoding="utf-8"
    )
    (root / "package.json").write_text(json.dumps({"version": npm}), encoding="utf-8")
    (root / "package-lock.json").write_text(json.dumps({
        "version": locked if locked is not None else npm,
        "packages": {"": {"version": lock_root if lock_root is not None else npm}},
    }), encoding="utf-8")


@pytest.mark.parametrize(("value", "expected"), [
    ("3.10", (3, 10, 0)),
    ("3.10.0", (3, 10, 0)),
    ("3.10.2", (3, 10, 2)),
])
def test_normalized_versions(value, expected):
    assert normalize_version(value) == expected


@pytest.mark.parametrize("value", ["3", "3.10.0.1", "3.10.x", "v3.10", "3.01", ""])
def test_invalid_versions_are_rejected(value):
    with pytest.raises(ValueError):
        normalize_version(value)


def test_matching_versions_pass(tmp_path):
    write_metadata(tmp_path)
    assert check_versions(tmp_path, strict_npm=True) == ([], [])


def test_plugin_mismatch_is_blocking(tmp_path):
    write_metadata(tmp_path, plugin="3.9")
    errors, warnings = check_versions(tmp_path)
    assert errors and not warnings


def test_npm_migration_is_advisory_until_strict(tmp_path):
    write_metadata(tmp_path, npm="3.4.0")
    errors, warnings = check_versions(tmp_path)
    assert not errors and warnings
    errors, warnings = check_versions(tmp_path, strict_npm=True)
    assert errors and not warnings


@pytest.mark.parametrize("field", ["locked", "lock_root"])
def test_inconsistent_lock_is_always_blocking(tmp_path, field):
    write_metadata(tmp_path, **{field: "3.4.0"})
    errors, _ = check_versions(tmp_path)
    assert any("package-lock" in error for error in errors)


def test_missing_metadata_fails(tmp_path):
    write_metadata(tmp_path)
    (tmp_path / "package-lock.json").unlink()
    errors, _ = check_versions(tmp_path)
    assert errors


def test_malformed_metadata_fails(tmp_path):
    write_metadata(tmp_path)
    (tmp_path / "package.json").write_text("{", encoding="utf-8")
    errors, _ = check_versions(tmp_path)
    assert errors


def test_cli_exit_status(tmp_path):
    write_metadata(tmp_path, npm="3.4.0")
    assert main(["--root", str(tmp_path)]) == 0
    assert main(["--root", str(tmp_path), "--strict-npm"]) == 1
