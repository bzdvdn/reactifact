# Control flow: `Command`, `Send`, routes and loops

Reactifact does not have an imperative `Command(goto="node")` or
`Send("node", payload)`. That is deliberate: the next node is not selected by a
string name — it wakes because a **typed artifact** it consumes exists or
changed. The practical patterns below cover the same jobs as LangGraph control
flow without hand-maintained edge tables.

| LangGraph | Reactifact |
| --- | --- |
| `Command(goto="node")` | return a union artifact + `node.case(Model)`, port `.where(...)`, or `add_router(...)` |
| `Command(update={...})` | return `Artifact` / `Updated` / `Deleted` / `Linked` |
| `Send("node", payload)` | `flow.fanout(...)` for static branches; `list[Artifact[T]]` for a dynamic batch; `map_reduce(...)` for map/reduce work |
| `interrupt(...)` | `Human[T]` / `PendingQuestion` (resumed with `ctx.resume` or `Chat.respond`) |
| back-edge / `goto` to an earlier phase | `flow.stage(..., reopen=True)` + feedback artifact, or `Flow(..., allow_cycles=[T])` + `.changed` port |
| checkpointer | `Context`, sessions/checkpoints, `replay` |
| subgraph | `run_subflow(...)` or a smaller `Flow` composed into the larger graph |

## 1. Conditional routing instead of `Command(goto=...)`

Return a **union** from the routing node. Each downstream node subscribes to one
variant with `node.case(Model)`; only the produced case wakes it.

```python
from pydantic import BaseModel
from reactifact import Flow


class Question(BaseModel):
    text: str


class FastAnswer(BaseModel):
    text: str


class NeedRetrieval(BaseModel):
    query: str


def route(question: Question) -> FastAnswer | NeedRetrieval:
    if question.text.startswith("hello"):
        return FastAnswer(text="Hello!")
    return NeedRetrieval(query=question.text)


def answer_fast(item: FastAnswer) -> BaseModel:
    return item


def retrieve(item: NeedRetrieval) -> BaseModel:
    return item


flow = Flow("router")
question = flow.input(Question)
routed = flow.node(route, inputs={"question": question}, name="route")
flow.output(
    flow.node(answer_fast, inputs={"item": routed.case(FastAnswer)}, name="fast")
)
flow.output(
    flow.node(retrieve, inputs={"item": routed.case(NeedRetrieval)}, name="retrieve")
)
```

If the decision is a field on an existing artifact, filter the port instead of
creating a new type:

```python
decision = flow.node(decide, inputs={"question": question}.get("question"), name="decide")
# downstream:
#   final = flow.node(finalize, inputs={"d": decision.where(lambda d: d.action == "final")})
#   read  = flow.node(resolve,  inputs={"d": decision.where(lambda d: d.action == "read_sources")})
```

For an LLM/classifier router with a deterministic fallback use the recipe
`add_router(flow, MyRouter(), source=request)`. Every branch is validated
statically: renaming or removing a node cannot silently break a string target,
and `flow.wiring()` / `flow.describe()` show the resulting routes.

## 2. Dynamic fan-out instead of `Send`

### Static branches: `flow.fanout`

When the number of branches is known at build time:

```python
check, metrics = flow.fanout(question, check_policy, measure)
```

`fanout` mounts each branch from the same source and returns handles in order;
combine them later with `flow.join(...)` or `flow.any_of(...)`.

### Dynamic batch: a node returns `list[Artifact[T]]`

When one artifact fans out into **N** items, return a list of artifacts with
stable ids:

```python
from pydantic import BaseModel
from reactifact import Artifact, Flow


class Question(BaseModel):
    text: str


class Item(BaseModel):
    text: str


class Collected(BaseModel):
    items: list[str]


def split(question: Question) -> list[Artifact[Item]]:
    return [
        Artifact(Item(text=f"{question.text}:{index}"), id=f"item:{index}")
        for index in range(3)
    ]


def collect(items: list[Artifact[Item]]) -> Collected:
    return Collected(items=[item.data.text for item in items])


flow = Flow("send-like")
question = flow.input(Question)
items = flow.node(split, inputs={"question": question}, name="split")
out = flow.node(
    collect,
    inputs={"items": items.created.changed.debounce()},
    name="collect",
)
flow.output(out)
```

- each `Item` is a normal artifact; consumers can read one or all of them;
- `.debounce()` on the list port collects all items emitted in one generation;
- use `.changed` rather than `.created` if a task can be updated/retried;
- use stable ids (`item:{key}`) so a retry refreshes the same entity instead of
  duplicating it.

### `map_reduce` for independent tasks

For a batch of isolated map tasks that reduce into one result, use the recipe:

```python
import asyncio
from reactifact import Context
from reactifact.recipes import map_reduce


async def main() -> None:
    context = Context()
    result = await map_reduce(
        context,
        ["alpha", "beta", "gamma"],
        map_fn=lambda payload, index: {"text": payload["value"].upper()},
        reduce_fn=lambda rows: {"joined": " | ".join(row["text"] for row in rows)},
        key="my-job",
        concurrency=3,
        on_error="collect",
    )
    print(result.reduced)


asyncio.run(main())
```

`map_reduce` creates stable `MapTask`s, runs the worker node per task, wakes
the reducer on the debounced `list[MapResult]`, and returns `MapReduced`.
`on_error="collect"` keeps failed tasks as `MapResult(error=...)`; the default
`"fail_fast"` propagates. It runs in an isolated child `Context` — use
`result.context` for provenance or merge results explicitly.

### `Send` to different node types

There is no string target to dispatch to. Return different **artifact types**
for different destinations (`FastAnswer` vs `NeedRetrieval`), or one `Subtask`
type with a `kind` field and route with port `.where(lambda task: task.kind ==
...)` / `add_router(...)`.

## 3. Returning to an earlier stage / loops

Stages are ordered phases, but a later stage can re-enter an earlier one that
was declared with `reopen=True`. The trigger is an **artifact event** matching
a node in that earlier stage — not a `goto`.

```python
from pydantic import BaseModel
from reactifact import Artifact, Budget, Flow


class X(BaseModel):
    count: int = 0


class Y(BaseModel):
    count: int = 0


class Done(BaseModel):
    count: int = 0


def step_a(x: X) -> Y:
    return Y(count=x.count + 1)


def step_b(y: Y) -> Artifact[X] | Artifact[Done]:
    if y.count >= 3:
        return Artifact(Done(count=y.count), id="done:1")
    # same id -> new version of X -> updated event -> reopen stage "a"
    return Artifact(X(count=y.count), id="x:1")


flow = Flow("review-loop", allow_cycles=[X])
x = flow.input(X).changed
with flow.stage("a", reopen=True) as stage_a:
    y = stage_a.node(step_a, inputs={"x": x}, name="a", provenance=None)
with flow.stage("b") as stage_b:
    out = stage_b.node(step_b, inputs={"y": y}, name="b", provenance=None)
flow.output(out.case(Done))

result = flow.run(
    Artifact(X(count=0), id="x:1"),
    budget=Budget(max_runs=20),
)
done = result.latest(Done)
assert done is not None
print(done.data.count)  # 3
```

How the runtime executes it:

1. stage `a` runs to quiescence: `X` -> `Y`;
2. stage `b` runs: `Y` -> `X` (updated) or `Done`;
3. after a stage settles, `run_stages` checks whether any **earlier**
   `reopen=True` stage has pending matching events; stage `a` does, so the
   scheduler returns to it;
4. when `step_b` returns `Done`, no event for stage `a` remains and the run
   finishes.

Rules and gotchas:

- put `reopen=True` on the **earlier** stage you want to re-enter;
- the feedback artifact must match an input port in that stage — usually
  `.changed` (`created` + `updated`) or `.updated`; refresh the same id to emit
  an update;
- bound the loop with `Budget(max_runs=...)` / `max_iterations` (and/or a port
  predicate `.where(...)`); there is no structural termination guarantee;
- `allow_cycles=[T]` documents an expected artifact cycle; the trace still
  records `stage_enter` / `stage_settled` decisions with `reopen=true`;
- if a later stage produces an event for a non-reopen earlier stage, validation
  flags it; either set `reopen=True` or consume the event in a later stage.

For generate → critique → rewrite, prefer the ready-made recipe instead of
building the loop by hand:

```python
from reactifact import Flow
from reactifact.recipes import ReflectionLoop, add_reflection_loop

# MyLoop subclasses ReflectionLoop and implements draft/critique/rewrite/finish;
# max_rounds and accept_at own the loop bounds.
flow = Flow("reflection")
topic = flow.input(Topic)
final = add_reflection_loop(flow, MyLoop(), source=topic)
```

## 4. HITL, checkpoints and subflows

| Need | Use |
| --- | --- |
| pause for a person and resume | return `Human[AnswerModel]` / `PendingQuestion`; resume with `ctx.resume(...)` or `Chat.respond(...)` |
| interrupt and wait for typed form fields | `Human[Model]` sets `resolution_schema`; invalid answers are rejected before resume |
| checkpoint / replay / fork | `Context` commits/checkpoints, `SessionStore`, `replay`, `context.branch()` / `merge()` |
| isolated child run | `run_subflow(...)` with parent trace/provenance links; or a separate `Flow` composed into the caller |
| stage re-entry | `flow.stage(..., reopen=True)` + feedback artifact (above) |

## 5. Coming from LangGraph: migration checklist

1. Replace shared `State`/`TypedDict` fields with typed Pydantic artifact
   models; give derived artifacts stable ids.
2. Replace `add_edge` / `add_conditional_edges` with typed inputs
   (`inputs={"artifact": port}`), `node.case(Model)` and `.where(...)`.
3. Replace `Command(goto=...)` with a union return; `Command(update=...)`
   becomes returning `Artifact` / `Updated` / `Linked`.
4. Replace `Send(...)` with `flow.fanout(...)` (static), a node returning
   `list[Artifact[T]]`, or `map_reduce(...)` (dynamic tasks).
5. Replace an interrupt/checkpointer with `Human` / `PendingQuestion` plus
   `Context`/`Chat`; use `Budget` to bound loops.
6. Run `flow.validate()` and inspect `flow.wiring()` / `flow.describe()` /
   `flow.mermaid()` before running; unresolved producers/consumers fail
   statically.
