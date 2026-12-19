"""Confluence connector — spaces, linked pages and full page reads."""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Sequence
from typing import Literal
from urllib.parse import parse_qs, urlparse

import httpx

from ...logging import get_logger
from ..errors import SourceError
from ..models import DocumentMeta, RawDocument

logger = get_logger(__name__)

ContentMode = Literal["card", "full"]
_PAGE_SIZE = 100
_NON_CONTENT = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_HEADING = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>", re.S)
_WHITESPACE = re.compile(r"\s+")
_PAGE_LINK = re.compile(
    r"/(?:pages/viewpage\.action\?pageId=|wiki/spaces/[^/]+/pages/)(\d+)"
)
_PAGE_ID = re.compile(r"^\d{1,20}$")
_CHILDREN_MACRO = re.compile(r"""ac:name\s*=\s*["'](?:children|pagetree)["']""", re.I)


class ConfluenceConnector:
    """A `ListingConnector` over Confluence pages.

    Index either every page in the given spaces, explicit page ids, or both.
    ``mode="card"`` builds a compact Markdown card (space, headings, excerpt);
    ``mode="full"`` returns the page's storage HTML so the pipeline's
    ``HtmlExtractor`` owns the conversion. The page version is the incremental
    fingerprint.

    ``spaces`` selects which spaces to enumerate. ``allowed_spaces`` is a
    separate allowlist applied to every candidate, including explicit
    ``page_ids``: pass it when a page-id reader still needs a space boundary.
    It defaults to ``spaces`` (the previous behaviour); an explicit empty
    sequence allows every space. ``include_children="auto"`` fetches child
    pages only when the storage HTML contains a ``children``/``pagetree``
    macro; ``True`` fetches them for every page, ``False`` never does.
    """

    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        spaces: Sequence[str] = (),
        page_ids: Sequence[str] = (),
        allowed_spaces: Sequence[str] | None = None,
        mode: ContentMode = "card",
        max_pages: int = 1000,
        include_children: bool | Literal["auto"] = False,
        source_id: str = "confluence",
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        verify: bool | str = True,
        max_concurrency: int = 4,
        strict: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not spaces and not page_ids:
            raise ValueError(
                "ConfluenceConnector needs spaces=, page_ids=, or both; "
                "an empty selector must not reconcile a corpus as deleted"
            )
        if mode not in ("card", "full"):
            raise ValueError("mode must be 'card' or 'full'")
        self.base_url = base_url.rstrip("/")
        self.spaces = tuple(space for space in spaces if space)
        self.page_ids = tuple(str(page) for page in page_ids if str(page))
        self.allowed_spaces = (
            tuple(space for space in allowed_spaces if space)
            if allowed_spaces is not None
            else self.spaces
        )
        if include_children not in (True, False, "auto"):
            raise ValueError("include_children must be True, False or 'auto'")
        self.mode = mode
        self.max_pages = max(1, max_pages)
        self.include_children = include_children
        self.source_id = source_id
        self.timeout = timeout
        self.verify = verify
        self.max_concurrency = max(1, max_concurrency)
        self.strict = strict
        self.transport = transport
        self._headers = {
            "User-Agent": "reactifact-knowledge/0.1",
            **dict(headers or {}),
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"
        self._client = client
        self._owns_client = client is None

    async def aclose(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def list_documents(self) -> list[DocumentMeta]:
        """List pages from the selected spaces/ids with version fingerprints."""
        pages = await self._pages()
        documents = [
            DocumentMeta(
                uri=f"confluence://{page['id']}",
                step_id=str(page["id"]),
                fingerprint=str(page.get("version") or ""),
                content_type="text/html" if self.mode == "full" else "text/markdown",
            )
            for page in pages
        ]
        return sorted(documents, key=lambda document: document.uri)

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Read the requested pages (or all selected pages) as raw documents."""
        if uris is None:
            uris = {document.uri for document in await self.list_documents()}
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def one(uri: str) -> RawDocument | None:
            page_id = _page_id(uri)
            if page_id is None:
                return None
            async with semaphore:
                return await self._read_page(page_id)

        return [
            document
            for document in await asyncio.gather(*(one(uri) for uri in sorted(uris)))
            if document is not None
        ]

    async def _pages(self) -> list[dict[str, object]]:
        pages: dict[str, dict[str, object]] = {}
        if self.spaces:
            for page in await self._space_pages():
                if self._allowed_space(page):
                    pages[str(page["id"])] = page
        for page_id in self.page_ids:
            meta = await self._page_meta(page_id)
            if meta is not None and self._allowed_space(meta):
                pages[str(meta["id"])] = meta
        return sorted(pages.values(), key=lambda page: str(page["id"]))[
            : self.max_pages
        ]

    async def _space_pages(self) -> list[dict[str, object]]:
        pages: list[dict[str, object]] = []
        for space in self.spaces:
            start = 0
            while len(pages) < self.max_pages:
                limit = min(_PAGE_SIZE, self.max_pages - len(pages))
                try:
                    response = await self._request(
                        "GET",
                        f"{self._api}/rest/api/content",
                        params={
                            "spaceKey": space,
                            "type": "page",
                            "status": "current",
                            "start": start,
                            "limit": limit,
                            "expand": "version,space",
                        },
                    )
                    payload = response.json()
                except SourceError:
                    if self.strict:
                        raise
                    logger.warning(
                        "confluence listing failed for %s", space, exc_info=True
                    )
                    break
                results = (
                    payload.get("results", []) if isinstance(payload, dict) else []
                )
                if not isinstance(results, list):
                    break
                for page in results:
                    if isinstance(page, dict) and page.get("id"):
                        pages.append(_page_meta(page))
                if len(results) < limit:
                    break
                start += len(results)
        return pages

    async def _page_meta(self, page_id: str) -> dict[str, object] | None:
        try:
            response = await self._request(
                "GET",
                f"{self._api}/rest/api/content/{page_id}",
                params={"expand": "version,space"},
            )
            payload = response.json()
        except SourceError as exc:
            if exc.status_code == 404:
                return None
            if self.strict:
                raise
            logger.warning(
                "confluence page metadata failed for %s", page_id, exc_info=True
            )
            return None
        return _page_meta(payload) if isinstance(payload, dict) else None

    async def _read_page(self, page_id: str) -> RawDocument | None:
        try:
            response = await self._request(
                "GET",
                f"{self._api}/rest/api/content/{page_id}",
                params={"expand": "body.storage,version,space"},
            )
            payload = response.json()
        except SourceError as exc:
            if exc.status_code == 404:
                return None
            if self.strict:
                raise
            logger.warning("confluence page read failed for %s", page_id, exc_info=True)
            return None
        if not isinstance(payload, dict):
            return None
        meta = _page_meta(payload)
        if not self._allowed_space(meta):
            return None
        body = payload.get("body")
        storage = body.get("storage") if isinstance(body, dict) else None
        page_html = storage.get("value") if isinstance(storage, dict) else ""
        storage_text = str(page_html or "")
        source_url = f"{self.base_url}/pages/viewpage.action?pageId={page_id}"
        title = str(meta.get("title") or f"Confluence page {page_id}")
        space_name = str(meta.get("spaceName") or "")
        children = (
            await self._children(page_id) if self._want_children(storage_text) else []
        )
        if self.mode == "full":
            content = storage_text
            if children:
                content += _children_html(children)
            content_type = "text/html"
        else:
            content = _card(title, space_name, storage_text, source_url, children)
            content_type = "text/markdown"
        return RawDocument(
            step_id=str(page_id),
            uri=f"confluence://{page_id}",
            content_type=content_type,
            data=content.encode("utf-8"),
            metadata={
                **meta,
                "documentId": f"confluence://{page_id}",
                "sourceUrl": source_url,
                "title": title,
            },
        )

    async def _children(self, page_id: str) -> list[dict[str, str]]:
        try:
            response = await self._request(
                "GET",
                f"{self._api}/rest/api/content/{page_id}/child/page",
                params={"limit": 100, "expand": "version"},
            )
            payload = response.json()
        except SourceError:
            if self.strict:
                raise
            return []
        results = payload.get("results", []) if isinstance(payload, dict) else []
        if not isinstance(results, list):
            return []
        return [
            {"id": str(page["id"]), "title": str(page.get("title") or "")}
            for page in results
            if isinstance(page, dict) and page.get("id")
        ]

    def _want_children(self, storage_html: str) -> bool:
        if self.include_children is True:
            return True
        if self.include_children is False:
            return False
        return bool(_CHILDREN_MACRO.search(storage_html))

    def _allowed_space(self, page: dict[str, object]) -> bool:
        if not self.allowed_spaces:
            return True
        key = str(page.get("spaceKey") or "")
        name = str(page.get("spaceName") or "")
        return any(space in (key, name) for space in self.allowed_spaces)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str | int] | None = None,
    ) -> httpx.Response:
        try:
            response = await self._get_client().request(
                method, url, params=params, headers=self._headers
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"Confluence {method} {url} failed: {exc}") from exc
        if response.status_code >= 400:
            raise SourceError(
                f"Confluence {method} {url} returned {response.status_code}",
                status_code=response.status_code,
            )
        return response

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                verify=self.verify,
                transport=self.transport,
                follow_redirects=True,
            )
        return self._client

    @property
    def _api(self) -> str:
        return self.base_url


def _page_meta(page: dict[str, object]) -> dict[str, object]:
    version = page.get("version") or {}
    space = page.get("space") or {}
    return {
        "id": str(page.get("id") or ""),
        "title": str(page.get("title") or ""),
        "version": (version.get("number") if isinstance(version, dict) else None) or "",
        "spaceKey": (space.get("key") if isinstance(space, dict) else None) or "",
        "spaceName": (space.get("name") if isinstance(space, dict) else None) or "",
    }


def _page_id(uri: str) -> str | None:
    value = uri.strip()
    if value.startswith("confluence://"):
        value = value[len("confluence://") :].strip("/")
    elif "pageId=" in value:
        match = _PAGE_LINK.search(value) or parse_qs(urlparse(value).query).get(
            "pageId"
        )
        if isinstance(match, list):
            value = match[0] if match else ""
        elif match is not None:
            value = match.group(1) if hasattr(match, "group") else str(match)
    return value if _PAGE_ID.match(value) else None


def _visible_text(raw_html: str) -> str:
    without_tags = _TAG.sub(" ", _NON_CONTENT.sub(" ", raw_html))
    return _WHITESPACE.sub(" ", html.unescape(without_tags)).strip()


def _headings(raw_html: str) -> list[str]:
    headings: list[str] = []
    for level, body in _HEADING.findall(raw_html):
        value = _visible_text(body)
        if value:
            headings.append(f"{'#' * int(level)} {value}")
    return headings


def _card(
    title: str,
    space_name: str,
    raw_html: str,
    source_url: str,
    children: list[dict[str, str]],
) -> str:
    lines = [f"# {title}", ""]
    if space_name:
        lines.append(f"- Space: {space_name}")
    lines.append(f"- Source: {source_url}")
    headings = _headings(raw_html)
    if headings:
        lines.extend(
            [
                "",
                "## Sections",
                *[f"- {heading.lstrip('#').strip()}" for heading in headings],
            ]
        )
    excerpt = _visible_text(raw_html)
    if excerpt:
        lines.extend(["", "## Excerpt", excerpt[:1600]])
    if children:
        lines.extend(
            ["", "## Child pages", *[f"- {child['title']}" for child in children]]
        )
    return "\n".join(lines).strip()


def _children_html(children: list[dict[str, str]]) -> str:
    items = "".join(
        f"<li>{html.escape(child['title'])} ({html.escape(child['id'])})</li>"
        for child in children
    )
    return f"<h2>Child pages</h2><ul>{items}</ul>"


__all__ = ["ConfluenceConnector", "ContentMode"]
