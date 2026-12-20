"""Deterministic lifecycle tests: no QGIS, provider, network or filesystem writes."""
from __future__ import annotations

import copy
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "QGISIA2"))
import agent_tools as at  # noqa: E402


@pytest.fixture(autouse=True)
def reset_sessions():
    with at._SESSION_LOCK:
        at._AGENT_SESSIONS.clear()
    yield
    with at._SESSION_LOCK:
        at._AGENT_SESSIONS.clear()


def call(name, args, cid):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def response(*calls, content=None):
    return {"choices": [{"message": {"content": content, "tool_calls": list(calls)}}]}


def ask(cid="ask", question="Quel mode ?", options=None):
    return call("ask_user", {"question": question, "options": options or ["A", "B"]}, cid)


def scripted(*answers):
    seen = []

    def chat(**kwargs):
        seen.append(copy.deepcopy(kwargs["messages"]))
        return answers[len(seen) - 1]

    return chat, seen


def dispatch_stub(monkeypatch, fn=None):
    calls = []

    def dispatch(name, args, **kwargs):
        calls.append((name, args))
        return fn(name, args) if fn else '{"ok": true}'

    monkeypatch.setattr(at, "execute_tool_call", dispatch)
    return calls


def run(chat, **kwargs):
    return at.run_tool_loop([{"role": "user", "content": "test SIG"}], {}, chat_fn=chat, **kwargs)


def tool_ids(msgs):
    return [msg["tool_call_id"] for msg in msgs if msg["role"] == "tool"]


def test_multi_pause_preserves_budget_trace_complete_batch_ids_and_new_callbacks(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, seen = scripted(
        response(call("getLayersList", {}, "read"), ask("q1"),
                 call("addDataSource", {"sourceId": "osm-standard"}, "deferred-write"),
                 ask("deferred-question")),
        response(call("addDataSource", {"sourceId": "osm-standard"}, "write-reissued"), ask("q2")),
        response(content="Voici le résultat."),
    )
    initial_events = []
    first = run(chat, max_iters=3, max_tool_calls=6, on_event=initial_events.append)
    assert first["status"] == "paused" and first["paused"]
    assert first["iterations"] == 1 and first["tool_calls"] == 4
    assert [entry["outcome"] for entry in first["trace"]] == ["success", "paused", "skipped", "skipped"]
    assert dispatch == [("getLayersList", {})]
    # Calling consumer must not mutate the retained session's trace/options.
    first["trace"][0]["tool"] = "tampered"
    old_event_count = len(initial_events)
    resumed_events = []
    second = at.resume_tool_loop(first["session_id"], "A", on_event=resumed_events.append)
    assert second["status"] == "paused" and second["iterations"] == 2 and second["tool_calls"] == 6
    assert len(initial_events) == old_event_count
    assert resumed_events[0]["outcome"] == "answered"
    assert tool_ids(seen[1]) == ["read", "q1", "deferred-write", "deferred-question"]
    assert second["trace"][0]["tool"] == "getLayersList"
    assert dispatch == [("getLayersList", {}), ("addDataSource", {"sourceId": "osm-standard"})]
    prior_resumed_events = len(resumed_events)
    final = at.resume_tool_loop(second["session_id"], "B")
    assert final["status"] == "completed" and final["iterations"] == 3 and final["tool_calls"] == 6
    assert final["content"] == "Voici le résultat."
    assert tool_ids(seen[2]) == ["read", "q1", "deferred-write", "deferred-question", "write-reissued", "q2"]
    assert len(final["trace"]) == 8
    assert len(resumed_events) == prior_resumed_events
    assert len(seen) == 3


def test_choice_cannot_be_forged_and_session_is_single_use(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, seen = scripted(response(ask()), response(content="Fini."))
    first = run(chat)
    session_id = first["session_id"]
    for invalid in ("C", " A", ["A"], None):
        invalid_result = at.resume_tool_loop(session_id, invalid)
        assert invalid_result["status"] == "failed"
        assert invalid_result["reason"] == "invalid_choice"
        assert session_id in at._AGENT_SESSIONS
        assert len(seen) == 1
    assert at.resume_tool_loop(session_id, "A")["status"] == "completed"
    repeated = at.resume_tool_loop(session_id, "A")
    assert repeated["status"] == "failed"
    assert repeated["reason"] == "unknown_or_expired_session"
    assert dispatch == [] and len(seen) == 2


def test_ttl_is_monotone_and_inclusive(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(at.time, "monotonic", lambda: now[0])
    chat, seen = scripted(response(ask()))
    first = run(chat)
    sid = first["session_id"]
    now[0] += at._SESSION_TTL_SECONDS
    expired = at.resume_tool_loop(sid, "A")
    assert expired["reason"] == "session_expired"
    assert expired["status"] == "failed"
    assert sid not in at._AGENT_SESSIONS and len(seen) == 1


def test_concurrent_replies_cannot_both_resume():
    chat, seen = scripted(response(ask()), response(content="OK"))
    first = run(chat)
    barrier = threading.Barrier(2)
    answers = []

    def reply():
        barrier.wait()
        answers.append(at.resume_tool_loop(first["session_id"], "A"))

    t1 = threading.Thread(target=reply)
    t2 = threading.Thread(target=reply)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sorted(result["status"] for result in answers) == ["completed", "failed"]
    assert len(seen) == 2


def test_budget_does_not_open_a_pause_on_last_iteration():
    chat, seen = scripted(response(ask()))
    result = run(chat, max_iters=1)
    assert result["status"] == "failed" and result["reason"] == "iteration_limit"
    assert result["iterations"] == 1 and result["tool_calls"] == 1
    assert not result.get("paused") and not at._AGENT_SESSIONS
    assert len(seen) == 1


def test_tool_budget_shared_across_pause_and_deferred_siblings(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, seen = scripted(response(ask(), call("addDataSource", {"sourceId": "x"}, "deferred")),
                            response(call("getLayersList", {}, "attempt")))
    first = run(chat, max_iters=4, max_tool_calls=2)
    result = at.resume_tool_loop(first["session_id"], "A")
    assert result["reason"] == "tool_call_limit" and result["status"] == "failed"
    assert result["tool_calls"] == 2 and result["iterations"] == 2
    assert len(seen) == 2 and not dispatch
    assert tool_ids(seen[1]) == ["ask", "deferred"]


def test_oversized_and_ambiguous_batches_are_rejected_before_dispatch(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    big = response(*(call("getLayersList", {}, str(i)) for i in range(at._MAX_CALLS_PER_BATCH + 1)))
    chat, _ = scripted(big)
    assert run(chat)["reason"] == "tool_call_limit"
    chat, _ = scripted(response(call("getLayersList", {}, "same"), ask("same")))
    assert run(chat)["reason"] == "invalid_tool_batch"
    assert not dispatch


@pytest.mark.parametrize("raw", [
    "{not json", "[]", "null", "true", '{"x":NaN}', '{"x":1e999}',
    '{"x":1,"x":2}', [{"x": 1}], {1: "not-string"}, None,
])
def test_bad_arguments_never_become_an_executable_empty_object(monkeypatch, raw):
    dispatch = dispatch_stub(monkeypatch)
    malformed = {"id": "bad", "function": {"name": "getLayersList", "arguments": raw}}
    chat, seen = scripted(response(malformed), response(content="OK"))
    result = run(chat)
    assert not dispatch
    assert result["status"] == "failed"
    assert result["trace"][0]["reason"] == "invalid_arguments"
    assert tool_ids(seen[1]) == ["bad"]
    parsed = at.parse_tool_calls(response(malformed))
    assert parsed[0]["arguments"] == {} and parsed[0]["invalid_arguments"]


@pytest.mark.parametrize("name,args", [
    ("zoomToLayer", {}),
    ("setLayerOpacity", {"layerId": "layer", "opacity": 2}),
    ("setLayerOpacity", {"layerId": "layer", "opacity": True}),
    ("setLayerVisibility", {"layerId": "layer", "visible": "yes"}),
    ("computeSpectralIndex", {"layerId": "l", "indexId": "fiction", "bandMap": {}}),
    ("loadSatelliteBands", {"bbox": "0,0,1,1", "bands": [1]}),
])
def test_schema_validation_precedes_dispatch(monkeypatch, name, args):
    dispatch = dispatch_stub(monkeypatch)
    chat, _ = scripted(response(call(name, args, "bad")), response(content="Fini."))
    result = run(chat)
    assert not dispatch and result["status"] == "failed"
    assert result["trace"][0]["reason"] == "invalid_arguments"


@pytest.mark.parametrize("options", [["x"], ["X", " X "], ["" ,"Y"], [" " ,"Y"], ["x", 1]])
def test_non_unique_or_invalid_ask_options_never_pause(monkeypatch, options):
    native_calls = []
    monkeypatch.setattr(at, "execute_native_tool", lambda *args, **kw: native_calls.append(args))
    chat, _ = scripted(response(ask(options=options)), response(content="Fini."))
    result = run(chat)
    assert result["status"] == "failed"
    assert not native_calls and not at._AGENT_SESSIONS


def test_repeated_read_errors_suppressed_but_changed_read_and_verification_allowed(monkeypatch):
    def execute(_name, args):
        return '{"ok": false, "error": "unavailable"}' if args["layerId"] == "old" else '{"ok": true}'

    dispatch = dispatch_stub(monkeypatch, execute)
    # list_data_sources uses native dispatch; a bridge read is getLayersList.
    monkeypatch.setattr(at, "native_tool_names", lambda: [])
    monkeypatch.setattr(at, "_READ_ONLY_TOOLS", at._READ_ONLY_TOOLS | {"zoomToLayer"})
    chat, _ = scripted(
        response(call("zoomToLayer", {"layerId": "old"}, "x")),
        response(call("zoomToLayer", {"layerId": "old"}, "x2"),
                 call("zoomToLayer", {"layerId": "new"}, "y")),
        response(content="Vérification terminée."),
    )
    result = run(chat)
    assert dispatch == [("zoomToLayer", {"layerId": "old"}), ("zoomToLayer", {"layerId": "new"})]
    assert [entry["outcome"] for entry in result["trace"]] == ["error", "blocked", "success"]
    assert result["trace"][1]["reason"] == "repeated_failed_call"
    assert result["status"] == "partial"


def test_identical_successful_write_not_reexecuted_with_reordered_keys(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, _ = scripted(
        response(call("renameLayer", {"layerId": "l", "name": "new"}, "w1")),
        response(call("renameLayer", {"name": "new", "layerId": "l"}, "w2")),
        response(content="Terminé."),
    )
    result = run(chat)
    assert len(dispatch) == 1 and result["trace"][1]["reason"] == "repeated_write"
    assert result["status"] == "partial"


def test_uncertain_mutation_never_retried_even_changed_arguments_or_other_write(monkeypatch):
    def execute(name, _args):
        if name == "addDataSource":
            raise TimeoutError("transport")
        return '{"ok": true}'

    dispatch = dispatch_stub(monkeypatch, execute)
    chat, seen = scripted(
        response(call("addDataSource", {"sourceId": "osm"}, "w1")),
        response(call("addDataSource", {"sourceId": "osm"}, "w2"),
                 call("addDataSource", {"sourceId": "other"}, "w3"),
                 call("renameLayer", {"layerId": "x", "name": "new"}, "w4"),
                 call("getLayersList", {}, "verify")),
        response(content="Situation à vérifier."),
    )
    result = run(chat)
    assert dispatch == [("addDataSource", {"sourceId": "osm"}), ("getLayersList", {})]
    assert result["status"] == "partial" and result["reason"] == "uncertain_write"
    assert result["trace"][1]["reason"] == "repeated_failed_call"
    assert [entry["reason"] for entry in result["trace"][2:4]] == ["uncertain_write", "uncertain_write"]
    assert tool_ids(seen[2]) == ["w1", "w2", "w3", "w4", "verify"]


def test_actual_security_block_does_not_mark_mutation_uncertain(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    monkeypatch.setattr(at, "safety_check", lambda name, *a: (False, "blocked") if name == "runScript" else (True, ""))
    chat, _ = scripted(
        response(call("runScript", {"script": "blocked"}, "s"), call("getLayersList", {}, "r")),
        response(content="Fini"),
    )
    result = run(chat)
    assert dispatch == [("getLayersList", {})]
    assert result["status"] == "partial" and result["reason"] == "tool_failures"
    assert result["trace"][0]["blocked"]


def test_llm_error_cannot_claim_completion_and_preserves_prior_trace(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, _ = scripted(response(call("getLayersList", {}, "read")))
    result = run(chat)
    assert dispatch and result["status"] == "partial" and result["reason"] == "model_error"
    assert len(result["trace"]) == 1 and result["iterations"] == 2


def test_invalid_or_empty_final_response_not_completed(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, _ = scripted(response(content=None))
    assert run(chat)["reason"] == "empty_model_response"
    chat, _ = scripted(response(content="Bonjour"))
    direct = run(chat)
    assert direct["status"] == "completed" and direct["content"] == "Bonjour"
    assert not dispatch


def test_mutated_returned_options_do_not_modify_the_authorized_options():
    chat, _ = scripted(response(ask()), response(content="OK"))
    pause = run(chat)
    pause["options"][0] = "outside"
    assert at.resume_tool_loop(pause["session_id"], "outside")["reason"] == "invalid_choice"
    assert at.resume_tool_loop(pause["session_id"], "A")["status"] == "completed"


def test_non_function_tool_type_rejects_entire_batch(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    strange = call("getLayersList", {}, "wrong")
    strange["type"] = "computer"
    chat, _ = scripted(response(call("getLayersList", {}, "read"), strange))
    assert run(chat)["reason"] == "invalid_tool_batch"
    assert not dispatch


def test_integral_float_does_not_bypass_write_fingerprint(monkeypatch):
    dispatch = dispatch_stub(monkeypatch)
    chat, _ = scripted(
        response(call("setLayerOpacity", {"layerId": "l", "opacity": 1}, "w1")),
        response(call("setLayerOpacity", {"layerId": "l", "opacity": 1.0}, "w2")),
        response(content="OK"),
    )
    result = run(chat)
    assert len(dispatch) == 1 and result["trace"][1]["reason"] == "repeated_write"


def test_context_budget_stops_before_provider_call(monkeypatch):
    monkeypatch.setattr(at, "_MAX_CONTEXT_CHARS", 1)
    chat, seen = scripted(response(content="OK"))
    result = run(chat)
    assert result["reason"] == "context_limit" and result["status"] == "failed"
    assert result["iterations"] == 0 and not seen
