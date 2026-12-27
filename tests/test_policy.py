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
