# Native policy decisions

The optional `policy_types` mapping binds an event name to a stored object type,
a set of managed actions and ordered branches. See
[the inspection example](../examples/policies/ontology.yaml).

```python
from nano_onto import Actor, Engine, Ontology

actor = Actor("sam", "operator")
engine = Engine(Ontology.load("examples/policies/ontology.yaml"))
engine.load_seed({"objects": {"Package": [{"code": "P1", "inspection": "failed"}]}})
args = ("inspection_result", "Package", "P1", actor)
decision = engine.decide(*args)
assert decision.mandatory_actions == ["quarantine"]
assert engine.available_actions(*args) == ["quarantine"]
result = engine.execute("quarantine", {"package": "P1"}, actor)
assert result.ok
```

## Contract

- Phase 1 supports actions with one required object reference. An action can
  belong to only one policy. Other actions retain their original semantics.
  Include every action that must be governed, including alternate write paths.
- Each branch has a distinct integer priority and a string expression over
  `obj` and `actor`. Lowest number first, first true branch wins. Expressions
  use the existing ontology evaluator. Use the string `"True"` for a fallback.
- `require` lists obligations for the caller. `allow` lists optional actions.
  They are disjoint. `notify` is a message code for the application. Omitted
  managed actions are prohibited, including when no branch matches.
- `decide` reads a stored object using the actor's visibility rules. It returns
  the policy classification, branch trace and action availability. A policy may
  require an action that this actor cannot perform. Check `availability`
  for `available`, `pending_approval` or `denied`. These read-only APIs never
  create an approval, record an audit entry or apply an effect.
- `available_actions` lists only actions executable immediately. The snapshot
  can go stale. Direct execution and final approval evaluate the policy again
  in the write transaction. A blocked action produces a denial and audit trace.
- Policy results can reveal information about conditions. Use trusted actors
  and avoid exposing decisions about sensitive fields to unauthorized audiences.

The caller is responsible for submitting mandatory actions and sending notifications.
There is no automatic dispatch, scheduling, multi-action ordering or event delivery
in this version. The SDK has no domain-specific handlers.
