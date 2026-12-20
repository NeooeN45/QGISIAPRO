"""Offline transcript tests for independent browser and QGIS clients."""
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from QGISIA2 import spatial_sessions as mod  # noqa: E402

SpatialSessions = mod.SpatialSessions
SessionError = mod.SessionError


def send(store, op, cid="chat-1", **fields):
    return store.apply({"action": op, "id": cid, "version": store.snapshot()["version"], **fields})


def start(store, rid="job-1", query="Liste les couches", cid="chat-1"):
    return send(store, "start", cid, request_id=rid, query=query)


def finish(store, rid="job-1", text="Deux couches.", cid="chat-1"):
    return store.finish(cid, rid, {"status": "completed", "content": text})


def assert_status(code, fn, *args, **kwargs):
    with pytest.raises(SessionError) as err:
        fn(*args, **kwargs)
    assert err.value.status == code
    assert str(err.value)
    return err.value


def test_browser_to_dock_draft_then_delivery_and_polling():
    s = SpatialSessions()
    assert s.snapshot() == {"version": 0, "active": None, "conversations": []}
    browser = send(s, "draft", draft="Liste les couches")
    dock = s.snapshot(since=0)
    assert browser == dock
    assert dock["active"] == "chat-1"
    assert dock["conversations"][0]["draft"] == "Liste les couches"
    pending = start(s)
    assert pending["conversations"][0] == {
        "id": "chat-1", "draft": "",
        "turns": [{"request_id": "job-1", "query": "Liste les couches", "result": None}],
    }
    assert s.history("chat-1") == []
    send(s, "draft", draft="Contrôle les routes")
    done = finish(s)
    assert done["conversations"][0]["draft"] == "Contrôle les routes"
    assert s.snapshot(since=1) == done
    assert s.snapshot(since=done["version"]) == {"version": done["version"]}
    assert s.history("chat-1") == [{"role": "user", "content": "Liste les couches"},
                                  {"role": "assistant", "content": "Deux couches."}]
    assert SpatialSessions().snapshot()["conversations"] == []


def test_clarify_on_other_surface_preserves_exact_choice_and_rejects_reuse():
    s = SpatialSessions()
    start(s, query="Compare A et B")
    result = {"status": "paused", "paused": True, "session_id": "local-foo", "content": "",
              "question": "Quel champ ?", "options": ["N° parcelle", " ref ", "ref"]}
    s.finish("chat-1", "job-1", result)
    result["options"].clear()
    state = s.snapshot()
    assert_status(400, send, s, "respond", selected_option="REF", request_id="job-2")
    assert s.snapshot() == state
    resumed = send(s, "respond", selected_option=" ref ", request_id="job-2")
    turns = resumed["conversations"][0]["turns"]
    assert turns[-2]["result"]["session_id"] == "local-foo"
    assert turns[-1]["query"] == " ref "
    assert turns[-2]["result"]["options"] == ["N° parcelle", " ref ", "ref"]
    assert_status(409, send, s, "respond", selected_option="ref", request_id="job-3")
    finish(s, rid="job-2")
    assert_status(409, send, s, "respond", selected_option="ref", request_id="job-3")
    assert [m["content"] for m in s.history("chat-1")] == [
        "Compare A et B", "Quel champ ?", " ref ", "Deux couches."
    ]


def test_concurrent_reservations_cannot_execute_same_write_twice():
    s = SpatialSessions()
    barrier = threading.Barrier(2)
    def submit(client):
        payload = {"action": "start", "id": "discussion", "version": 0, "request_id": client,
                   "query": "Crée un tampon de 25 m"}
        barrier.wait(timeout=3)
        try:
            return s.apply(payload)["version"]
        except SessionError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ("web", "qt"))) == [1, 409]
    turns = s.snapshot()["conversations"][0]["turns"]
    assert len(turns) == 1
    rid = turns[0]["request_id"]
    assert_status(409, start, s, "retry", cid="discussion")
    assert_status(409, send, s, "delete", "discussion")
    assert_status(409, finish, s, "wrong", cid="discussion")
    done = finish(s, rid=rid, cid="discussion")
    assert_status(409, finish, s, rid=rid, cid="discussion")
    assert_status(409, start, s, rid=rid, cid="discussion")
    assert s.snapshot() == done
    send(s, "delete", "discussion")
    assert_status(409, start, s, rid=rid, cid="different")


def test_stale_draft_does_not_replace_a_message_and_not_active_client_keeps_selection():
    s = SpatialSessions()
    a = send(s, "new")
    assert_status(409, send, s, "new")
    start(s)
    old = {"action": "draft", "id": "chat-1", "draft": "stale", "version": a["version"]}
    assert_status(409, s.apply, old)
    assert_status(404, send, s, "draft", "missing", draft="stale")
    send(s, "new", "chat-2")
    start(s, "second", cid="chat-2")
    assert finish(s)["active"] == "chat-2"
    assert send(s, "select")["active"] == "chat-1"
    assert finish(s, "second", cid="chat-2")["active"] == "chat-1"
    assert send(s, "delete")["active"] == "chat-2"
    assert send(s, "delete", "chat-2")["active"] is None
    assert_status(404, send, s, "select")
    assert_status(404, s.history, "chat-2")


def test_touch_and_clear_invalidate_stale_clients_and_delayed_completions():
    s = SpatialSessions()
    a = start(s)
    b = s.touch()
    assert a["conversations"] == b["conversations"] and b["version"] > a["version"]
    assert_status(409, send, s, "select", version=a["version"])
    empty = s.clear()
    assert empty == {"version": b["version"]+1, "active": None, "conversations": []}
    assert_status(409, finish, s)
    assert_status(409, start, s)
    assert_status(409, send, s, "new", version=b["version"])
    assert s.snapshot() == empty


def test_expiry_without_refresh_by_polling_and_per_chat_ttl():
    now = [0]
    s = SpatialSessions(ttl=10, clock=lambda: now[0])
    start(s)
    finish(s)
    now[0] = 4
    second = send(s, "new", "chat-2")
    now[0] = 9
    assert s.snapshot() == second
    now[0] = 10
    state = s.snapshot(since=second["version"])
    assert state["conversations"] == [{"id": "chat-2", "turns": [], "draft": ""}]
    now[0] = 14
    assert s.snapshot()["conversations"] == []
    assert_status(404, s.history, "chat-2")


@pytest.mark.parametrize("payload", [
    [], {}, {"action": [], "version": 0, "id": "chat"},
    {"action": "finish", "version": 0, "id": "chat", "result": {"content": "forged"}},
    {"action": "new", "version": False, "id": "chat"},
    {"action": "new", "version": -1, "id": "chat"},
    {"action": "new", "version": 0, "id": ["invalid"]},
    {"action": "new", "version": 0, "id": "../unsafe"},
    {"action": "new", "version": 0, "id": "chat", "api_keys": {"nvidia": "ignored"}},
    {"action": "draft", "version": 0, "id": "chat", "draft": "Bearer PRIVATE"},
    {"action": "draft", "version": 0, "id": "chat", "draft": "a\x00b"},
    {"action": "draft", "version": 0, "id": "chat", "draft": "\ud800"},
    {"action": "start", "version": 0, "id": "chat", "request_id": "x", "query": "x"*8193},
    {"action": "start", "version": 0, "id": "chat", "request_id": "x", "query": " "},
    {"action": "start", "version": 0, "id": "chat", "request_id": "x", "query": "nvapi-PRIVATEFAKE"},
])
def test_bad_clients_cannot_create_turns_or_leak_tokens(payload):
    s = SpatialSessions()
    err = assert_status(400, s.apply, payload)
    assert "PRIVATE" not in str(err)
    assert s.snapshot() == {"version": 0, "active": None, "conversations": []}


def test_result_is_snapshot_and_never_uses_credentials_or_raw_trace():
    s = SpatialSessions()
    start(s)
    result = {
        "engine": "local", "action": "delivery", "status": "review", "content": "Contrôle fait.",
        "evidence": {"counts": {"added": 1, "removed": 2, "tool_data": "PRIVATE"},
                     "review_reasons": ["features_removed"], "schema": {"compared": 2},
                     "audit": {"inspected": 2, "filtered": False, "bad": "PRIVATE"},
                     "api_keys": {"key": "PRIVATE"}, "raw": "PRIVATE"},
        "report_markdown": "# Rapport", "trace": [{"content": "PRIVATE"}], "iterations": 1,
        "api_keys": {"key": "PRIVATE"}, "tool_calls": 0, "headers": {"Authorization": "PRIVATE"},
    }
    out = s.finish("chat-1", "job-1", result)
    result["evidence"]["counts"]["added"] = 10
    out["conversations"][0]["turns"][0]["result"]["evidence"]["audit"].clear()
    snapshot = s.snapshot()
    assert "PRIVATE" not in json.dumps(snapshot)
    public = snapshot["conversations"][0]["turns"][0]["result"]
    assert public["report_markdown"] == "# Rapport"
    assert public["evidence"]["counts"] == {"added": 1, "removed": 2}
    assert public["evidence"]["audit"] == {"inspected": 2, "filtered": False}
    assert public["evidence"]["review_reasons"] == ["features_removed"]


@pytest.mark.parametrize("result", [
    {"content": "x"*70000}, {"trace": "PRIVATE"}, None, {"status": "paused"},
    {"error": "Traceback (most recent call last) PRIVATE"},
    {"content": "sk-PRIVATEFAKE"}, {"content": "OK", "evidence": {"features": float("nan")}},
    {"paused": True, "session_id": "local-1", "question": "?", "options": ["A", "A"]},
])
def test_bad_results_are_never_successful_and_do_not_block_following_turns(result):
    s = SpatialSessions()
    start(s)
    out = s.finish("chat-1", "job-1", result)
    assert out["conversations"][0]["turns"][0]["result"]["status"] == "review"
    assert "PRIVATE" not in json.dumps(out)
    start(s, "next")


def test_recent_history_is_bounded_and_does_not_cross_provider_boundary():
    s = SpatialSessions()
    for i in range(20):
        start(s, str(i), query=f"Question {i}")
        finish(s, str(i), text=f"Réponse {i}")
    history = s.history("chat-1")
    assert len(history) == 2*mod.MAX_HISTORY_PAIRS
    assert [m["content"] for m in s.history("chat-1", since=19)] == ["Question 19", "Réponse 19"]
    start(s, "failed")
    s.finish("chat-1", "failed", {"error": "Erreur locale"})
    start(s, "pending")
    assert not s.history("chat-1", since=20)
    assert_status(400, s.history, "chat-1", since=-1)
    finish(s, "pending", text="x"*20000)
    assert sum(len(m["content"]) for m in s.history("chat-1")) <= mod.MAX_HISTORY_CHARS


def test_caps_refuse_before_execution_without_silent_history_loss(monkeypatch):
    s = SpatialSessions()
    monkeypatch.setattr(mod, "MAX_CHATS", 1)
    monkeypatch.setattr(mod, "MAX_TURNS", 1)
    start(s)
    current = finish(s)
    assert_status(409, start, s, "b")
    assert_status(409, send, s, "new", "chat-2")
    assert s.snapshot() == current
    monkeypatch.setattr(mod, "MAX_RECEIPTS", 1)
    send(s, "delete")
    assert_status(429, start, s, "new")


def test_expire_pauses_only_retires_matching_unresolved_choice():
    s = SpatialSessions()
    for cid in ("one", "two"):
        start(s, rid=cid, cid=cid)
        s.finish(cid, cid, {"paused": True, "session_id": cid, "question": "Champ ?", "options": ["ref"]})
    before = s.snapshot()
    s.expire_pauses({"one"})
    after = s.snapshot()
    assert after["version"] == before["version"] + 1
    assert after["conversations"][1] == before["conversations"][1]
    result = after["conversations"][0]["turns"][0]["result"]
    assert result["reason"] == "clarification_expired" and "session_id" not in result
    assert_status(409, send, s, "respond", "one", selected_option="ref", request_id="r")
    s.expire_pauses({"one"})
    assert s.snapshot() == after
