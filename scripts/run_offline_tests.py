"""Run the qualified, deterministic spatial tests without QGIS or live APIs.

Add a test file only after demonstrating that it runs offline with the CI
dependencies. Do not use blanket discovery here: tests/manual and the gateway
integration scripts are explicitly opt-in. Security and ZIP tests run in their
own CI steps.
"""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OFFLINE_SPATIAL_TESTS = (
    "tests/test_spatial_sessions.py",
    "tests/test_spatial_tools.py",
    "tests/test_spatial_ollama.py",
    "tests/test_spatial_api.py",
    "tests/test_spatial_runtime.py",
    "tests/test_agent_tools.py",
    "tests/test_agent_stream_events.py",
    "tests/test_ask_user.py",
    "tests/test_agent_tool_lifecycle.py",
    "tests/test_gateway_runtime.py",
    "tests/test_gateway_installation.py",
    "tests/test_gateway_tool_routing.py",
    "tests/test_intent_autonomy.py",
    "tests/test_metric_buffer.py",
    "tests/test_layer_comparison.py",
    "tests/test_local_assistant.py",
    "tests/test_geo_utils.py",
    "tests/test_change_classes.py",
    "tests/test_classification.py",
    "tests/test_cluster_utils.py",
    "tests/test_layout_specs.py",
    "tests/test_legend_normalizer.py",
    "tests/test_palettes.py",
    "tests/test_raster_style.py",
    "tests/test_spectral_indices.py",
    "tests/test_stac_assets.py",
    "tests/test_stac_collections.py",
    "tests/test_study_plan.py",
    "tests/test_study_actions.py",
    "tests/test_suitability_presets.py",
    "tests/test_terrain_formulas.py",
    "tests/test_voice_intents.py",
    "tests/test_atlas_specs.py",
    "tests/test_report_templates.py",
    "tests/test_predict_trend.py",
    "tests/test_pipeline_engine.py",
    "tests/test_release_versions.py",
)


def main():
    return subprocess.call(
        [sys.executable, "-m", "pytest", "-q", *OFFLINE_SPATIAL_TESTS], cwd=ROOT
    )


if __name__ == "__main__":
    raise SystemExit(main())
