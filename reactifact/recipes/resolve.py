"""recipes — lazy reference materialization on typed ``Flow`` (§6, §34).

``add_materialize_doc`` wakes on a ``SourceRef`` artifact, resolves it through
its configured ``Source``, creates the domain document under a stable
``resolved:{ref_id}`` id, and links it ``materialized_from → SourceRef``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping
from typing import Any, TypeVar

from pydantic import BaseModel

from ..artifacts import Artifact
from ..capture import (
    CaptureStatus,
    CaptureStore,
    ExtractorIdentity,
    SourceCapture,
    build_capture,
    package_version,
)
from ..context import Context
from ..flow import Flow, FlowStage, Linked, NodeHandle, Port
from ..provenance import EXTRACTED_FROM, MATERIALIZED_FROM
from ..sources import SourceRef

DocT = TypeVar("DocT", bound=BaseModel)


def _report(
    on_error: Callable[[SourceRef, BaseException | None], None] | None,
    ref: SourceRef,
    error: BaseException | None,
) -> None:
    if on_error is None:
        return
    with contextlib.suppress(Exception):  # observer must not break the turn
        on_error(ref, error)


def _doc_from_type(
    doc_type: type[DocT],
    ref: SourceRef,
    content: str,
    *,
    text_field: str,
    field_map: Mapping[str, str] | None,
) -> DocT:
    fields = getattr(doc_type, "model_fields", {})
    if text_field not in fields:
        raise TypeError(
            f"{doc_type.__name__} has no {text_field!r} field for the resolved "
            "content; pass doc_factory=... or another text_field=..."
        )
    values: dict[str, Any] = {text_field: content}
    for field in fields:
        if not isinstance(field, str) or field == text_field:
            continue
        source_field = (field_map or {}).get(field, field)
        if hasattr(ref, source_field):
            values[field] = getattr(ref, source_field)
    return doc_type(**values)


def add_materialize_doc(
    flow: Flow | FlowStage,
    *,
    source: Port[SourceRef] | NodeHandle[SourceRef],
    doc_type: type[DocT],
    doc_factory: Callable[[Context, Artifact[SourceRef], str], DocT] | None = None,
    text_field: str = "text",
    field_map: Mapping[str, str] | None = None,
    relation: str = MATERIALIZED_FROM,
    refresh: bool = True,
    on_error: Callable[[SourceRef, BaseException | None], None] | None = None,
    provenance: Any = None,
    name: str = "materialize",
    capture: bool = False,
    extractor: ExtractorIdentity | None = None,
    capture_store: CaptureStore | None = None,
) -> Port[DocT]:
    """Mount ref → document materialization on ``flow`` and return its doc port.

    Builds the document with ``doc_factory(context, ref_artifact, content)``
    (full control) or ``doc_type=Model`` (content goes to ``text_field``; model
    fields are filled from the ref: ``locator``, ``source_id``, ``title``,
    ``query_id``, ``score``, ``metadata``). The document id is
    ``resolved:{ref.id}``; an existing document is reused with
    ``refresh=False``. A missing source or resolve failure is reported to
    ``on_error(ref, exc)`` and returns ``None``, never a crash.

    With ``capture=True`` the node also creates a ``SourceCapture`` artifact
    (``capture:resolved:{ref.id}``) linked ``doc --extracted_from--> capture``
    and ``capture --materialized_from--> ref``; a failed resolution emits a
    failed capture instead of hiding the attempt. ``extractor=`` overrides the
    source's ``capture_identity()``; ``capture_store`` archives raw bytes
    content-addressed and marks ``raw_archived=True``.
    """
    if not (isinstance(doc_type, type) and issubclass(doc_type, BaseModel)):
        raise TypeError("doc_type must be a BaseModel subclass")
    source_port = source.created if isinstance(source, NodeHandle) else source

    async def materialize(
        context: Context,
        ref_art: Artifact[SourceRef],
    ) -> Any:
        ref_data = ref_art.data
        doc_id = f"resolved:{ref_art.id}"
        capture_id = f"capture:{doc_id}"
        if not refresh and context.get(doc_id) is not None:
            return None
        retrieval: dict[str, Any] = {
            "source_id": ref_data.source_id,
            "locator": ref_data.locator,
        }
        if ref_data.fragment:
            retrieval["fragment"] = ref_data.fragment
        if ref_data.query_id:
            retrieval["query_id"] = ref_data.query_id

        def failed_capture(
            identity: ExtractorIdentity, error: str
        ) -> tuple[Linked[Any], None]:
            cap = build_capture(
                source_id=ref_data.source_id,
                locator=ref_data.locator,
                fragment=ref_data.fragment,
                resolution=None,
                extractor=identity,
                status=CaptureStatus.FAILED,
                error=error,
                retrieval=retrieval,
            )
            return (
                Linked(
                    Artifact(cap, id=capture_id),
                    links=((MATERIALIZED_FROM, ref_art),),
                ),
                None,
            )

        resolved = context.resources.get_source(ref_data.source_id)
        if resolved is None:
            _report(on_error, ref_data, None)
            if capture:
                return failed_capture(
                    extractor
                    or ExtractorIdentity(
                        id="missing-source", version=package_version()
                    ),
                    f"source {ref_data.source_id!r} is not registered",
                )
            return None
        try:
            resolution = await resolved.resolve_captured(ref_data)
        except Exception as exc:  # noqa: BLE001 — honest no-op, reported to caller
            _report(on_error, ref_data, exc)
            if capture:
                return failed_capture(
                    extractor or resolved.capture_identity(ref_data),
                    f"{type(exc).__name__}: {exc}",
                )
            return None
        content = resolution.content
        if doc_factory is not None:
            doc = doc_factory(context, ref_art, content)
        else:
            doc = _doc_from_type(
                doc_type,
                ref_data,
                content,
                text_field=text_field,
                field_map=field_map,
            )
        if not capture:
            return Linked(
                Artifact(doc, id=doc_id),
                links=((relation, ref_art),),
            )
        identity = extractor or resolved.capture_identity(ref_data)
        raw_archived = False
        if capture_store is not None and resolution.raw is not None:
            await capture_store.put(resolution.raw)
            raw_archived = True
        cap = build_capture(
            source_id=ref_data.source_id,
            locator=ref_data.locator,
            fragment=ref_data.fragment,
            resolution=resolution,
            extractor=identity,
            retrieval=retrieval,
            raw_archived=raw_archived,
        )
        cap_result = Linked(
            Artifact(cap, id=capture_id),
            links=((MATERIALIZED_FROM, ref_art),),
        )
        doc_result = Linked(
            Artifact(doc, id=doc_id),
            links=((relation, ref_art), (EXTRACTED_FROM, capture_id)),
        )
        return (cap_result, doc_result)

    linked: Any = Linked
    artifact: Any = Artifact
    return_annotation: Any = linked[artifact[doc_type]] | None
    if capture:
        return_annotation = (
            tuple[
                linked[artifact[SourceCapture]],
                linked[artifact[doc_type]] | None,
            ]
            | None
        )
    materialize.__annotations__ = {
        "context": Context,
        "ref_art": artifact[SourceRef],
        "return": return_annotation,
    }
    node = flow.node(
        materialize,
        name=name,
        inputs={"ref_art": source_port},
        provenance=provenance,
    )
    return node.case(doc_type)


__all__ = ["add_materialize_doc"]
