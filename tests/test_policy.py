from pathlib import Path

import pytest
import yaml

from nano_onto import ActionError, Actor, Engine, Ontology, SchemaError

SPEC = Path(__file__).parents[1] / "examples/policies/ontology.yaml"
USER = Actor("u", "operator")
BOSS = Actor("s", "supervisor")
ARGS = ("inspection_result", "Package", "1")
PARAMS = {"package": "1"}


def engine(state):
    e = Engine(Ontology.load(SPEC))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": state}]}})
    return e


def test_priority_visibility_and_no_writes():
    e = engine("failed")
    before = e.store.audit_rows()
    d = e.decide(*ARGS, USER)
    assert d.matched == "hold" and d.mandatory_actions == ["quarantine"]
    assert d.prohibited_actions == ["release"]
    assert e.available_actions(*ARGS, USER) == ["quarantine"]
    assert e.available_actions(*ARGS, BOSS) == []
    assert e.store.audit_rows() == before
    assert e.store.get("Package", "1")["status"] == "new"
    assert e.execute("release", PARAMS, USER).status == "denied"
    assert e.execute("quarantine", PARAMS, USER).ok
    assert e.decide(*ARGS, USER).matched is None
    assert e.execute("quarantine", PARAMS, USER).status == "denied"


def test_notification_and_direct_calls():
    e = engine("pending")
    assert e.decide(*ARGS, USER).notification == "await_inspection"
    assert e.available_actions(*ARGS, USER) == []
    for code in ("release", "quarantine"):
        assert e.explain(code, PARAMS, USER).status == "denied"
        assert e.execute(code, PARAMS, USER).status == "denied"
    with pytest.raises(ActionError):
        e.decide(*ARGS, Actor("x", "missing"))
    with pytest.raises(ActionError):
        e.decide("unknown", *ARGS[1:], USER)


@pytest.mark.parametrize("changed", [True, False])
def test_approval_revalidates_policy(changed):
    e = engine("passed")
    assert e.decide(*ARGS, USER).availability == {"release": "pending_approval"}
    assert e.available_actions(*ARGS, USER) == []
    req = e.execute("release", PARAMS, USER)
    assert req.status == "pending_approval"
    if changed:
        with e.store.transaction():
            e.store.update("Package", "1", {"inspection": "failed"})
    result = e.approve(req.request_id, BOSS)
    assert result.status == ("denied" if changed else "executed")
    assert e.store.get("Package", "1")["status"] == ("new" if changed else "released")


@pytest.mark.parametrize("patch", [
    {"priority": 20}, {"when": "obj.unknown"}, {"require": ["unknown"]},
    {"allow": ["quarantine"]}, {"alow": []}, {"when": "bad ("},
])
def test_invalid_branch(patch):
    data = yaml.safe_load(SPEC.read_text())
    data["policy_types"]["inspection_result"]["branches"]["hold"].update(patch)
    with pytest.raises(SchemaError):
        Ontology.from_dict(data)


def test_hidden_object_and_unknown_event():
    data = yaml.safe_load(SPEC.read_text())
    data["object_types"]["Package"]["visible_when"] = "actor.role == 'supervisor'"
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "passed"}]}})
    with pytest.raises(ActionError, match="not found"):
        e.decide(*ARGS, USER)
    with pytest.raises(ActionError, match="requires an actor"):
        e.decide(*ARGS, None)


def test_policy_does_not_override_action_guards():
    data = yaml.safe_load(SPEC.read_text())
    data["action_types"]["quarantine"]["rules"] = [{"id": "pause", "when": "True", "then": "deny"}]
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "failed"}]}})
    assert e.decide(*ARGS, USER).availability == {"quarantine": "denied"}
    assert e.available_actions(*ARGS, USER) == []


def dispatch(e, actor=USER, key="evt"):
    return e.dispatch(*ARGS, actor, event_id=key)


def test_dispatch_replay_and_identity():
    e = engine("failed")
    result = dispatch(e)
    assert result["status"] == "executed"
    assert e.store.get("Package", "1")["status"] == "held"
    before = e.store.audit_rows()
    assert dispatch(e) == result
    assert e.store.audit_rows() == before
    assert dispatch(e, key="next")["status"] == "unmatched"
    with pytest.raises(ActionError):
        dispatch(e, BOSS)
    with pytest.raises(ActionError):
        dispatch(e, key="")
    with e.store.transaction(), pytest.raises(ActionError):
        dispatch(e)


def test_notify_optional_and_role_denied():
    assert dispatch(engine("pending"))["decision"]["notification"] == "await_inspection"
    e = engine("passed")
    assert dispatch(e)["results"] == []
    assert not e.pending()
    assert dispatch(engine("failed"), BOSS)["status"] == "denied"


def custom_engine(rules):
    data = yaml.safe_load(SPEC.read_text())
    data["action_types"]["quarantine"]["rules"] = rules
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "failed"}]}})
    return e


@pytest.mark.parametrize("outcome", ["executed", "denied", "rejected"])
def test_dispatch_resume(outcome):
    e = custom_engine([{"id": "gate", "when": "True", "then": {"require_approval": "supervisor"}}])
    receipt = dispatch(e)
    assert receipt["status"] == "pending_approval"
    assert dispatch(e) == receipt and len(e.pending()) == 1
    rid = receipt["results"][0]["request_id"]
    if outcome == "denied":
        with e.store.transaction():
            e.store.update("Package", "1", {"inspection": "passed"})
    (e.reject if outcome == "rejected" else e.approve)(rid, BOSS)
    assert dispatch(e)["status"] == outcome
    assert dispatch(e)["status"] == outcome
    assert e.store.get("Package", "1")["status"] == ("held" if outcome == "executed" else "new")


def test_dispatch_consequence():
    e = custom_engine([{"id": "stop", "when": "after.params.package.status == 'held'", "then": "deny"}])
    assert dispatch(e)["status"] == "denied"
    assert e.store.get("Package", "1")["status"] == "new"


def test_dispatch_rollback(monkeypatch):
    e = engine("failed")
    before = e.store.audit_rows()
    original = e.store.set_meta

    def fail(key, value):
        original(key, value)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as m:
        m.setattr(e.store, "set_meta", fail)
        with pytest.raises(RuntimeError):
            dispatch(e)
    assert e.store.audit_rows() == before
    assert e.store.get("Package", "1")["status"] == "new"
    assert dispatch(e)["status"] == "executed"


def test_order_and_revalidation():
    data = yaml.safe_load(SPEC.read_text())
    policy = data["policy_types"]["inspection_result"]
    policy["branches"]["hold"]["require"] = ["quarantine", "release"]
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "failed"}]}})
    result = dispatch(e)
    assert [r["status"] for r in result["results"]] == ["executed", "denied"]
    assert not e.pending()
    assert dispatch(e) == result


def test_continue_after_restart(tmp_path):
    from nano_onto.store import Store

    data = yaml.safe_load(SPEC.read_text())
    policy = data["policy_types"]["inspection_result"]
    policy["branches"]["ready"] = {"priority": 20, "when": "obj.inspection == 'passed'",
                                   "require": ["release", "archive"]}
    policy["actions"].append("archive")
    data["action_types"]["archive"] = {
        "parameters": data["action_types"]["release"]["parameters"],
        "effects": [{"update": "params.package", "set": {"status": "'archived'"}}],
    }
    path = str(tmp_path / "events.db")
    e = Engine(Ontology.from_dict(data), Store(path))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "passed"}]}})
    receipt = dispatch(e)
    e.store.close()
    e = Engine(Ontology.from_dict(data), Store(path))
    assert dispatch(e) == receipt
    assert e.approve(receipt["results"][0]["request_id"], BOSS).ok
    done = dispatch(e)
    assert done["status"] == "executed"
    assert [r["action"] for r in done["results"]] == ["release", "archive"]
    assert e.store.get("Package", "1")["status"] == "archived"
    assert dispatch(e) == done
    e.store.close()


def subscribed(source="inspect"):
    data = yaml.safe_load(SPEC.read_text())
    data["policy_types"]["inspection_result"]["on_actions"] = [source]
    data["action_types"]["inspect"] = {
        "parameters": data["action_types"]["release"]["parameters"],
        "effects": [{"update": "params.package", "set": {"inspection": "'failed'"}}] * 2,
    }
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "pending"}]}})
    return e


def test_subscription():
    e = subscribed()
    assert e.explain("inspect", PARAMS, USER).ok
    assert e.store.get("Package", "1")["status"] == "new"
    receipt, = e.execute("inspect", PARAMS, USER).to_dict()["dispatches"]
    assert receipt["status"] == "executed"
    assert e.store.get("Package", "1")["status"] == "held"
    assert dispatch(e, key=receipt["event_id"]) == receipt
    assert "dispatches" not in e.execute("inspect", PARAMS, USER).to_dict()
    for source in ("release", "missing"):
        with pytest.raises(SchemaError):
            subscribed(source)


def test_subscription_rollback(monkeypatch):
    e = subscribed()
    def interrupt(*args):
        raise ActionError("interrupted")
    monkeypatch.setattr(e.store, "set_meta", interrupt)
    assert e.execute("inspect", PARAMS, USER).status == "invalid"
    assert e.store.get("Package", "1")["inspection"] == "pending"
    assert e.store.get("Package", "1")["status"] == "new"


def test_policy_mcp():
    from nano_onto.mcp_server import MCPServer

    server = MCPServer(engine("failed"), USER)
    target = dict(zip(("event", "object_type", "object_id"), ARGS))
    tools = {t["name"] for t in server.list_tools()}
    assert {"onto_decide", "onto_dispatch", "onto_available_actions"} <= tools
    assert server.call_tool("onto_decide", target)[0]["matched"] == "hold"
    assert server.call_tool("onto_available_actions", target) == ({"actions": ["quarantine"]}, False)
    assert server.call_tool("onto_dispatch", target)[1]
    args = dict(target, event_id="id")
    assert server.call_tool("onto_dispatch", dict(args, actor="other"))[1]
    receipt, error = server.call_tool("onto_dispatch", args)
    assert not error and receipt["status"] == "executed"
    assert server.call_tool("onto_dispatch", args) == (receipt, False)


def test_subscribed_approval():
    data = yaml.safe_load(SPEC.read_text())
    data["policy_types"]["inspection_result"]["on_actions"] = ["inspect"]
    data["action_types"]["inspect"] = {
        "parameters": data["action_types"]["release"]["parameters"],
        "effects": [{"update": "params.package", "set": {"inspection": "'failed'"}}],
    }
    data["action_types"]["quarantine"]["rules"] = data["action_types"]["release"]["rules"]
    e = Engine(Ontology.from_dict(data))
    e.load_seed({"objects": {"Package": [{"code": "1", "inspection": "pending"}]}})
    receipt, = e.execute("inspect", PARAMS, USER).to_dict()["dispatches"]
    assert receipt["status"] == "pending_approval"
    assert e.approve(receipt["results"][0]["request_id"], BOSS).ok
    assert dispatch(e, key=receipt["event_id"])["status"] == "executed"
