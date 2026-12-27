"""First-match policies over a single stored object. Includes optional source action subscriptions."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from . import expr


@dataclass(frozen=True)
class Branch:
    name: str
    priority: int
    when: str
    require: tuple[str, ...]
    allow: tuple[str, ...]
    notify: str | None


@dataclass
class Decision:
    event: str
    object_type: str
    object_id: str
    matched: str | None = None
    mandatory_actions: list[str] = field(default_factory=list)
    permitted_actions: list[str] = field(default_factory=list)
    prohibited_actions: list[str] = field(default_factory=list)
    notification: str | None = None
    trace: list[dict[str, Any]] = field(default_factory=list)
    # Includes approval-gated actions, which can be requested but cannot yet commit.
    availability: dict[str, str] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class Policy:
    event: str
    object_type: str
    actions: tuple[str, ...]
    branches: tuple[Branch, ...]

    on_actions: tuple[str, ...] = ()

    def evaluate(self, obj, actor) -> Decision:
        decision = Decision(self.event, self.object_type, obj.pk)
        for branch in self.branches:
            hit = expr.truthy(branch.when, {"obj": obj, "actor": actor.as_env()})
            decision.trace.append({"policy": self.event, "branch": branch.name, "matched": hit})
            if hit:
                decision.matched = branch.name
                decision.mandatory_actions.extend(branch.require)
                decision.permitted_actions.extend(branch.allow)
                decision.notification = branch.notify
                break
        selected = decision.mandatory_actions + decision.permitted_actions
        decision.prohibited_actions = [name for name in self.actions if name not in selected]
        return decision


def parse_policies(raw, onto, errors):
    from .schema import _mapping

    def names(value, path):
        if (not isinstance(value, list) or not all(isinstance(x, str) and x for x in value)
                or len(set(value)) != len(value)):
            errors.append(f"{path}: expected distinct action names")
            return ()
        return tuple(value)

    owners = set()
    policies = {}
    for event, item in _mapping(raw, "policy_types", errors).items():
        path = f"policy_types.{event}"
        spec = _mapping(item, path, errors, {"object_type", "actions", "branches", "on_actions"})
        target = spec.get("object_type")
        actions = names(spec.get("actions"), path)
        if not isinstance(target, str) or target not in onto.object_types or not actions:
            errors.append(f"{path}: expected a known object type and managed actions")
            continue
        for name in actions:
            action = onto.action_types.get(name)
            if name in owners:
                errors.append(f"{path}: action {name} already has a policy")
            owners.add(name)
            if not action or len(action.parameters) != 1:
                errors.append(f"{path}: {name} must have exactly one parameter")
                continue
            param = next(iter(action.parameters.values()))
            if param.type != "object_ref" or param.object_type != target or not param.required:
                errors.append(f"{path}: {name} needs a required {target} object_ref")
        branches = []
        ranks = set()
        for key, value in _mapping(spec.get("branches"), path + ".branches", errors).items():
            label = f"{path}.branches.{key}"
            row = _mapping(value, label, errors, {"priority", "when", "require", "allow", "notify"})
            rank, when, notify = row.get("priority"), row.get("when"), row.get("notify")
            if type(rank) is not int or rank in ranks:
                errors.append(f"{label}: expected a unique integer priority")
                continue
            ranks.add(rank)
            if not isinstance(when, str) or not when.strip():
                errors.append(f"{label}: expected a when expression")
                continue
            errors.extend(onto._check_expr(when, None, label, {"obj": target}))
            require = names(row.get("require", []), label)
            allow = names(row.get("allow", []), label)
            if set(require) & set(allow) or not set(require + allow) <= set(actions):
                errors.append(f"{label}: overlapping or unmanaged actions")
            if notify is not None and (not isinstance(notify, str) or not notify.strip()):
                errors.append(f"{label}: invalid notification")
            branches.append(Branch(key, rank, when, require, allow, notify))
        if not branches:
            errors.append(f"{path}: expected nonempty branches")
        sources = names(spec.get("on_actions", []), path + ".on_actions")
        policies[event] = Policy(event, target, actions, tuple(sorted(branches, key=lambda b: b.priority)), sources)
    for policy in policies.values():
        for source in policy.on_actions:
            if source not in onto.action_types or source in owners:
                errors.append(f"policy_types.{policy.event}: expected an unmanaged source action, got {source}")
    return policies
