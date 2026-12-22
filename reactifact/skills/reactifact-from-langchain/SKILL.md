---
name: reactifact-from-langchain
description: Migrate LangChain or LangGraph agent code to reactifact, and translate between the two mental models. Use whenever the user has a LangChain/LangGraph chain, StateGraph, tool-calling agent or message-list memory and wants it in reactifact (or asks how the paradigms map), or is porting a RAG or multi-agent app off LangChain. Not for greenfield reactifact design (use `reactifact`).
---

# Migrating from LangChain / LangGraph to reactifact

The core shift: LangGraph passes a mutable **state dict** between nodes you run
by hand; reactifact has **typed artifacts** and a runtime that schedules nodes
when their input ports receive artifacts. There is no `state` to thread — you
create artifacts and the graph grows.

## Concept map

| LangChain / LangGraph | reactifact |
| --- | --- |
| `StateGraph`, `add_node`, `add_edge` | `Flow` with `flow.input(Model)`, `flow.node(fn, inputs={...})`, `flow.output(...)` |
| mutable state dict + reducers | typed `BaseModel` artifacts in a `Context` |
| `RunnableLambda` / a chain step | a typed Flow node (plain sync/async callable) |
| `@tool` / `Tool` | `reactifact.tools.tool` / `Tool` / `FunctionTool` |
| tool-calling loop (`AgentExecutor`) | `recipes.create_tool_agent` (system + tools + typed `finish`), or core `tools.ToolLoop` inside a node (`run_tool_loop` is deprecated) |
| `MemorySaver` / checkpointer | `Session` + a checkpoint/KV store |
| `messages: list[...]` as memory | artifacts (`Question`/`Answer`/…) across turns, or `ChatMemory` |
| conditional edges | typed union return + `node.case(Model)`, `flow.any_of`, `flow.join`, or port `.where(...)` |
| `app.invoke(...)` | `app = flow.compile(...); app.run(seed)` or `flow.run(seed)` |
| LangSmith traces | `Tracer(store=TraceStore(...))`, or a list of `Tracer`s on `RunConfig` |
| `langchain.evaluation` / LangSmith evals | `reactifact.eval` (`docs/en/eval.md`) |

## Porting recipe

1. **Name the state.** Every key the graph's state dict carries becomes a
   `BaseModel` artifact type.
2. **Turn each node into a Flow node.** The node's read-set becomes typed
   parameters bound via `inputs={...}`; what it wrote becomes a returned model,
   `Artifact`, `Linked`, `Updated`, `Deleted`, `Human`, or `Outbox`.
3. **Replace edges with typed ports.** Return a union and branch with
   `node.case(Model)`; use `flow.any_of` for alternatives and
   `flow.join(..., key=...)` for correlated all-of barriers. Ports carry
   lifecycle (`.created`/`.updated`/`.changed`), `.where`, `.debounce` and
   `.readonly`.
4. **Replace mutation with returned changes.** Any `state["k"] = v` becomes a
   returned model/`Artifact`/`Updated`; use `context: Context` only for direct
   queries/announcements inside a node body.
5. **Replace messages with artifacts.** Conversation turns are `Question` →
   `Answer` artifacts on one shared context; keep raw transcripts only where a
   model needs them (`ChatMemory` / `add_turn_context`).
6. **Test with `ScenarioLab`** (see the `reactifact-testing` skill) and score
   with `reactifact.eval`.

## From a mutable-state node

```python
# not-run: the LangChain side is not installed — shown for contrast
# LangGraph: mutate a shared state dict
def node(state):
    state["answer"] = call_model(state["question"])
    return state
```

```python
from pydantic import BaseModel
from reactifact import Context, Flow


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


flow = Flow("qa")
question = flow.input(Question)
out = flow.node(answer, inputs={"question": question}, name="answer_agent")
flow.output(out)

ctx = Context()
ctx.create(Question(text="hello"))
flow.compile(validate=False).run_context(ctx)
assert ctx.latest(Answer) is not None
```

## What you gain

- **Provenance by construction** — answers link to evidence; `reactifact.eval`
  can verify grounding structurally.
- **Determinism** — the runtime is a fixpoint over triggers; replay and golden
  tests are exact.
- **No framework lock-in on models** — a provider-agnostic `LLMProvider`, and a
  `FakeLLM`/`ReplayLLM` for tests.

## Where to look

- `docs/en/comparison.md` and `docs/en/why-reactifact.md` for the framing.
- `docs/en/concepts.md`, `docs/en/recipes.md` for idioms.
- The other reactifact skills for writing (`reactifact`), testing
  (`reactifact-testing`) and evaluating (`reactifact-eval`).
