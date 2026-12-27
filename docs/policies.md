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
receipt = engine.dispatch(*args, event_id="inspection-42")
assert receipt["status"] == "executed"
assert engine.dispatch(*args, event_id="inspection-42") == receipt
```

## Contract

- Dispatch supports actions with one required object reference. An action can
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

## Dispatching a trusted event

Call `dispatch` when the source publishes a new snapshot, even if the agent
proposes no write. Use a stable, globally unique event ID per store. Reuse it
only for retries by the same actor on the same event and object. Receipts
persist in store metadata. Keep the store across retries and protect access
to the original decision trace. Dispatch rechecks read access on replay.

The engine selects the first matching branch under the store lock and runs
only its required actions, in declaration order. Optional actions remain
explicit calls. Each action must still be required by that branch and pass
its own checks. The receipt contains the original decision, the initial
action attempts in results, and the overall status. A notification is a code
for the host to deliver. A branch without obligations returns matched.
No branch returns unmatched. Neither writes business objects.

On pending_approval, use the last result's request_id with the usual
approve or reject API. Retry dispatch with the original event ID to observe
the outcome and continue any remaining actions. The original attempt stays
in the trace. Approval rechecks action eligibility as the original requester.
A denial or rejection stops the sequence. Completed actions remain committed.
An exception rolls back the current dispatch transaction including audit and
receipt writes. Approvals run in separate transactions.

## MCP and HTTP

An ontology with policies exposes these tools over stdio and the authenticated
HTTP JSON-RPC endpoint `POST /mcp`. Use `tools/call` with the tool name and
string arguments. The server assigns the actor from the session or bearer token.
Only grant access to trusted users who may see policy traces.

- `onto_decide` takes event, object_type and object_id.
- `onto_available_actions` takes the same arguments and returns an actions list.
- `onto_dispatch` additionally requires event_id. Inspect the receipt status
  for business denials. Use `onto_approve` or `onto_reject` as the approver,
  then repeat the dispatch as the original requester.

Example request body for the inspection example:

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"onto_dispatch","arguments":{"event":"inspection_result","object_type":"Package","object_id":"P1","event_id":"inspection-42"}}}
```

## Automatic action subscriptions

Add `on_actions: [inspect]` alongside `branches` in a policy when the ontology
defines an unmanaged source action named inspect. After applying the source
effects the engine dispatches once per created or changed target object in the
same transaction under the requester's identity. A pending source action fires
only on execution. No-op updates, link-only effects, dry runs, seed loading
and external SQL writes do not trigger events. Managed sources are rejected
to prevent recursive dispatch.

The source result includes dispatches for the requester. An approving actor
does not receive another user's policy traces. Each subscription generates
a fresh event ID recorded in the audit log. Use that ID for continuation.
A denied or pending obligation does not undo the source write. Exceptions
roll back the transaction. Deduplication covers dispatch retries, not repeated
source calls. Hosts remain responsible for delivery of notifications.
