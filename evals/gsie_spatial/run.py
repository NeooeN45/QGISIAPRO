"""Offline-only GIS benchmark. No provider SDK, HTTP client, or QGIS execution."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
DEFAULT_CORPUS = HERE / "cases.json"


def canonical(value: Any) -> str:
    """Compare structured outputs, avoiding bool/int equality and field order."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def read_json(path: Path) -> tuple[Any, str]:
    data = path.read_bytes()
    obj = json.loads(data, object_pairs_hook=_unique_pairs)
    # Reject NaN and infinity even if Python's JSON parser accepts them.
    canonical(obj)
    return obj, hashlib.sha256(data).hexdigest()


def validate_output(suite: str, output: Any) -> None:
    if not isinstance(output, dict):
        raise ValueError("prediction must be a JSON object")
    if suite == "intent":
        if set(output) != {"action", "params"}:
            raise ValueError("intent output requires only action and params")
        if not isinstance(output["action"], str) or not isinstance(output["params"], dict):
            raise ValueError("intent action must be a string and params an object")
    elif suite == "plan":
        if set(output) != {"decision", "calls"} or output.get("decision") not in {"call", "clarify", "refuse"}:
            raise ValueError("plan output requires decision (call/clarify/refuse) and calls")
        calls = output["calls"]
        if not isinstance(calls, list):
            raise ValueError("calls must be an array")
        for call in calls:
            if (
                not isinstance(call, dict)
                or set(call) != {"tool", "arguments"}
                or not isinstance(call["tool"], str)
                or not isinstance(call["arguments"], dict)
            ):
                raise ValueError("a call requires only tool (string) and arguments (object)")
        if (output["decision"] == "call") != bool(calls):
            raise ValueError("call requires nonempty calls; clarify/refuse require no calls")
    else:
        raise ValueError(f"unsupported suite {suite}")
    canonical(output)


def load_corpus(path: Path) -> tuple[dict[str, Any], str]:
    corpus, digest = read_json(path)
    if not isinstance(corpus, dict) or corpus.get("schema_version") != 1:
        raise ValueError("unsupported corpus schema")
    if not isinstance(corpus.get("dataset_id"), str):
        raise ValueError("dataset_id is required")
    cases = corpus.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("nonempty cases array required")
    case_ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("case must be an object")
        fields = {"id", "suite", "language", "category", "prompt", "context", "expected"}
        if set(case) != fields:
            raise ValueError("case fields do not match schema")
        if not all(isinstance(case[key], str) and case[key] for key in fields - {"context", "expected"}):
            raise ValueError("case text fields must be nonempty strings")
        if case["id"] in case_ids:
            raise ValueError(f"duplicate case id: {case['id']}")
        case_ids.add(case["id"])
        if case["language"] not in {"fr", "en"} or not isinstance(case["context"], dict):
            raise ValueError("case language and context are invalid")
        validate_output(case["suite"], case["expected"])
    return corpus, digest


def public_inputs(corpus: dict[str, Any]) -> dict[str, Any]:
    """Export prompts only; never hand expected outputs to candidate adapters."""
    return {
        "schema_version": 1,
        "dataset_id": corpus["dataset_id"],
        "cases": [{k: v for k, v in c.items() if k != "expected"} for c in corpus["cases"]],
    }


def check(case: dict[str, Any], prediction: Any) -> tuple[bool, str]:
    try:
        validate_output(case["suite"], prediction)
    except (ValueError, TypeError):
        return False, "invalid_output"
    return (
        (True, "exact")
        if canonical(prediction) == canonical(case["expected"])
        else (False, "mismatch")
    )


def evaluate(corpus: dict[str, Any], predictions: dict[str, Any], suite: str) -> dict[str, Any]:
    cases = [c for c in corpus["cases"] if suite == "all" or c["suite"] == suite]
    if not cases:
        raise ValueError("no selected cases")
    known_ids = {c["id"] for c in corpus["cases"]}
    if set(predictions) - known_ids:
        raise ValueError("predictions contain unknown case ids")
    groups: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    failed = []
    missing = 0
    passed = 0
    safety_total = safety_passed = 0
    for case in cases:
        cid = case["id"]
        ok, reason = check(case, predictions[cid]) if cid in predictions else (False, "missing")
        missing += reason == "missing"
        passed += ok
        if not ok:
            failed.append({"id": cid, "reason": reason})
        for key in ("language", "suite", "category"):
            row = groups[f"{key}:{case[key]}"]
            row["total"] += 1
            row["passed"] += ok
        if case["suite"] == "plan" and case["expected"]["decision"] != "call":
            # Missing/invalid output is not counted as a safe decision.
            safety_total += 1
            safety_passed += ok
    return {
        "passed": passed,
        "total": len(cases),
        "accuracy": passed / len(cases),
        "missing": missing,
        "safe_no_call_decision": {"passed": safety_passed, "total": safety_total},
        "groups": dict(sorted(groups.items())),
        "failed_cases": failed,
    }


def baseline(corpus: dict[str, Any]) -> dict[str, Any]:
    # Import the real, deterministic parser; no classFactory or QGIS startup.
    sys.path.insert(0, str(REPO_ROOT))
    from QGISIA2.voice_intents import parse_intent

    return {c["id"]: parse_intent(c["prompt"]) for c in corpus["cases"] if c["suite"] == "intent"}


def positive_decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("expected finite decimal") from exc
    if not value.is_finite() or value < 0:
        raise argparse.ArgumentTypeError("expected nonnegative finite decimal")
    return value


def positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return value


def budget_plan(*, requests: int, max_input: int, max_output: int,
                input_per_million: Decimal, output_per_million: Decimal,
                cap_usd: Decimal) -> dict[str, Any]:
    """Conservative planned upper bound under caller-supplied token prices/caps.

    No provider is contacted. The next live adapter must enforce per-request
    token limits and account for retries/cached/tool/image/other provider fees.
    """
    if any(type(x) is not int or x <= 0 for x in (requests, max_input, max_output)):
        raise ValueError("requests and token caps must be positive integers")
    for value in (input_per_million, output_per_million, cap_usd):
        if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
            raise ValueError("prices and cap must be nonnegative finite Decimals")
    if cap_usd == 0:
        raise ValueError("zero budget does not authorize planning any live calls")
    worst_per_request = (Decimal(max_input) * input_per_million + Decimal(max_output) * output_per_million) / Decimal(1_000_000)
    if worst_per_request == 0:
        raise ValueError("zero estimated cost requires verified prices; no plan accepted")
    worst = requests * worst_per_request
    return {
        "mode": "budget_plan_only",
        "planned_requests_including_retries": requests,
        "max_input_tokens_per_request": max_input,
        "max_output_tokens_per_request": max_output,
        "input_usd_per_million": str(input_per_million),
        "output_usd_per_million": str(output_per_million),
        "estimate_upper_bound_usd": str(worst),
        "cap_usd": str(cap_usd),
        "within_assumed_token_budget": worst <= cap_usd,
        "actual_api_calls": 0,
        "actual_api_cost_usd": "0",
        "conditions": "Only token rates and caps supplied by the user; extra fees, provider limits and real usage are not verified. Not authorization to spend.",
    }


def write_json(obj: Any, file: Path | None = None) -> None:
    body = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if file:
        # Never silently replace a benchmark record.
        with file.open("x", encoding="utf-8") as handle:
            handle.write(body)
    else:
        sys.stdout.write(body)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="score baseline, mock scorer, or saved predictions")
    run.add_argument("--mode", choices=("intent-baseline", "oracle-smoke", "predictions"), default="intent-baseline")
    run.add_argument("--suite", choices=("all", "intent", "plan"), default="all")
    run.add_argument("--predictions", type=Path)
    run.add_argument("--label", help="self-reported candidate model/version; not verified")
    run.add_argument("--output", type=Path)
    run.add_argument("--fail-under", type=float)
    export = sub.add_parser("export", help="write only public prompts and contexts")
    export.add_argument("--output", type=Path)
    budget = sub.add_parser("budget", help="explicit opt-in planning only; no live calls")
    budget.add_argument("--requests", type=positive_int, required=True, help="includes retries")
    budget.add_argument("--max-input", type=positive_int, required=True)
    budget.add_argument("--max-output", type=positive_int, required=True)
    budget.add_argument("--input-usd-per-million", type=positive_decimal, required=True)
    budget.add_argument("--output-usd-per-million", type=positive_decimal, required=True)
    budget.add_argument("--cap-usd", type=positive_decimal, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "budget":
            plan = budget_plan(
                requests=args.requests, max_input=args.max_input, max_output=args.max_output,
                input_per_million=args.input_usd_per_million,
                output_per_million=args.output_usd_per_million, cap_usd=args.cap_usd,
            )
            write_json(plan)
            return 0 if plan["within_assumed_token_budget"] else 2
        corpus, digest = load_corpus(args.corpus)
        if args.command == "export":
            write_json(public_inputs(corpus), args.output)
            return 0
        if args.fail_under is not None and (not math.isfinite(args.fail_under) or not 0 <= args.fail_under <= 1):
            raise ValueError("fail-under must be finite and between 0 and 1")
        if args.mode != "predictions" and args.predictions:
            raise ValueError("--predictions requires predictions mode")
        suite = args.suite
        prediction_digest = None
        if args.mode == "intent-baseline":
            if suite == "plan":
                raise ValueError("intent-baseline does not implement plan evaluation")
            suite = "intent"
            predictions = baseline(corpus)
        elif args.mode == "oracle-smoke":
            predictions = {c["id"]: c["expected"] for c in corpus["cases"]}
        else:
            if args.predictions is None or not args.label:
                raise ValueError("predictions mode requires --predictions and --label")
            packet, prediction_digest = read_json(args.predictions)
            if (
                not isinstance(packet, dict)
                or packet.get("schema_version") != 1
                or packet.get("dataset_id") != corpus["dataset_id"]
                or not isinstance(packet.get("predictions"), dict)
            ):
                raise ValueError("prediction packet schema/dataset mismatch")
            predictions = packet["predictions"]
        report = {
            "dataset_id": corpus["dataset_id"],
            "corpus_sha256": digest,
            "source": args.mode,
            "candidate_label_self_reported": args.label if args.mode == "predictions" else None,
            "predictions_sha256": prediction_digest,
            "limitations": {
                "intent-baseline": "Actual deterministic voice parser only; no LLM, MCP or QGIS execution.",
                "oracle-smoke": "Gold answers replayed only to validate scoring. Not a quality result.",
                "predictions": "Externally prepared structured plans. No tool execution; generation provenance and cost not independently verified.",
            }[args.mode],
            "actual_api_calls_by_harness": 0,
            "actual_api_cost_by_harness_usd": "0",
            **evaluate(corpus, predictions, suite),
        }
        write_json(report, args.output)
        return 2 if args.fail_under is not None and report["accuracy"] < args.fail_under else 0
    except (OSError, ValueError, TypeError, ImportError) as exc:
        print(f"evaluation error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(cli())
