"""Standalone tracing for MCP server tool calls.

An MCP server can run without a `Runtime`/`Context` (for example as a stateless
HTTP endpoint), so its calls are not part of a conversation turn. They still
have a complete provenance record: one `RunTrace` per `tools/call`, with an
`AgentSpan`, a `ToolRun`, and a typed `McpToolCall` artifact under the span's
writes. `create_mcp_server(..., tracing=MCPTraceConfig(...))` attaches the
policy at the protocol bridge, so every registered tool is covered.

Tracing is observational: it never changes the tool result, never mutates a
`Context`, and a tracer/sink failure is logged without failing the MCP call.
"""

from __future__ import annotations

import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from pydantic import BaseModel, Field

from ..redaction import Redactor
from ..tools import ToolOutput, ToolRun
from ..tracing import AgentSpan, ArtifactRef, RunTrace, TraceColumn, Tracer

logger = logging.getLogger(__name__)

#: Argument names whose values are masked in recorded MCP calls. The match is
#: a case-insensitive substring, matching the usual `token`/`secret`/`password`
#: names from tool APIs. Pass `sensitive_keys=()` to disable key masking.
_DEFAULT_SENSITIVE_KEYS: tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
)


class McpToolCall(BaseModel):
    """Typed trace artifact for one MCP ``tools/call`` invocation.

    Written into the span's `writes` as JSON (`data_type="McpToolCall"`), so a
    trace dashboard can render columns such as ``MCP tool`` with
    `TraceColumn(type=McpToolCall, agent="mcp", field="tool",
    direction="write")`. `arguments` and `result_preview` are empty when the
    corresponding `record_*` flag is off; recorded values are redacted and
    bounded by the trace policy.
    """

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_preview: str = ""
    is_error: bool = False
    error: str | None = None
    duration_ms: float = 0.0


@dataclass(frozen=True)
class MCPRequestInfo:
    """Best-effort MCP protocol metadata for one ``tools/call``.

    Captured from the active MCP request context: request id, client info
    (`clientInfo.name`/`version`), protocol version, transport kind and the
    transport session id when available. Fields are empty when the server runs
    without an MCP request (for example a direct in-process tool call). It is
    passed to `MCPTraceConfig.context` callbacks and the non-empty fields are
    added to ``RunTrace.metadata`` with an ``mcp_`` prefix.
    """

    tool: str = ""
    request_id: str = ""
    transport: str = ""
    protocol_version: str = ""
    client_name: str = ""
    client_version: str = ""
    session_id: str = ""

    def to_metadata(self) -> dict[str, str]:
        values = {
            "mcp_tool": self.tool,
            "mcp_request_id": self.request_id,
            "mcp_transport": self.transport,
            "mcp_protocol_version": self.protocol_version,
            "mcp_client_name": self.client_name,
            "mcp_client_version": self.client_version,
            "mcp_session_id": self.session_id,
        }
        return {key: value for key, value in values.items() if value}


@dataclass(frozen=True)
class MCPTraceContext:
    """Per-call trace identity for an MCP server invocation.

    Return a fresh value from `MCPTraceConfig.context` to read request-scoped
    data (for example a principal/session from a `ContextVar`) at call time.
    The callback may accept an `MCPRequestInfo` argument to use MCP protocol
    metadata; zero-argument callbacks are supported too. `metadata` is stored
    verbatim as strings on `RunTrace.metadata`.
    """

    scope: str = ""
    session_id: str = ""
    metadata: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class MCPTraceConfig:
    """Policy for tracing MCP server tool calls.

    `tracer` may be a `Tracer`/`CompositeTracer` or a zero-argument provider
    resolved per call (useful when the app creates its tracer during startup);
    `None` or a provider returning `None` disables tracing. `context` may be a
    value or a per-call provider (optionally receiving `MCPRequestInfo`).

    Recording is conservative by default: arguments are not stored unless
    `record_arguments=True`; outputs are stored unless `record_output=False`.
    Both pass through the redactor, sensitive-key masking (arguments), and
    `max_data_chars` / `Tracer.limits.max_data_chars` bounds.
    """

    tracer: Tracer | Callable[[], Tracer | None] | None = None
    context: (
        Callable[[], MCPTraceContext]
        | Callable[[MCPRequestInfo], MCPTraceContext]
        | MCPTraceContext
        | None
    ) = None
    record_arguments: bool = False
    record_output: bool = True
    redactor: Redactor | None = None
    sensitive_keys: tuple[str, ...] = _DEFAULT_SENSITIVE_KEYS
    max_data_chars: int | None = None
    classify_error: Callable[[ToolOutput], str | None] | None = None


def mcp_columns() -> list[TraceColumn]:
    """Default trace-table columns for server-side MCP calls."""
    return [
        TraceColumn(
            label="MCP tool",
            field="tool",
            agent="mcp",
            type=McpToolCall,
            direction="write",
            scope="run",
        )
    ]


def _clip_text(value: str, limit: int | None) -> str:
    if limit is None or len(value) <= limit:
        return value
    if limit <= 0:
        return ""
    return value[: max(0, limit - 1)].rstrip() + "…"


def _redact_text(value: str, redactor: Redactor | None) -> str:
    if redactor is None:
        return value
    try:
        return redactor.redact(value)
    except Exception:  # noqa: BLE001 — a broken redactor must not leak or fail the call
        logger.warning("MCP trace redactor failed", exc_info=True)
        return "[redacted]"


def _is_sensitive_key(key: str, sensitive_keys: Sequence[str]) -> bool:
    lowered = key.lower()
    return any(part.lower() in lowered for part in sensitive_keys)


def _sanitize_value(
    value: Any,
    *,
    max_string: int,
    sensitive_keys: Sequence[str],
    redactor: Redactor | None,
) -> Any:
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            sanitized[name] = (
                "[redacted]"
                if _is_sensitive_key(name, sensitive_keys)
                else _sanitize_value(
                    item,
                    max_string=max_string,
                    sensitive_keys=sensitive_keys,
                    redactor=redactor,
                )
            )
        return sanitized
    if isinstance(value, (list, tuple)):
        return [
            _sanitize_value(
                item,
                max_string=max_string,
                sensitive_keys=sensitive_keys,
                redactor=redactor,
            )
            for item in value
        ]
    if isinstance(value, str):
        return _clip_text(_redact_text(value, redactor), max_string)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clip_text(_redact_text(str(value), redactor), max_string)


def _sanitize_arguments(
    arguments: Mapping[str, Any],
    *,
    max_chars: int | None,
    sensitive_keys: Sequence[str],
    redactor: Redactor | None,
) -> dict[str, Any]:
    max_string = 1000 if max_chars is None else max(64, min(1000, max_chars // 2))
    safe = _sanitize_value(
        dict(arguments or {}),
        max_string=max_string,
        sensitive_keys=sensitive_keys,
        redactor=redactor,
    )
    if not isinstance(safe, dict):
        safe = {"value": safe}
    encoded = json.dumps(safe, ensure_ascii=False, default=str)
    if max_chars is not None and len(encoded) > max_chars:
        return {"_truncated": _clip_text(encoded, max(0, max_chars // 2))}
    return safe


def _output_text(output: ToolOutput | None, caught: BaseException | None) -> str:
    if caught is not None or output is None:
        return ""
    if output.text:
        return output.text
    if output.data:
        return json.dumps(output.data, ensure_ascii=False, default=str)
    return ""


def _error_text(
    output: ToolOutput | None,
    caught: BaseException | None,
    classifier: Callable[[ToolOutput], str | None] | None,
) -> str | None:
    if caught is not None:
        return f"{type(caught).__name__}: {caught}"
    if output is None:
        return None
    if output.error:
        return output.error
    if output.error_info is not None:
        return str(output.error_info)
    if classifier is None:
        return None
    try:
        classified = classifier(output)
    except Exception:  # noqa: BLE001 — classification is trace-only
        logger.warning("MCP trace error classifier failed", exc_info=True)
        return None
    if classified:
        return str(classified)
    return None


def _fit_artifact(artifact: McpToolCall, max_chars: int | None) -> McpToolCall:
    """Shrinks preview/arguments/error until the JSON payload fits `max_chars`."""
    if max_chars is None:
        return artifact
    encoded = artifact.model_dump_json()
    while len(encoded) > max_chars and artifact.result_preview:
        excess = len(encoded) - max_chars
        current = len(artifact.result_preview)
        new_len = max(0, current - max(1, excess) - 8)
        if new_len >= current:
            new_len = current - 1
        artifact = artifact.model_copy(
            update={"result_preview": artifact.result_preview[:new_len]}
        )
        encoded = artifact.model_dump_json()
    if len(encoded) > max_chars and artifact.arguments:
        artifact = artifact.model_copy(update={"arguments": {}})
        encoded = artifact.model_dump_json()
    while len(encoded) > max_chars and artifact.error:
        excess = len(encoded) - max_chars
        current = len(artifact.error)
        new_len = max(0, current - max(1, excess) - 8)
        if new_len >= current:
            new_len = current - 1
        artifact = artifact.model_copy(
            update={"error": artifact.error[:new_len] or None}
        )
        encoded = artifact.model_dump_json()
    return artifact


def _resolve_tracer(config: MCPTraceConfig) -> Tracer | None:
    candidate: Any = config.tracer
    if callable(candidate):
        candidate = candidate()
    if candidate is None:
        return None
    return cast("Tracer | None", candidate)


def _get_attr(value: Any, name: str) -> Any:
    try:
        return getattr(value, name, None)
    except Exception:  # noqa: BLE001 — MCP context properties may raise outside a request
        return None


def _request_info_from_context(tool_name: str, context: Any | None) -> MCPRequestInfo:
    """Extracts request metadata from the MCP SDK context, best-effort."""
    if context is None:
        return MCPRequestInfo(tool=tool_name)
    try:
        request_context = _get_attr(context, "request_context")
        request_id_raw = _get_attr(request_context, "request_id")
        request_id = "" if request_id_raw is None else str(request_id_raw)
        protocol_version = str(_get_attr(request_context, "protocol_version") or "")
        session = _get_attr(request_context, "session")
        client_name = ""
        client_version = ""
        if session is not None:
            client_params = _get_attr(session, "client_params")
            client_info = _get_attr(client_params, "client_info")
            if client_info is not None:
                client_name = str(_get_attr(client_info, "name") or "")
                client_version = str(_get_attr(client_info, "version") or "")

        transport = ""
        session_id = ""
        if session is not None:
            connection = _get_attr(session, "_connection")
            if connection is not None:
                raw_session_id = _get_attr(connection, "session_id")
                if raw_session_id is not None:
                    session_id = str(raw_session_id)
            outbound = _get_attr(session, "_request_outbound")
            transport_context = _get_attr(outbound, "transport")
            kind = _get_attr(transport_context, "kind")
            if isinstance(kind, str):
                transport = kind
        if not transport:
            request = _get_attr(request_context, "request")
            if request is not None:
                scope = _get_attr(request, "scope")
                if isinstance(scope, dict) and scope.get("type") == "http":
                    transport = "http"
        return MCPRequestInfo(
            tool=tool_name,
            request_id=request_id,
            transport=transport,
            protocol_version=protocol_version,
            client_name=client_name,
            client_version=client_version,
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — request metadata is optional
        logger.warning("MCP request metadata lookup failed", exc_info=True)
        return MCPRequestInfo(tool=tool_name)


def _context_callback_arg(callback: Callable[..., Any]) -> tuple[str, str]:
    """Returns ('none'|'positional'|'keyword', parameter name) for a callback."""
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return "none", ""
    for parameter in signature.parameters.values():
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return "positional", parameter.name
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY:
            return "keyword", parameter.name
    return "none", ""


def _resolve_context(
    config: MCPTraceConfig, request_info: MCPRequestInfo | None = None
) -> MCPTraceContext:
    context: Any = config.context
    if context is None:
        return MCPTraceContext()
    if isinstance(context, MCPTraceContext):
        return context
    if callable(context):
        try:
            mode, name = _context_callback_arg(context)
            info = request_info if request_info is not None else MCPRequestInfo()
            if mode == "positional":
                resolved = context(info)
            elif mode == "keyword":
                resolved = context(**{name: info})
            else:
                resolved = context()
        except Exception:  # noqa: BLE001 — context lookup is trace-only
            logger.warning("MCP trace context lookup failed", exc_info=True)
            return MCPTraceContext()
        if isinstance(resolved, MCPTraceContext):
            return resolved
        if resolved is None:
            return MCPTraceContext()
    return MCPTraceContext()


def _resolve_max_chars(config: MCPTraceConfig, tracer: Tracer) -> int | None:
    value: Any = config.max_data_chars
    if value is None:
        limits = getattr(tracer, "limits", None)
        value = getattr(limits, "max_data_chars", None) if limits is not None else None
    if value is None:
        return None
    return max(1, int(value))


async def _record_mcp_call(
    tracer: Tracer,
    config: MCPTraceConfig,
    *,
    tool_name: str,
    arguments: Mapping[str, Any],
    output: ToolOutput | None,
    caught: BaseException | None,
    started_at: datetime,
    duration_ms: float,
    request_context: Any | None = None,
) -> None:
    request_info = _request_info_from_context(tool_name, request_context)
    max_chars = _resolve_max_chars(config, tracer)
    result_text = _output_text(output, caught)
    error_raw = _error_text(output, caught, config.classify_error)
    error_text = (
        _clip_text(_redact_text(error_raw, config.redactor), 500)
        if error_raw is not None
        else None
    )
    is_error = error_text is not None

    safe_arguments = (
        _sanitize_arguments(
            arguments,
            max_chars=max_chars,
            sensitive_keys=config.sensitive_keys,
            redactor=config.redactor,
        )
        if config.record_arguments
        else {}
    )
    result_text_redacted = _redact_text(result_text, config.redactor)
    if config.record_output:
        if max_chars is None:
            preview_limit = None
        else:
            args_size = len(json.dumps(safe_arguments, ensure_ascii=False, default=str))
            preview_limit = max(64, max_chars - args_size - 256)
        preview = _clip_text(result_text_redacted, preview_limit)
    else:
        preview = ""

    artifact = McpToolCall(
        tool=tool_name,
        arguments=safe_arguments,
        result_preview=preview,
        is_error=is_error,
        error=error_text,
        duration_ms=round(duration_ms, 3),
    )
    artifact = _fit_artifact(artifact, max_chars)
    encoded = artifact.model_dump_json()

    artifact_id = f"mcp-tool:{uuid4()}"
    span = AgentSpan(
        agent="mcp",
        stage="mcp",
        event_type="tool_call",
        event_artifact_type="McpToolCall",
        event_artifact_id=artifact_id,
        writes=[
            ArtifactRef(
                artifact_id=artifact_id,
                version=1,
                op_type="create",
                data_type="McpToolCall",
                data=encoded,
            )
        ],
        tools=[
            ToolRun(
                tool=tool_name,
                latency_ms=round(duration_ms, 3),
                ok=not is_error,
                error=error_text,
                chars=len(result_text),
                args=artifact.arguments if config.record_arguments else None,
                output=artifact.result_preview if config.record_output else None,
                started_at=started_at,
            )
        ],
        latency_ms=round(duration_ms, 3),
        error=error_text,
        started_at=started_at,
    )
    context = _resolve_context(config, request_info)
    metadata = {
        "channel": "mcp",
        **{str(key): str(value) for key, value in context.metadata.items()},
    }
    metadata.update(request_info.to_metadata())
    metadata["mcp_tool"] = tool_name
    trace = RunTrace(
        scope=context.scope,
        session_id=context.session_id,
        metadata=metadata,
        started_at=started_at,
        duration_ms=round(duration_ms, 3),
        outcome="error" if is_error else "ok",
        spans=[span],
    )
    await tracer.on_turn_end(trace)


async def _trace_tool_call(
    tool_name: str,
    arguments: Mapping[str, Any],
    operation: Callable[[], Awaitable[ToolOutput]],
    config: MCPTraceConfig,
    *,
    request_context: Any | None = None,
) -> ToolOutput:
    try:
        tracer = _resolve_tracer(config)
    except Exception:  # noqa: BLE001 — tracing is best-effort
        logger.warning("MCP tracer lookup failed", exc_info=True)
        tracer = None
    if tracer is None:
        return await operation()

    started_at = datetime.now(UTC)
    started = time.perf_counter()
    output: ToolOutput | None = None
    caught: BaseException | None = None
    try:
        output = await operation()
        return output
    except BaseException as exc:  # noqa: BLE001 — record then re-raise
        caught = exc
        raise
    finally:
        duration_ms = (time.perf_counter() - started) * 1000.0
        try:
            await _record_mcp_call(
                tracer,
                config,
                tool_name=tool_name,
                arguments=arguments,
                output=output,
                caught=caught,
                started_at=started_at,
                duration_ms=duration_ms,
                request_context=request_context,
            )
        except Exception:  # noqa: BLE001 — tracing must never fail the tool
            logger.warning("MCP trace recording failed", exc_info=True)


__all__ = [
    "MCPRequestInfo",
    "MCPTraceConfig",
    "MCPTraceContext",
    "McpToolCall",
    "mcp_columns",
]
