# Core API

Every entry below is rendered straight from its docstring in the source —
signature, type hints, and the actual rationale text, not a hand-maintained
copy of it. If this page and [api.md](../en/api.md) or a docstring ever
disagree, the docstring is the truth; open an issue.

## Core

### Context

::: reactifact.Context

### Artifact

::: reactifact.Artifact

### Effects

::: reactifact.Effects

### Patch

::: reactifact.Patch

### Flow

::: reactifact.Flow

### FlowStage

::: reactifact.FlowStage

### Stage

::: reactifact.runtime.schedule.Stage

### Port

::: reactifact.Port

### NodeHandle

::: reactifact.NodeHandle

### Linked

::: reactifact.Linked

### Updated

::: reactifact.Updated

### Deleted

::: reactifact.Deleted

### Deletion

::: reactifact.Deletion

### Human

::: reactifact.Human

### Unscoped

::: reactifact.Unscoped

### Outbox

::: reactifact.Outbox

### Application

::: reactifact.Application

### RunConfig

::: reactifact.RunConfig

### ResourceContext

::: reactifact.ResourceContext

### RuntimeResources

::: reactifact.RuntimeResources

### PendingQuestion (HITL)

::: reactifact.PendingQuestion

### Budget

::: reactifact.budget.Budget

### BudgetTracker

::: reactifact.budget.BudgetTracker

## In the box

### Tool

::: reactifact.Tool

### FunctionTool

::: reactifact.FunctionTool

### tool

::: reactifact.tool

### tools.native

::: reactifact.tools.native.native_complete

::: reactifact.tools.native.parse_tool_calls

### AgentAsTool

::: reactifact.tools.agent.AgentAsTool

### ContextBuilder

::: reactifact.context_builder.ContextBuilder

::: reactifact.context_builder.TokenBudgetContextBuilder

### Verify

::: reactifact.verify.Verify

::: reactifact.verify.VerificationResult

::: reactifact.verify.VerificationFailed

## Audit & reproducibility

::: reactifact.audit.build_report

::: reactifact.audit.context_hash

::: reactifact.audit.AuditReport

## Redaction

::: reactifact.redaction.RegexRedactor

## Tool loop

### `ToolLoop`

::: reactifact.tools.ToolLoop

### `ToolLoopResult`

::: reactifact.tools.ToolLoopResult

### `ToolObservation`

::: reactifact.tools.ToolObservation

### `run_tool_loop` (deprecated compat)

::: reactifact.recipes.run_tool_loop

## Schema types

::: reactifact.types.register

::: reactifact.types.resolve

## Golden runs

::: reactifact.testing.capture

::: reactifact.testing.assert_golden

::: reactifact.testing.assert_golden_file

## Testing harness

::: reactifact.testing.ScenarioLab

::: reactifact.testing.RelationAssertions
