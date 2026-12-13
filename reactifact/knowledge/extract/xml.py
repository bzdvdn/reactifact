"""XML extractor (optional ``knowledge-xml`` extra for `defusedxml`)."""

from __future__ import annotations

from typing import Any

from ..._extras import require_extra
from ..models import Document, RawDocument, Section
from ..offload import OffloadPolicy
from .base import OffloadedExtractor, document_title

_MAX_NODES = 20_000
_MAX_DEPTH = 64


class XmlExtractor(OffloadedExtractor):
    """Flattens an XML document into path-addressed sections.

    A document like ``<catalog><item>…</item></catalog>`` becomes one section
    per top-level child, with each leaf rendered as ``path: text``. Parsing uses
    `defusedxml`, so entity expansion and external entities are refused.
    """

    def __init__(
        self,
        *,
        max_nodes: int = _MAX_NODES,
        max_depth: int = _MAX_DEPTH,
        policy: OffloadPolicy | None = None,
    ) -> None:
        super().__init__(policy)
        self.max_nodes = max(1, max_nodes)
        self.max_depth = max(1, max_depth)

    def extract_sync(self, document: RawDocument) -> Document:
        """Render top-level children as path-addressed sections."""
        etree = require_extra("XmlExtractor", "defusedxml.ElementTree", "knowledge-xml")
        try:
            root = etree.fromstring(document.data)
        except Exception as exc:  # noqa: BLE001 — malformed XML is a document error
            raise ValueError(f"malformed XML in {document.uri!r}: {exc}") from exc
        title = document_title(document)
        nodes = 0
        sections: list[Section] = []

        def walk(element: Any, path: str, depth: int, out: list[str]) -> None:
            nonlocal nodes
            nodes += 1
            if nodes > self.max_nodes:
                raise ValueError(f"XML exceeds max_nodes={self.max_nodes}")
            if depth > self.max_depth:
                raise ValueError(f"XML exceeds max_depth={self.max_depth}")
            text = (element.text or "").strip()
            if text:
                out.append(f"{path}: {text}")
            for key, value in element.attrib.items():
                out.append(f"{path}@{key}: {value}")
            for child in element:
                walk(child, f"{path}/{child.tag}", depth + 1, out)

        children = list(root)
        if not children:
            body: list[str] = []
            walk(root, root.tag, 0, body)
            sections.append(Section(heading=root.tag, body="\n".join(body)))
        else:
            seen: dict[str, int] = {}
            for child in children:
                tag = str(child.tag)
                seen[tag] = seen.get(tag, 0) + 1
                suffix = "" if seen[tag] == 1 else f"[{seen[tag]}]"
                body = []
                walk(child, f"{root.tag}/{tag}{suffix}", 1, body)
                sections.append(Section(heading=f"{tag}{suffix}", body="\n".join(body)))
        return Document(
            uri=document.uri,
            title=title,
            sections=tuple(sections),
            metadata=document.metadata,
        )


__all__ = ["XmlExtractor"]
