"""Check release version consistency without importing QGIS or npm.

VERSION is the canonical release version. A two-component QGIS version (3.10)
is equivalent to a three-component npm version (3.10.0). The plugin metadata
must match VERSION; npm version drift is initially advisory while migrating the
existing package identifiers. Use --strict-npm to require full consistency.
"""
from __future__ import annotations

import argparse
import configparser
import json
from pathlib import Path
import re
import sys


def normalize_version(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise ValueError(f"release version is not a string: {value!r}")
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)(?:\.(0|[1-9]\d*))?", value.strip())
    if not match:
        raise ValueError(f"expected stable x.y or x.y.z release version: {value!r}")
    return tuple(int(part or 0) for part in match.groups())


def check_versions(root: Path, strict_npm: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        version = normalize_version((root / "VERSION").read_text(encoding="utf-8").strip())
        metadata = configparser.ConfigParser(interpolation=None)
        with (root / "QGISIA2" / "metadata.txt").open(encoding="utf-8") as file:
            metadata.read_file(file)
        plugin = normalize_version(metadata["general"]["version"])
        if version != plugin:
            errors.append(f"VERSION {version} != QGISIA2/metadata.txt {plugin}")

        package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
        npm = normalize_version(package["version"])
        locked = normalize_version(lock["version"])
        locked_package = normalize_version(lock["packages"][""]["version"])
        if npm != locked or npm != locked_package:
            errors.append("package.json and root package-lock.json versions do not agree")
        if version != npm:
            (errors if strict_npm else warnings).append(
                f"VERSION {version} != package.json {npm}; synchronize the npm release version"
            )
    except (OSError, configparser.Error, KeyError, TypeError, ValueError) as exc:
        errors.append(f"cannot validate version metadata: {exc}")
    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--strict-npm", action="store_true")
    args = parser.parse_args(argv)
    errors, warnings = check_versions(args.root, args.strict_npm)
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        return 1
    print("Release version metadata check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
