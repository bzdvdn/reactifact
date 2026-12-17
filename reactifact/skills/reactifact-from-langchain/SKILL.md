---
name: reactifact-from-langchain
description: Migrate LangChain or LangGraph agent code to reactifact, and translate between the two mental models. Use whenever the user has a LangChain/LangGraph chain, StateGraph, tool-calling agent or message-list memory and wants it in reactifact (or asks how the paradigms map), or is porting a RAG or multi-agent app off LangChain. Not for greenfield reactifact design (use `reactifact`).
---

# Migrating from LangChain / LangGraph to reactifact

The core shift: LangGraph passes a mutable **state dict** between nodes you run
by hand; reactifact has **typed artifacts** and a runtime that schedules agents
when their inputs appear. There is no `state` to thread — you create artifacts
and the graph grows.

## Concept map

| LangChain / LangGraph | reactifact |
| --- | --- |
| `StateGraph`, `add_node`, `add_edge` | `Group(steps=[...], on=[...])` (or a `Pipeline`) — the agent states the wake set; step typed inputs/`produces` hold the data contract |
| mutable state dict + reducers | typed `BaseModel` artifacts in a `Context` |
| `RunnableLambda` / a chain step | a `Step` (an agent's transformation) |
| `@tool` / `Tool` | `reactifact.tools.tool` / `Tool` / `FunctionTool` |
| tool-calling loop (`AgentExecutor`) | `ToolUseGroup` (system + tools) plus `steps=[...]` to turn the final `ToolAnswer` into domain artifacts, or `ToolUse` / `NativeToolUse` |
| `MemorySaver` / checkpointer | `Session` + a checkpoint/KV store |
| `messages: list[...]` as memory | artifacts (`Question`/`Answer`/…) across turns, or `ChatMemory` |
| conditional edges | `Consume.by_status(...)` / `by_field(...)`, absent-consume gates; `Pipeline.branch(...)` when exactly one branch must run |
| `app.invoke(...)` | `app = PIPELINE.to_application(); app.run(seed)` |
| LangSmith traces | `Tracer(store=TraceStore(...))`, or a list of `Tracer`s on `Runtime`/`RunConfig` |
| `langchain.evaluation` / LangSmith evals | `reactifact.eval` (`docs/en/eval.md`) |

## Porting recipe

1. **Name the state.** Every key the graph's state dict carries becomes a
   `BaseModel` artifact type.
2. **Turn each node into a step.** The node's read-set becomes the step's
   typed parameters; what it wrote becomes a returned model or
   `Ensure`/`Emit`/`Edit`/`Drop`/`Relate`. A node that only computes a value still
   has that value become an artifact, never a plain return value to the caller.
3. **Drop the edges.** You rarely declare transitions — an agent wakes when its
   `consumes` fire. Use `Consume.by_status`/`by_field` for a conditional edge,
   and `Select` for inputs a step needs without waking the agent again.
4. **Replace mutation with a returned change.** Any `state["k"] = v` becomes a
   returned model, `Ensure`/`Emit`, or `Edit(artifact, field=v)`; `effects` is
   only for low-level integrations and batched writes.
5. **Replace messages with artifacts.** Conversation turns are `Question` →
   `Answer` artifacts on one shared context; keep raw transcripts only where a
   model needs them (`ChatMemory`).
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
import asyncio
from pydantic import BaseModel
from reactifact import Application, Context, RuntimeResources
from reactifact._step import step
from reactifact._group import Group
from reactifact._pipeline import Pipeline


class Question(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


@step
async def answer(question: Question) -> Answer:
    return Answer(text=question.text.upper())


AnswerGroup = Group(steps=[answer], on=Question, name="answer_agent")
pipeline = Pipeline(seed_type=Question, answer_type=Answer)
pipeline.mount(AnswerGroup)
app = pipeline.to_application()
ctx = Context(resources=RuntimeResources())
ctx.create(Question(text="hello"))
app.run_context(ctx)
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
