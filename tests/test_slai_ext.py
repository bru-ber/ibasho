"""Focused tests for slAI V0 fork extensions in ibasho.slai_ext."""

from __future__ import annotations

import argparse
import asyncio
import json
import types
from unittest.mock import Mock

from ibasho import slai_ext
from ibasho.api import Api, ApiError


POSE = {
    "region": "Example Region",
    "pos": [228.3, 99.1, 77.0],
    "heading": 90,
    "sitting": False,
    "flying": True,
}


def test_clear_stale_self_identity_resets_daemon_fields():
    dummy = types.SimpleNamespace(self_id="11111111-1111-1111-1111-111111111111", self_names={"display_name": "Old"})
    slai_ext.clear_stale_self_identity(dummy)
    assert dummy.self_id == ""
    assert dummy.self_names == {}


def test_daemon_on_startup_state_clears_stale_self_identity():
    from ibasho.daemon import Daemon

    d = object.__new__(Daemon)
    d.login_state = ""
    d.login_failed = True
    d.logged_out = "previous"
    d.self_id = "stale-avatar-id"
    d.self_names = {"display_name": "Stale"}
    d.vstate = types.SimpleNamespace(logged_in=False)

    created = []

    async def fake_on_logged_in():
        return None

    d.on_logged_in = fake_on_logged_in

    async def run():
        orig = asyncio.create_task

        def capture(coro):
            task = orig(coro)
            created.append(task)
            return task

        asyncio.create_task = capture
        try:
            d.on_startup_state({"str": "STATE_STARTED"})
            assert d.self_id == ""
            assert d.self_names == {}
            assert d.vstate.logged_in is True
            for t in created:
                await t
        finally:
            asyncio.create_task = orig

    asyncio.run(run())


def test_status_json_skips_money_balance(monkeypatch):
    from ibasho.cli import lifecycle, money

    calls = []

    monkeypatch.setattr(
        lifecycle,
        "status",
        lambda ctx, ns: calls.append(("status", ns.json)),
    )
    monkeypatch.setattr(
        money,
        "balance",
        lambda ctx, ns: calls.append(("balance", None)),
    )
    ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(token_file=types.SimpleNamespace(exists=lambda: True)),
        api=types.SimpleNamespace(is_up=lambda: {"logged_in": True}),
    )

    slai_ext.run_status(ctx, json_output=True)
    assert calls == [("status", True)]

    calls.clear()
    slai_ext.run_status(ctx, json_output=False)
    assert calls == [("status", False), ("balance", None)]


def test_run_pose_returns_native_state_as_json():
    api = types.SimpleNamespace(op=Mock(return_value=POSE))
    ctx = types.SimpleNamespace(api=api)

    assert json.loads(slai_ext.run_pose(ctx)) == POSE
    api.op.assert_called_once_with("IbashoAgent", "pose")


def test_run_pose_propagates_native_error():
    import pytest

    api = Api(types.SimpleNamespace(http_port=0))
    api.cmd = Mock(return_value={"error": "no avatar"})
    ctx = types.SimpleNamespace(api=api)

    with pytest.raises(ApiError, match=r"IbashoAgent\.pose: no avatar"):
        slai_ext.run_pose(ctx)
    api.cmd.assert_called_once_with("IbashoAgent", "pose", None, timeout=15)


def test_mcp_pose_has_no_arguments_and_returns_only_json_text(monkeypatch):
    import pytest

    pytest.importorskip("mcp")
    from mcp import Client

    from ibasho import mcp_server

    api = types.SimpleNamespace(op=Mock(return_value=POSE))
    monkeypatch.setattr(mcp_server.Ctx, "api", property(lambda ctx: api))

    async def exercise():
        server = mcp_server.build()
        async with Client(server) as client:
            tools = await client.list_tools()
            pose = next(tool for tool in tools.tools if tool.name == "pose")
            assert pose.annotations.read_only_hint is True
            assert pose.input_schema.get("properties", {}) == {}
            assert pose.input_schema.get("required", []) == []

            result = await client.call_tool("pose", {})
            assert not result.is_error
            assert result.structured_content is None
            assert [block.type for block in result.content] == ["text"]
            assert json.loads(result.content[0].text) == POSE
            api.op.assert_called_once_with("IbashoAgent", "pose")

            api.op.reset_mock()
            api.op.side_effect = ApiError("IbashoAgent.pose: no avatar")
            result = await client.call_tool("pose", {})
            assert result.is_error
            assert [block.type for block in result.content] == ["text"]
            assert "IbashoAgent.pose: no avatar" in result.content[0].text
            api.op.assert_called_once_with("IbashoAgent", "pose")

    asyncio.run(exercise())


def test_serialize_wake_includes_raw_metadata():
    wake = types.SimpleNamespace(
        line="notify TeleportLure from Bob",
        seq=42,
        t=1700000000.5,
        event={
            "kind": "notify",
            "seq": 42,
            "t": 1700000000.5,
            "data": {
                "id": "notif-123",
                "name": "TeleportLure",
                "from_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                "from_name": "Bob",
                "region": "Meadow",
                "replayed": True,
                "direction": "in",
            },
        },
    )
    item = slai_ext.serialize_wake(wake)
    assert item["text"] == "notify TeleportLure from Bob"
    assert item["seq"] == 42
    assert item["kind"] == "notify"
    assert item["subtype"] == "TeleportLure"
    assert item["notification_id"] == "notif-123"
    assert item["replay"] is True
    assert item["direction"] == "in"
    assert item["sender"]["from_id"] == "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    assert item["sender"]["region"] == "Meadow"
    assert item["data"]["name"] == "TeleportLure"


def test_watcher_wake_all_in_world_unconditional(world_connected):
    from ibasho.cli.common import Ctx
    from ibasho.cli.hear import Watcher

    w = world_connected
    ctx = Ctx(argparse.Namespace(config=str(w.cfg.path)))
    default_watcher = Watcher(ctx)
    unconditional_watcher = Watcher(ctx, wake_all_in_world=True)

    ev = {"seq": 999, "t": 1.0, "kind": "daemon", "data": {"msg": "in world"}}
    assert default_watcher.wake(ev) is None
    wake = unconditional_watcher.wake(ev)
    assert wake is not None
    assert "in world" in wake.line


def test_mcp_status_json_and_wait_events_structured(world_connected):
    w = world_connected
    from mcp import Client

    from ibasho import mcp_server

    async def exercise():
        server = mcp_server.build(config=str(w.cfg.path))
        async with Client(server) as client:
            st_res = await client.call_tool("status", {"json": True})
            st_text = "\n".join(b.text for b in st_res.content if getattr(b, "type", "") == "text")
            st_obj = json.loads(st_text)
            assert st_obj["logged_in"] is True
            assert st_obj["self"]["id"] == w.viewer.self_id
            assert isinstance(st_obj.get("seq"), int) and not isinstance(st_obj.get("seq"), bool)
            assert "L$" not in st_text
            before_seq = st_obj["seq"]

            w.call(w.daemon.events.append, "daemon", {"msg": "in world"})
            ev_res = await client.call_tool(
                "wait_events",
                {"timeout": 2, "structured": True, "since": before_seq},
            )
            ev_text = "\n".join(b.text for b in ev_res.content if getattr(b, "type", "") == "text")
            ev_obj = json.loads(ev_text)
            assert ev_obj["v"] == 1
            assert ev_obj["quiet"] is False
            assert any(
                e["kind"] == "daemon" and e["subtype"] == "in world" and e["seq"] > before_seq
                for e in ev_obj["events"]
            )

    asyncio.run(exercise())


def test_daemon_logout_and_relogin_after_logged_out_note():
    from ibasho.daemon import Daemon

    d = object.__new__(Daemon)
    d.login_state = "STATE_STARTED"
    d.login_failed = False
    d.logged_out = ""
    d.self_id = "11111111-1111-1111-1111-111111111111"
    d.self_names = {"display_name": "Comp"}
    d.vstate = types.SimpleNamespace(logged_in=True)
    appended = []
    d.events = types.SimpleNamespace(append=lambda kind, data: appended.append((kind, data)))
    relogins = []

    async def fake_on_logged_in():
        relogins.append(True)

    d.on_logged_in = fake_on_logged_in

    # Normal logout to login screen clears stale identity and emits daemon logged-out event.
    d.on_startup_state({"str": "STATE_LOGIN_WAIT"})
    assert d.vstate.logged_in is False
    assert d.self_id == "" and d.self_names == {}
    assert any(k == "daemon" and dta.get("msg") == "viewer logged out" for k, dta in appended)

    # Grid YouHaveBeenLoggedOut followed by fresh STATE_STARTED triggers on_logged_in().
    d.vstate.logged_in = True
    d.logged_out = "You have been logged out"

    async def run_relogin():
        d.on_startup_state({"str": "STATE_STARTED"})
        await asyncio.sleep(0)

    asyncio.run(run_relogin())
    assert d.logged_out == "" and relogins == [True]


def test_wait_structured_since_cursor_closes_status_gap_and_wakes_on_logout(tmp_path):
    from ibasho.cli.hear import Watcher, wake_worthy

    assert wake_worthy({"kind": "daemon", "data": {"msg": "viewer logged out"}}, me=None) is True

    # Simulate event seq=11 arriving between status(seq=10) and wait_events(since=10).
    all_events = [
        {"seq": 11, "t": 1.0, "kind": "daemon", "data": {"msg": "in world", "id": "11111111-1111-1111-1111-111111111111"}},
    ]

    class _FakeApi:
        ibasho = True

        def status(self, fresh=False):
            return {"seq": 11, "self": {"id": "11111111-1111-1111-1111-111111111111"}}

        def events(self, since, wait=0):
            return [e for e in all_events if e["seq"] > since]

        def op(self, *a, **kw):
            return {"people": [], "sessions": []}

    ctx = types.SimpleNamespace(
        api=_FakeApi(),
        cfg=types.SimpleNamespace(name="Comp", name_words=lambda: []),
        state_file=lambda name: tmp_path / name,
    )
    watcher = Watcher(ctx, wake_all_in_world=True, since=10)
    assert watcher.since == 10
    wakes = watcher.poll_wakes(wait=0.1)
    assert len(wakes) == 1 and wakes[0].seq == 11


def test_serialize_wake_native_dir_timestamp_and_digests():
    from ibasho.cli.hear import GroupDigest, ObjectDigest, Wake

    im_wake = Wake(
        line="im Bob: hello",
        seq=21,
        t=1700000000.5,
        event={
            "kind": "im",
            "seq": 21,
            "t": 1700000000.5,
            "data": {"dir": "in", "from": "Bob", "from_id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "message": "hello"},
        },
    )
    im_item = slai_ext.serialize_wake(im_wake)
    assert im_item["kind"] == "im"
    assert im_item["direction"] == "in"
    assert im_item["t"] == 1700000000.5
    assert im_item["digest"] is None
    assert im_item["who"] is None

    gd = GroupDigest(None)
    assert gd.take({
        "seq": 22,
        "t": 1700000010.25,
        "kind": "im",
        "data": {
            "session_type": "group",
            "session_id": "11111111-1111-1111-1111-111111111111",
            "session_name": "Builders",
            "dir": "in",
            "from": "Alice",
            "message": "check the bridge",
        },
    }) is False
    g_wakes = gd.flush(force=True)
    assert len(g_wakes) == 1
    g_item = slai_ext.serialize_wake(g_wakes[0])
    assert g_item["kind"] == "group_digest"
    assert g_item["digest"] == "group"
    assert g_item["who"] == {"id": "11111111-1111-1111-1111-111111111111", "name": "Builders"}
    assert g_item["seq"] == 22
    assert g_item["t"] == 1700000010.25

    from ibasho.cli.hear import OBJECT_REPEAT

    od = ObjectDigest(None)
    oid = "22222222-2222-2222-2222-222222222222"
    for i in range(OBJECT_REPEAT + 1):
        od.take({
            "seq": 30 + i,
            "t": 1700000020.0 + i,
            "kind": "chat",
            "data": {"source": 2, "from_id": oid, "from": "Tram", "message": f"Stop {i}"},
        })
    o_wakes = od.flush(force=True)
    assert len(o_wakes) == 1
    o_item = slai_ext.serialize_wake(o_wakes[0])
    assert o_item["kind"] == "object_digest"
    assert o_item["digest"] == "object"
    assert o_item["who"] == {"id": oid, "name": "Tram"}
    assert o_item["seq"] == 30 + OBJECT_REPEAT
    assert o_item["t"] == 1700000020.0 + OBJECT_REPEAT

    unread_item = slai_ext.serialize_wake(Wake("unread: 1 IM in 1 conversation ('Bob') (`ibasho ims`)"))
    assert unread_item["kind"] == "unread_summary"
    assert unread_item["seq"] is None
    assert unread_item["t"] is None
    assert unread_item["digest"] is None


def test_waiter_collect_unifies_plain_and_structured_paths(tmp_path):
    import pytest

    from ibasho.api import Down
    from ibasho.mcp_server import Failed, Waiter

    ev_log = [
        {
            "seq": 11,
            "t": 1700000001.0,
            "kind": "im",
            "data": {"session_type": "p2p", "dir": "in", "from": "Bob", "message": "hi"},
        },
        {"seq": 12, "t": 1700000002.0, "kind": "daemon", "data": {"msg": "in world", "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}},
    ]
    unread_sessions = [{"unread": 2, "type": "p2p", "name": "Bob"}]
    fail_down = False

    class _FakeApi:
        ibasho = True

        def status(self, fresh=False):
            return {"seq": 12, "self": {"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"}}

        def events(self, since, wait=0):
            if fail_down:
                raise Down("daemon down")
            return [e for e in ev_log if e["seq"] > since]

        def op(self, svc, op, *a, **kw):
            if svc == "IbashoIM" and op == "sessions":
                return {"sessions": list(unread_sessions)}
            return {"people": []}

    ctx = types.SimpleNamespace(
        api=_FakeApi(),
        cfg=types.SimpleNamespace(name="Comp", name_words=list),
        state_file=lambda name: tmp_path / name,
    )
    waiter = Waiter()

    # First call (structured with since=10) initializes Watcher and returns unread summary first.
    first_raw = slai_ext.wait_structured(waiter, ctx, 0.05, since=10)
    first = json.loads(first_raw)
    assert first["quiet"] is False
    assert first["events"][0]["kind"] == "unread_summary"
    shared_watcher = waiter.watcher
    assert shared_watcher is not None and shared_watcher.since == 10

    # Plain-text wait reuses the same Watcher instance and cursor.
    unread_sessions.clear()
    plain = waiter.wait(ctx, 0.05)
    assert waiter.watcher is shared_watcher
    assert "hi" in plain and "in world" in plain
    assert shared_watcher.since == 12

    # Quiet timeout formats consistently for both modes.
    assert waiter.wait(ctx, 0.0) == "(nothing in 0 s)"
    quiet_obj = json.loads(slai_ext.wait_structured(waiter, ctx, 0.0))
    assert quiet_obj == {"v": 1, "quiet": True, "text": "(nothing in 0 s)", "events": []}

    # Busy lock raises Failed for both plain and structured waits.
    assert waiter.busy.acquire(blocking=False)
    try:
        with pytest.raises(Failed, match="another wait_events is still running"):
            slai_ext.wait_structured(waiter, ctx, 0.05)
    finally:
        waiter.busy.release()

    # Down resets waiter.watcher so the next call re-initializes from cursor.
    fail_down = True
    with pytest.raises(Down):
        slai_ext.wait_structured(waiter, ctx, 0.05)
    assert waiter.watcher is None

    # MCPL push bridge short-circuits both plain and structured modes identically.
    bridge = types.SimpleNamespace(pushing=True, not_pushed=lambda: ["ibasho.chat"])
    push_waiter = Waiter(bridge=bridge)
    plain_push = push_waiter.wait(ctx, 1.0)
    struct_push = json.loads(slai_ext.wait_structured(push_waiter, ctx, 1.0))
    assert struct_push["quiet"] is True
    assert struct_push["events"] == []
    assert struct_push["text"] == plain_push


def test_v04a_objects_people_and_object_detail(monkeypatch):
    from ibasho.cli import see

    oid1 = "11111111-1111-1111-1111-111111111111"
    oid2 = "22222222-2222-2222-2222-222222222222"
    own1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    own2 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    raw_objs = [
        {"id": oid1, "name": "Lamp", "pos": [10.1234, 20.5678, 30.9], "owner_id": own1},
        {"id": oid2, "name": "Chair", "pos": [12.0, 22.0, 30.0], "owner_id": own2},
    ]
    raw_ppl = [
        {"id": own1, "display_name": "Alice", "username": "alice.resident", "pos": [1.23, 4.56, 20.0]},
    ]
    detail_obj = {
        "id": oid1,
        "name": "Lamp",
        "pos": [10.12345, 20.56789, 30.91234],
        "local_id": 42,
        "full": True,
        "children": [{"id": "33333333-3333-3333-3333-333333333333", "name": "Shade", "pos": [0, 0, 0.5], "scale": [1, 1, 1]}],
    }

    def fake_op(ns, op, args=None, timeout=15):
        if (ns, op) == ("IbashoObjects", "nearby"):
            return {"objects": [dict(o) for o in raw_objs], "timed_out": True}
        if (ns, op) == ("IbashoObjects", "get"):
            return {"objects": [dict(detail_obj)], "missing": ["99999999-9999-9999-9999-999999999999"]}
        if (ns, op) == ("IbashoAgent", "people"):
            return {"people": [dict(p) for p in raw_ppl]}
        raise AssertionError((ns, op))

    monkeypatch.setattr(
        see,
        "names",
        lambda ctx, ids: {
            own1: {"display_name": "Alice", "username": "alice.resident"},
            own2: {"display_name": "Bob", "username": "bob.resident"},
        },
    )
    ctx = types.SimpleNamespace(api=types.SimpleNamespace(ibasho=True, op=fake_op))

    objs_res = see.objects(ctx, argparse.Namespace(dist=20, limit=30, words=None, query=None, perms=False, att=False, timeout=4))
    assert objs_res["position_frame"] == "object_region"
    assert objs_res["region"] is None
    assert objs_res["timed_out"] is True
    assert [o["id"] for o in objs_res["objects"]] == [oid1, oid2]
    assert set(objs_res["owners"].keys()) == {own1, own2}

    ppl_res = see.people(ctx, argparse.Namespace(dist=96))
    assert ppl_res["position_frame"] == "agent"
    assert ppl_res["people"][0]["id"] == own1
    assert ppl_res["people"][0]["display_name"] == "Alice"
    assert ppl_res["people"][0]["username"] == "alice.resident"

    monkeypatch.setattr(see, "rid", lambda ctx, i: i)
    det_res = see.object_(ctx, argparse.Namespace(ids=[oid1], children=True, full=True))
    assert det_res["position_frame"] == "object_region"
    assert det_res["region"] is None
    assert det_res["missing"] == ["99999999-9999-9999-9999-999999999999"]
    assert det_res["objects"][0]["pos"] == [10.12345, 20.56789, 30.91234]
    assert det_res["objects"][0]["local_id"] == 42
    assert det_res["objects"][0]["full"] is True
    assert len(det_res["objects"][0]["children"]) == 1


def test_v04a_physical_actions_and_refusal(monkeypatch):
    import pytest
    from ibasho.cli import act
    from ibasho.cli.common import Fail

    oid = "11111111-1111-1111-1111-111111111111"
    nid = "44444444-4444-4444-4444-444444444444"
    monkeypatch.setattr(act, "rid", lambda ctx, i: oid)
    posted = []
    events_seq = [
        [],
        [{"seq": 2, "kind": "notify", "data": {"name": "CantSitTooFar", "message": "Too far"}}],
    ]
    api = types.SimpleNamespace(
        seq=lambda: 1,
        post=lambda mod, op, args=None: posted.append((mod, op, args)),
        cmd=lambda mod, op, args=None, timeout=15: {"ok": True},
        events=lambda since, wait=1, kinds=None: events_seq.pop(0) if events_seq else [],
        recent=lambda kinds=None: [{"seq": 1, "kind": "notify", "data": {"id": nid, "name": "ScriptDialog", "form": [{"type": "button", "name": "Yes", "text": "Yes"}]}}],
    )
    ctx = types.SimpleNamespace(api=api)

    t_res = act.touch(ctx, argparse.Namespace(id=oid, face=2))
    assert t_res == {"submitted": True, "object_id": oid, "face": 2, "effect": "unknown"}

    monkeypatch.setattr(act.time, "time", iter([0.0, 0.5, 5.0, 10.0, 10.5]).__next__)
    s_res = act.sit(ctx, argparse.Namespace(id=oid))
    assert s_res == {"submitted": True, "object_id": oid, "ground": False, "result": {"ok": True}, "effect": "unknown"}

    with pytest.raises(Fail, match="CantSitTooFar"):
        act.sit(ctx, argparse.Namespace(id=oid))

    st_res = act.stand(ctx, argparse.Namespace())
    assert st_res == {"submitted": True, "effect": "unknown"}

    r_res = act.respond(ctx, argparse.Namespace(id=nid, answer="Yes", cancel=False))
    assert r_res["submitted"] is True
    assert r_res["effect"] == "unknown"
    assert r_res["pressed"] == ["Yes"]


def test_v04a_probe_feet_source_and_move_walk_tp(monkeypatch):
    from ibasho import probe
    from ibasho.cli import act

    assert not hasattr(act, "_probe_detail")

    api_viewer_feet = types.SimpleNamespace(
        has_op=lambda ns, op: op == "probeGround",
        op=lambda ns, op, args=None, timeout=10: {"feet": 21.0, "points": [{"terrain": 21.0, "hit": None, "water": None}]},
    )
    p1 = probe.ground_profile(api_viewer_feet, [10.0, 10.0, 22.0], 0.0, 1.0, 1.0)
    assert p1 is not None and p1.feet_source == "viewer"
    assert not hasattr(p1, "raw_response")
    assert p1.sample_points == [[10.0, 11.0]]

    api_fallback = types.SimpleNamespace(
        has_op=lambda ns, op: op == "probeGround",
        op=lambda ns, op, args=None, timeout=10: {"points": [{"terrain": 21.0, "hit": None, "water": None}]},
    )
    p2 = probe.ground_profile(api_fallback, [10.0, 10.0, 22.0], 0.0, 1.0, 1.0)
    assert p2 is not None and p2.feet_source == "python_fallback"

    p3 = probe.parse_attachment("IBASHO|probe|20.5|1.0:0.0,2.0:X")
    assert p3.feet_source == "attachment"
    assert p3.sample_points is None

    # Real probe_line() calls probe.available() once and separates sample_points, raw_points, relative_points
    avail_calls = 0

    def fake_avail(api):
        nonlocal avail_calls
        avail_calls += 1
        return "viewer"

    monkeypatch.setattr(probe, "available", fake_avail)
    monkeypatch.setattr(probe, "ground_profile", lambda api, here, b, d, step: p1)
    keep, note, ev = act.probe_line(types.SimpleNamespace(api=api_viewer_feet), [10.0, 10.0, 22.0], 0.0, 1.0)
    assert avail_calls == 1
    assert keep is None and note == ""
    assert ev["sample_points"] == [[10.0, 11.0]]
    assert ev["raw_points"] == [{"terrain": 21.0, "hit": None, "water": None}]
    assert ev["relative_points"] == [[1.0, 0.0]]

    monkeypatch.setattr(act, "need_ibasho", lambda ctx, name: None)
    monkeypatch.setattr(act, "probe_line", lambda ctx, here, b, dist: (1.0, "drop 2.5 m ahead", {"first_drop": 2.5}))
    move_api = types.SimpleNamespace(
        op=lambda ns, op, args=None, timeout=15: (
            {"pos": [10.0, 10.0, 21.0], "heading": 0.0, "sitting": False}
            if args.get("secs") == 0.05
            else {"reason": "done", "secs": args["secs"], "moved": 1.0, "pos": [10.0, 11.0, 21.0], "heading": 0.0}
        )
    )
    m_res = act.move(
        types.SimpleNamespace(api=move_api),
        argparse.Namespace(forward=1.0, strafe=None, turn=None, up=None, face=None, run=False, fly=None, secs=2.0, nowait=False, force=False),
    )
    assert m_res["requested_secs"] == 2.0
    assert m_res["requested_controls"] == {"forward": 1.0, "strafe": None, "turn": None, "up": None,
                                             "face": None, "run": False, "fly": None}
    assert m_res["secs"] < 2.0
    assert m_res["probe"]["first_drop"] == 2.5

    controls = dict(forward=1.0, strafe=0.25, turn=10, up=-0.5, face=270, run=True, fly=False)
    monkeypatch.setattr(act, "probe_line", lambda *args: (0.0, "drop", {"first_drop": 0.5}))
    stopped = act.move(types.SimpleNamespace(api=move_api),
                       argparse.Namespace(**controls, secs=3, nowait=False, force=False))
    assert stopped["submitted"] is False and stopped["requested_controls"] == controls
    assert stopped["requested_secs"] == 3 and stopped["secs"] == 0

    # walk requested vs adjusted target and 120s timeout while still moving
    monkeypatch.setattr(act.time, "sleep", lambda s: None)
    step_i = 0

    def moving_pos(ctx):
        nonlocal step_i
        step_i += 1
        offset = 0.0 if step_i == 1 else (step_i % 2) * 0.5
        return {"region": [10.0 + offset, 10.0, 20.0], "global": [256010.0 + offset, 256010.0, 20.0]}

    monkeypatch.setattr(act, "position", moving_pos)
    monkeypatch.setattr(act, "probe_line", lambda ctx, here, b, dist: (5.0, "drop 6.5 m ahead", {"first_drop": 6.5}))
    w_res = act.walk(
        types.SimpleNamespace(api=types.SimpleNamespace(ibasho=False, post=lambda *a, **kw: None)),
        argparse.Namespace(x=30.0, y=10.0, z=None, region=None, wait=True, stop=1.0, fly=False, force=False, through=True),
    )
    assert w_res["requested_target"] == [30.0, 10.0, None]
    assert w_res["adjusted_target"][0] == 15.0
    assert w_res["submitted_global"][0] == 256015.0
    assert w_res["stop_distance"] == 1.0
    assert w_res["timed_out"] is True
    assert w_res["stop_reason"] == "timeout"

    # tp negative teleport event followed by timeout
    neg_tp = {"seq": 2, "kind": "teleport", "data": {"success": False, "reason": "agent busy"}}
    tp_events = [[neg_tp]]
    tp_api = types.SimpleNamespace(
        has_op=lambda ns, op: False,
        seq=lambda: 1,
        post=lambda mod, op, args=None: None,
        events=lambda since, wait=2, kinds=None: tp_events.pop(0) if tp_events else [],
    )
    monkeypatch.setattr(act.time, "time", iter([0.0, 1.0, 50.0]).__next__)
    tp_res = act.tp(types.SimpleNamespace(api=tp_api), argparse.Namespace(region="Meadow", x=10.0, y=20.0, z=30.0))
    assert tp_res["status"] == "timeout"
    assert tp_res["timed_out"] is True
    assert tp_res["effect"] == "unknown"
    assert tp_res["events"] == [neg_tp]
    assert tp_res["destination_pos"] == [10, 20, 30] and "pos" not in tp_res
    for status, kind, data in [("arrived", "teleport", {"success": True}),
                               ("refused", "notify", {"name": "TeleportFailed", "id": "n"})]:
        tp_events.append([{"seq": 3, "kind": kind, "data": data}])
        monkeypatch.setattr(act.time, "time", iter([0.0, 1.0]).__next__)
        receipt = act.tp(types.SimpleNamespace(api=tp_api), argparse.Namespace(region="Meadow", x=10, y=20, z=30))
        assert receipt["status"] == status and "pos" not in receipt
        assert receipt["destination_pos"] == [10, 20, 30]


def test_v04a_probe_collection_availability():
    from ibasho.cli import act

    sample = {"terrain": 21, "water": 20, "hit": None}
    for reply in ({}, {"points": None}, {"points": []}, {"points": [sample]}, {"points": [sample, sample]}):
        api = types.SimpleNamespace(has_op=lambda *args: True, op=Mock(return_value={"feet": 21, **reply}))
        keep, _, evidence = act.probe_line(types.SimpleNamespace(api=api), [10, 10, 22], 0, 1)
        api.op.assert_called_once()
        assert keep is None and evidence["sample_distances"] == [0.5, 1.0]
        assert ("raw_points" in evidence) == ("points" in reply)
        assert evidence.get("raw_points") == reply.get("points")
        assert evidence["answered"] == (reply.get("points") is not None)
        assert len(evidence["relative_points"]) == len(reply.get("points") or [])


def test_v04a_structured_vs_unstructured_error_and_compatibility(monkeypatch):
    import pytest
    from ibasho import mcp_server
    from ibasho.cli import see

    oid = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(see, "position", lambda ctx: {"region": [10.0, 10.0, 20.0]})
    monkeypatch.setattr(see, "rid", lambda ctx, s: oid)
    monkeypatch.setattr(see, "object_pos", lambda ctx, o, s: (15.0, 10.0, 20.0))
    monkeypatch.setattr(see, "_orbit_shot", lambda *a, **kw: (_ for _ in ()).throw(see.Fail("camera failed")))

    with pytest.raises(mcp_server.Failed) as exc_unstruct:
        mcp_server.run(None, mcp_server.argv("view", oid), structured=False)
    assert "looking at 11111111" in str(exc_unstruct.value)

    with pytest.raises(mcp_server.Failed) as exc_struct:
        mcp_server.run(None, mcp_server.argv("view", oid), structured=True)
    assert "looking at 11111111" not in str(exc_struct.value)
    error = json.loads(str(exc_struct.value))
    assert "camera failed" in error["error"]
    assert error["object_id"] == oid and error["target_pos"] == [15, 10, 20]

    # _posed_shot returning None does not crash view()
    monkeypatch.setattr(see, "_orbit_shot", lambda *a, **kw: None)
    v_res = see.view(types.SimpleNamespace(api=types.SimpleNamespace(ibasho=True)), argparse.Namespace(dir=oid, pitch=-5.0, labels=0.0))
    assert v_res == {"mode": "object", "target": oid, "object_id": oid,
                     "pre_capture_pos": [10, 10, 20], "target_pos": [15, 10, 20]}


def test_v04a_places_profile_look_take_shot_and_exact_respond(tmp_path, capsys, monkeypatch):
    from ibasho import places
    from ibasho.cli import act, find, see

    # places.from_viewer: native "global", malformed pos keeps region=="", for_sale, area, web pos_is_default
    r = places.from_viewer(
        {
            "places": [
                {
                    "id": "p1",
                    "name": "Cafe",
                    "region": "Meadow",
                    "pos": [10.4, 20.6, 30.25],
                    "global": [256010.4, 256020.6, 30.25],
                    "for_sale": True,
                    "area": 1024,
                    "rating": "General",
                },
                {"id": "p2", "name": "Odd", "region": "Meadow", "pos": [1, "bad", 3]},
            ],
            "maturity": "moderate",
        },
        1,
        "moderate",
    )
    p_ok, p_odd = r.places
    assert p_ok.pos == (10.0, 21.0, 30.0)
    assert p_ok.raw_pos == (10.4, 20.6, 30.25)
    assert p_ok.global_pos == (256010.4, 256020.6, 30.25)
    assert p_ok.for_sale is True and p_ok.area == 1024.0
    assert p_odd.region == "" and p_odd.pos_is_default is True

    web_no_coords = places.parse_place(
        '<div data-result-type="Parcel"><h2 class="text-accent">Plaza</h2>'
        '<a href="https://maps.secondlife.com/secondlife/Ahern/">Map</a></div>'
    )
    assert web_no_coords is not None and web_no_coords.pos_is_default is True
    web_with_coords = places.parse_place(
        '<div data-result-type="Parcel"><h2 class="text-accent">Shop</h2>'
        '<a href="https://maps.secondlife.com/secondlife/Ahern/10/20/30">Map</a></div>'
    )
    assert web_with_coords is not None and web_with_coords.pos_is_default is False

    # find.places exposes sort, raw_pos, for_sale, area
    monkeypatch.setattr(find, "in_world", lambda ctx, q, a: (r, ""))
    f_res = find.places(
        types.SimpleNamespace(cfg=types.SimpleNamespace(linden_grid=True, caps=types.SimpleNamespace(maturity="moderate"))),
        argparse.Namespace(query=["cafe"], category=None, sort="traffic", guide=False, page=1),
    )
    assert f_res["sort"] == "traffic"
    assert f_res["places"][0]["raw_pos"] == [10.4, 20.6, 30.25]
    assert f_res["places"][0]["global_pos"] == [256010.4, 256020.6, 30.25]
    assert f_res["places"][0]["for_sale"] is True
    assert f_res["places"][0]["area"] == 1024.0

    # profile unsupported vs supported JSON
    uid = "11111111-1111-1111-1111-111111111111"
    monkeypatch.setattr(see, "need_ibasho", lambda ctx, name: None)
    monkeypatch.setattr(see, "names", lambda ctx, ids: {uid: {"display_name": "Alice", "username": "alice.resident"}})
    prof_unsup_ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(linden_grid=True),
        api=types.SimpleNamespace(
            ibasho=True,
            status=lambda: {"self": {"id": uid}},
            has_op=lambda ns, op: False,
            op=lambda ns, op, args=None, timeout=15: {"friends": []},
        ),
    )
    u_res = see.profile(prof_unsup_ctx, argparse.Namespace(who="me"))
    assert u_res == {"id": uid, "names": {"display_name": "Alice", "username": "alice.resident"}, "friend": None, "supported": False, "profile": None}

    prof_sup_ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(linden_grid=True),
        api=types.SimpleNamespace(
            ibasho=True,
            status=lambda: {"self": {"id": uid}},
            has_op=lambda ns, op: op == "profile",
            op=lambda ns, op, args=None, timeout=15: {"friends": []} if op == "friends" else {"about": "hi"},
        ),
    )
    s_res = see.profile(prof_sup_ctx, argparse.Namespace(who="me"))
    assert s_res["supported"] is True and s_res["profile"] == {"about": "hi"}

    # look CLI stdout omits replayed+shown_before notify, while structured return keeps it
    capsys.readouterr()
    replayed_note = {
        "seq": 5,
        "t": 100.0,
        "kind": "notify",
        "data": {"id": "n-rep", "name": "ScriptDialog", "message": "Repeat", "replayed": True, "shown_before": True},
    }
    look_ctx = types.SimpleNamespace(
        state_file=lambda name: tmp_path / name,
        picture=lambda p, tag="": None,
        api=types.SimpleNamespace(
            ibasho=True,
            status=lambda: {"seq": 5, "self": {"id": uid}},
            seq=lambda: 5,
            events=lambda since: [replayed_note],
            op=lambda ns, op, args=None, timeout=15: (
                {"region": {"name": "Meadow"}, "parcel": {}}
                if op == "parcel"
                else {"people": []}
                if op == "people"
                else {"objects": [], "timed_out": True, "missing": ["m1"]}
                if op == "nearby"
                else {"sessions": []}
            ),
        ),
    )
    monkeypatch.setattr(see, "position", lambda ctx: {"region": [10.0, 20.0, 30.0]})
    monkeypatch.setattr(see, "unread_line", lambda ctx: None)
    l_res = see.look(look_ctx, argparse.Namespace(all=True, noshot=True, labels=0.0, ui=False))
    assert "Repeat" not in capsys.readouterr().out
    assert l_res["events"] == [replayed_note]
    assert l_res["objects_timed_out"] is True
    assert l_res["objects_missing"] == ["m1"]
    assert l_res["people_frame"] == "agent"
    assert l_res["objects_frame"] == "object_region"

    # take_shot records requested_at and completed_at without PIL dependency if Image mocked
    import PIL.Image as pil_img

    class _FakeImg:
        width = 800
        size = (800, 600)

        def convert(self, mode):
            return self

        def save(self, path):
            path.write_bytes(b"png")

    monkeypatch.setattr(pil_img, "open", lambda path: _FakeImg())
    shot_ctx = types.SimpleNamespace(
        cfg=types.SimpleNamespace(shots_dir=tmp_path / "shots"),
        state_file=lambda name: tmp_path / name,
        api=types.SimpleNamespace(cmd=lambda ns, op, args=None, timeout=90: {"ok": True}),
    )
    monkeypatch.setattr(see.time, "time", iter([1000.0, 1001.5]).__next__)
    see.take_shot(shot_ctx)
    assert shot_ctx.last_shot["requested_at"] == 1000.0
    assert shot_ctx.last_shot["completed_at"] == 1001.5
    assert shot_ctx.last_shot["win"] == [800, 600]

    # Two-dialog exact-UUID respond targets older dialog and leaves newer dialog untouched
    older_id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    newer_id = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    posts = []
    dlg_api = types.SimpleNamespace(
        recent=lambda kinds=None: [
            {"seq": 1, "kind": "notify", "data": {"id": older_id, "name": "ScriptDialog", "form": [{"type": "button", "name": "Keep", "text": "Keep"}]}},
            {"seq": 2, "kind": "notify", "data": {"id": newer_id, "name": "ScriptDialog", "form": [{"type": "button", "name": "Keep", "text": "Keep"}]}},
        ],
        post=lambda mod, op, args=None: posts.append((mod, op, args)),
    )
    resp_res = act.respond(types.SimpleNamespace(api=dlg_api), argparse.Namespace(id=older_id, answer="Keep", cancel=False))
    assert resp_res["notification_id"] == older_id
    assert posts == [("LLNotifications", "respond", {"uuid": older_id, "response": {"Keep": True}})]


def test_v04a_dialog_notifications_and_oversized_bounds():
    from ibasho.cli.hear import Wake, Watcher

    w1 = Wake(
        "notify ScriptDialog",
        seq=10,
        t=1.0,
        event={
            "kind": "notify",
            "seq": 10,
            "t": 1.0,
            "data": {
                "id": "notif-1",
                "name": "ScriptDialog",
                "message": "Pick one",
                "shown_before": True,
                "replayed": True,
                "form": [{"type": "button", "name": "A", "enabled": True}],
            },
        },
    )
    w2 = Wake(
        "notify ScriptDialog",
        seq=11,
        t=2.0,
        event={
            "kind": "notify",
            "seq": 11,
            "t": 2.0,
            "data": {
                "id": "notif-2",
                "name": "ScriptDialog",
                "message": "Pick one",
                "form": [{"type": "button", "name": "A", "enabled": False}],
            },
        },
    )
    s1 = slai_ext.serialize_wake(w1)
    s2 = slai_ext.serialize_wake(w2)
    assert s1["notification_id"] == "notif-1"
    assert s2["notification_id"] == "notif-2"
    assert s1["shown_before"] is True
    assert s1["data"]["form"][0]["enabled"] is True
    assert s2["data"]["form"][0]["enabled"] is False

    # Oversized notify fits under _MAX_DATA_BYTES while preserving identity, form, and omission markers
    big_notify = {
        "id": "notif-big",
        "name": "ScriptDialog",
        "type": "notify",
        "replayed": False,
        "shown_before": False,
        "message": "M" * 3000,
        "form": [{"type": "button", "name": f"Btn{i}", "text": f"Button {i}", "enabled": True} for i in range(60)],
        "extra_blob": "Z" * 3000,
    }
    s_big_notify = slai_ext.serialize_wake(
        Wake("notify", seq=12, t=3.0, event={"kind": "notify", "seq": 12, "t": 3.0, "data": big_notify})
    )
    encoded_notify = json.dumps(s_big_notify["data"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded_notify) <= slai_ext._MAX_DATA_BYTES
    assert s_big_notify["data"]["id"] == "notif-big"
    assert s_big_notify["data"]["_truncated"] is True
    assert s_big_notify["data"].get("omitted_form_items", 0) > 0 or s_big_notify["data"].get("omitted_keys", 0) > 0

    oversized = {f"k{i}": "x" * 200 for i in range(50)}
    s_big = slai_ext.serialize_wake(
        Wake("chat", seq=13, t=4.0, event={"kind": "chat", "seq": 13, "t": 4.0, "data": oversized})
    )
    assert s_big["data"]["_truncated"] is True
    assert s_big["data"]["values_omitted"] is True
    assert s_big["data"]["omitted_keys"] == 10

    watcher = object.__new__(Watcher)
    watcher.me = "me"
    watcher.me_re = None
    watcher.last_said = 0.0
    watcher.crowd = False
    watcher.lost = False
    watcher.wake_all_in_world = False
    watcher.shown = {}
    watcher.ctx = types.SimpleNamespace(api=types.SimpleNamespace(ibasho=True))
    watcher.quiet = types.SimpleNamespace(match=lambda e: None)
    watcher.groups = types.SimpleNamespace(is_group=lambda e: False)
    watcher.objects = types.SimpleNamespace(is_object_chat=lambda e: False)
    # In structured=True, both replayed+shown_before and duplicate ScriptDialog text survive
    assert watcher.wake(w1.event, structured=True) is not None
    assert watcher.wake(w2.event, structured=True) is not None
