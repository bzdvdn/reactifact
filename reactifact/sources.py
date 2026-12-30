from __future__ import annotations

import asyncio
import csv
import hashlib
import html as _html
import io
import json
import re
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ._httpx import LoopBoundClient
from .capture import (
    ExtractorIdentity,
    ResolvedSource,
    canonical_content_bytes,
    package_version,
)


class SourceRef(BaseModel):
    """A reference to an external object that can be saved as an artifact.

    May be a search result: then score/title/excerpt are filled in
    (retrieval as a source capability, §8). Materialization is implemented
    through `Source.resolve`. `fragment` names a chunk/section inside
    `locator` and participates in `stable_id`, so several chunks of one
    document become distinct refs.
    """

    source_id: str
    locator: str
    fragment: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None
    title: str = ""
    excerpt: str = ""
    query_id: str = ""

    def stable_id(self) -> str:
        """Stable id of the referenced object (locator plus optional fragment)."""
        raw = f"{self.source_id}:{self.locator}"
        if self.fragment:
            raw = f"{raw}#{self.fragment}"
        return hashlib.sha1(raw.encode()).hexdigest()


class Source(ABC):
    """A query-time retrieval capability: search for refs, resolve them.

    Subclasses provide synchronous `search` (lexical/in-memory sources) and
    `resolve`; sources that need embeddings override the async `asearch`.
    """

    def __init__(self, source_id: str):
        self.source_id = source_id
        # Sorting hint for aggregating search: preferred sources
        # (e.g., vector RAG) are polled first, the rest fill in.
        self.preferred: bool = False

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Finds references to relevant content (by default — cannot do it).

        The agent must not know the search mechanics: vector/keywords/SQL/CQL
        — that is the source's choice (§8). Sources without search simply
        return an empty list and stay available via resolve.
        """
        return []

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Asynchronous search (embeddings, API). Default — synchronous `search`.

        Vector sources cannot compute the query embedding synchronously,
        so the aggregator (`ScoutSources`) uses `asearch`.
        """
        return self.search(query, limit)

    @abstractmethod
    async def resolve(self, ref: SourceRef) -> Any:
        """Resolves a reference into materialized data (e.g., text, structure)."""
        ...

    async def resolve_captured(self, ref: SourceRef) -> ResolvedSource:
        """Resolves a reference plus capture metadata for audit receipts.

        The default hashes a canonical representation of the returned content
        and marks the capture `PARTIAL` because it did not see the original
        source bytes. Sources that can expose raw bytes/revisions override this
        so `SourceCapture.raw_sha256` is the real source digest.
        """
        content = await self.resolve(ref)
        return ResolvedSource(
            content=content,
            raw=canonical_content_bytes(content),
            complete=False,
        )

    def capture_identity(self, ref: SourceRef) -> ExtractorIdentity:
        """Identity of the extraction step; override for custom parsers/models."""
        del ref
        return ExtractorIdentity(id=type(self).__name__, version=package_version())


def _token_overlap_score(text: str, query: str) -> float:
    """Core neutral keyword matcher (§67), without linguistic morphology.

    Exact term overlap (unicode alphanumeric words). Language normalization
    (stemming, synonyms) is the app's concern: its scorer is passed
    to `FileSystemSource(scorer=...)` or `CSVSource(scorer=...)`.
    """
    words = set(re.findall(r"\w{2,}", text.casefold()))
    query_terms = [
        t for t in re.findall(r"\w{2,}", query.casefold()) if not t.isdigit()
    ]
    if not query_terms:
        return 0.0
    hits = sum(1 for term in set(query_terms) if term in words)
    return hits / len(query_terms)


class FileSystemSource(Source):
    """Filesystem source with keyword search (deterministic path, §67).

    Search is pure lexical over .md/.txt content; no embedders.
    """

    def __init__(
        self,
        root: str,
        source_id: str = "filesystem",
        extensions: tuple[str, ...] = (".md", ".txt"),
        scorer: Callable[[str, str], float] | None = None,
    ):
        super().__init__(source_id=source_id)
        self.root = Path(root)
        self.extensions = extensions
        self.scorer = scorer or _token_overlap_score

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Rank matching files by the configured scorer."""
        if not self.root.exists():
            return []
        results: list[SourceRef] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix not in self.extensions:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            score = self.scorer(content, query)
            if score <= 0:
                continue
            locator = str(path.relative_to(self.root))
            excerpt = " ".join(content.split())[:200]
            results.append(
                SourceRef(
                    source_id=self.source_id,
                    locator=locator,
                    score=round(score, 3),
                    title=path.name,
                    excerpt=excerpt,
                )
            )
        results.sort(key=lambda r: r.score or 0.0, reverse=True)
        return results[:limit]

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Offloads the directory scan to a worker thread (§ reactifact.checkpoints
        has the same pattern): `search()` walks and reads every matching file
        under `root` synchronously, which would otherwise stall the runtime's
        event loop — and every other agent running concurrently with it — for
        as long as the scan takes."""
        return await asyncio.to_thread(self.search, query, limit)

    async def resolve(self, ref: SourceRef) -> str:
        """Read the referenced file as text."""
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"File not found: {full_path}")
        return await asyncio.to_thread(full_path.read_text, encoding="utf-8")

    async def resolve_captured(self, ref: SourceRef) -> ResolvedSource:
        """Read raw file bytes and pin their digest with the decoded text."""
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"File not found: {full_path}")
        data = await asyncio.to_thread(full_path.read_bytes)
        suffix = full_path.suffix.lower()
        content_type = (
            "text/markdown" if suffix in (".md", ".markdown") else "text/plain"
        )
        return ResolvedSource(
            content=data.decode("utf-8"),
            raw=data,
            content_type=content_type,
            complete=True,
        )


class CSVSource(Source):
    """CSV source: structured data, not text (§29).

    Search (`search`) is keywords over the file name, headers and first
    rows; `resolve` returns `{"columns": [...], "rows": [[...]]}` —
    the structure is preserved (schema + rows), the agent computes over it
    deterministically (§67). Refs are marked `metadata.structured` so the
    materializer knows: it is a table, not text (§64).

    Matching is exact term overlap by default (no stemming/plurals — see
    `_token_overlap_score`); pass `scorer=` (same signature as
    `FileSystemSource`) for language-aware matching, e.g. headers like
    `cost_usd` won't match a query for "costs" without one.
    """

    def __init__(
        self,
        root: str,
        source_id: str = "csv",
        extensions: tuple[str, ...] = (".csv",),
        scorer: Callable[[str, str], float] | None = None,
    ):
        super().__init__(source_id=source_id)
        self.root = Path(root)
        self.extensions = extensions
        self.scorer = scorer or _token_overlap_score

    @staticmethod
    def _parse(data: bytes) -> list[list[str]]:
        text = data.decode("utf-8")
        return [
            [(cell or "").strip() for cell in row]
            for row in csv.reader(io.StringIO(text))
        ]

    @staticmethod
    def _read(path: Path) -> list[list[str]]:
        return CSVSource._parse(path.read_bytes())

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Rank matching files by the configured scorer."""
        if not self.root.exists():
            return []
        results: list[SourceRef] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix not in self.extensions:
                continue
            try:
                rows = self._read(path)
            except (OSError, csv.Error):
                continue
            if not rows:
                continue
            header = rows[0]
            sample = rows[1 : 1 + _CSV_SEARCH_SAMPLE]
            flat = (
                " ".join(header)
                + " "
                + " ".join(" ".join(cell for cell in row) for row in sample)
            )
            score = self.scorer(f"{path.name} {flat}", query)
            if score <= 0:
                continue
            excerpt = " | ".join(sample[0]) if sample else " | ".join(header)
            results.append(
                SourceRef(
                    source_id=self.source_id,
                    locator=str(path.relative_to(self.root)),
                    metadata={"structured": True},
                    score=round(score, 3),
                    title=path.name,
                    excerpt=excerpt[:200],
                )
            )
        results.sort(key=lambda r: r.score or 0.0, reverse=True)
        return results[:limit]

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Offloads the directory scan to a worker thread — see
        `FileSystemSource.asearch` for why."""
        return await asyncio.to_thread(self.search, query, limit)

    async def resolve(self, ref: SourceRef) -> dict[str, Any]:
        """Return the referenced CSV as `{"columns": ..., "rows": ...}`."""
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"File not found: {full_path}")
        rows = await asyncio.to_thread(self._read, full_path)
        if not rows:
            return {"columns": [], "rows": []}
        return {"columns": rows[0], "rows": rows[1:]}

    async def resolve_captured(self, ref: SourceRef) -> ResolvedSource:
        """Return parsed rows plus the original CSV bytes' digest."""
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"File not found: {full_path}")
        data = await asyncio.to_thread(full_path.read_bytes)
        rows = self._parse(data)
        content = (
            {"columns": rows[0], "rows": rows[1:]}
            if rows
            else {"columns": [], "rows": []}
        )
        return ResolvedSource(
            content=content,
            raw=data,
            content_type="text/csv",
            complete=True,
        )


_CSV_SEARCH_SAMPLE = 5


def _html_to_text(html: str) -> str:
    """Strips scripts/styles/boilerplate/tags from an HTML document, then
    collapses whitespace into readable paragraphs.

    Best-effort and dependency-free (regex, not a DOM parser) — good enough
    for typical page markup, where real sites (Wikipedia, docs sites) use
    `<nav>`/`<header>`/`<footer>`/`<aside>` as flat, non-nested landmarks; a
    same-tag region nested inside itself may not fully strip. Without this,
    boilerplate ("Jump to content", cookie banners, site nav) can outrank
    real content in the naive `[:200]`-style offline fallback excerpt.
    """
    without_comments = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    without_boilerplate = re.sub(
        r"<(script|style|noscript|nav|header|footer|aside)[^>]*>.*?</\1>",
        " ",
        without_comments,
        flags=re.S | re.I,
    )
    without_tags = re.sub(r"<[^>]+>", " ", without_boilerplate)
    text = _html.unescape(without_tags)
    paragraphs = [p.strip() for p in re.split(r"\s*\n\s*", text) if p.strip()]
    return "\n".join(paragraphs).strip()


@dataclass(frozen=True)
class _CachedWebPage:
    title: str
    text: str
    raw: bytes = b""
    content_type: str = ""
    source_revision: str = ""


class JSONSource(Source):
    """Local JSON file source; search is keyword scoring over file contents.

    Mirrors `FileSystemSource`/`CSVSource`: `search()` scans JSON files under
    `root` (fan-out offloaded to a thread by `asearch`), `resolve()` returns
    the parsed JSON value, and `resolve_captured()` pins the original raw bytes
    with `application/json` content type.
    """

    def __init__(
        self,
        root: str,
        source_id: str = "json",
        extensions: tuple[str, ...] = (".json",),
        scorer: Callable[[str, str], float] | None = None,
    ):
        super().__init__(source_id=source_id)
        self.root = Path(root)
        self.extensions = extensions
        self.scorer = scorer or _token_overlap_score

    @staticmethod
    def _parse(data: bytes) -> Any:
        return json.loads(data.decode("utf-8"))

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        if not self.root.exists():
            return []
        results: list[SourceRef] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in self.extensions:
                continue
            try:
                parsed = self._parse(path.read_bytes())
            except (OSError, ValueError):
                continue
            text = json.dumps(parsed, ensure_ascii=False, default=str)
            score = self.scorer(text, query)
            if score <= 0:
                continue
            results.append(
                SourceRef(
                    source_id=self.source_id,
                    locator=str(path.relative_to(self.root)),
                    metadata={"structured": True},
                    score=round(score, 3),
                    title=path.name,
                    excerpt=text[:200],
                )
            )
        results.sort(key=lambda r: r.score or 0.0, reverse=True)
        return results[:limit]

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        return await asyncio.to_thread(self.search, query, limit)

    async def resolve(self, ref: SourceRef) -> Any:
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"JSON file not found: {full_path}")
        data = await asyncio.to_thread(full_path.read_bytes)
        return self._parse(data)

    async def resolve_captured(self, ref: SourceRef) -> ResolvedSource:
        full_path = self.root / ref.locator
        if not full_path.exists():
            raise FileNotFoundError(f"JSON file not found: {full_path}")
        data = await asyncio.to_thread(full_path.read_bytes)
        return ResolvedSource(
            content=self._parse(data),
            raw=data,
            content_type="application/json",
            complete=True,
        )


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _sql_identifier(name: str, *, kind: str = "identifier") -> str:
    if not isinstance(name, str) or not _IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"SQLite source {kind} must be a simple identifier: {name!r}")
    return f'"{name}"'


class SQLiteSource(Source):
    """SQLite table source: keyword search over configured text columns.

    The connection is opened per operation (and search offloaded to a worker
    thread via `asearch`), so one source can be shared across turns without
    holding a live connection. `resolve()` returns the matched row as a dict.
    `where` is trusted developer SQL (not user input); table/column names are
    validated as simple identifiers.
    """

    def __init__(
        self,
        database: str | Path,
        *,
        table: str,
        source_id: str = "sqlite",
        locator_column: str = "id",
        text_columns: tuple[str, ...] = (),
        title_column: str = "",
        where: str = "",
        scorer: Callable[[str, str], float] | None = None,
    ):
        super().__init__(source_id=source_id)
        if not text_columns:
            raise ValueError("SQLiteSource requires at least one text column")
        self.database = str(database)
        self.table = _sql_identifier(table, kind="table")
        self.locator_column = locator_column
        self.text_columns = tuple(text_columns)
        self.title_column = title_column
        self.where = where
        self.scorer = scorer or _token_overlap_score
        self._locator_q = _sql_identifier(locator_column, kind="column")
        self._text_q = tuple(
            _sql_identifier(column, kind="column") for column in self.text_columns
        )
        self._title_q = (
            _sql_identifier(title_column, kind="column") if title_column else ""
        )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        return connection

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        select_columns = [
            self._locator_q,
            *([self._title_q] if self._title_q else []),
            *self._text_q,
        ]
        sql = f"SELECT {', '.join(select_columns)} FROM {self.table}"
        if self.where:
            sql += f" WHERE {self.where}"
        connection = self._connect()
        try:
            rows = connection.execute(sql).fetchall()
        except sqlite3.Error:
            return []
        finally:
            connection.close()
        results: list[SourceRef] = []
        for row in rows:
            values = dict(row)
            locator_value = values.get(self.locator_column)
            if locator_value is None:
                continue
            text = " ".join(
                str(values.get(column) or "") for column in self.text_columns
            )
            score = self.scorer(text, query)
            if score <= 0:
                continue
            title = (
                str(values.get(self.title_column) or "")
                if self.title_column
                else str(locator_value)
            )
            results.append(
                SourceRef(
                    source_id=self.source_id,
                    locator=str(locator_value),
                    metadata={"structured": True},
                    score=round(score, 3),
                    title=title,
                    excerpt=" ".join(text.split())[:200],
                )
            )
        results.sort(key=lambda r: r.score or 0.0, reverse=True)
        return results[:limit]

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        return await asyncio.to_thread(self.search, query, limit)

    async def resolve(self, ref: SourceRef) -> dict[str, Any]:
        connection = self._connect()
        try:
            row = connection.execute(
                f"SELECT * FROM {self.table} WHERE {self._locator_q} = ? LIMIT 1",
                (ref.locator,),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            raise FileNotFoundError(
                f"SQLite row not found: {ref.locator!r} in {self.table}"
            )
        return dict(row)


class WebSource(Source):
    """HTTP source (web pages) with lazy fetching (§6, §32).

    Register URLs up front (`add_url`) — nothing is fetched until a search or
    resolve actually needs the page. `asearch` lazily fetches the registered
    pages, ranks them by keyword overlap, and returns `SourceRef`s whose
    `locator` is the URL. `resolve` downloads the page and returns its text.
    This keeps "go somewhere for the data" a Source capability, not core agent
    logic. `transport` is injectable for hermetic tests (MockTransport).
    """

    DEFAULT_UA = "reactifact-agent (+https://github.com/bzdvdn/reactifact)"

    def __init__(
        self,
        urls: list[str] | None = None,
        source_id: str = "web",
        timeout: float = 15.0,
        transport: Any | None = None,
        user_agent: str = DEFAULT_UA,
        max_concurrency: int = 8,
    ):
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        super().__init__(source_id=source_id)
        self.max_concurrency = max_concurrency
        self._fetch_loop: asyncio.AbstractEventLoop | None = None
        self._fetch_slots: asyncio.Semaphore | None = None
        self._urls: list[tuple[str, str]] = []
        self._cache: dict[str, _CachedWebPage] = {}
        self._timeout = timeout
        self._transport = transport
        self._headers = {"User-Agent": user_agent, "Accept": "text/html,*/*"}
        self._http = LoopBoundClient(self._build_client)
        if urls:
            for url in urls:
                self.add_url(url)

    def add_url(self, url: str, title: str = "") -> None:
        """Register a URL to consider; the page is fetched lazily."""
        if not any(u == url for u, _ in self._urls):
            self._urls.append((url, title))

    @property
    def urls(self) -> list[tuple[str, str]]:
        """Registered (url, title) pairs — never fetched by just listing them."""
        return list(self._urls)

    def _build_client(self) -> Any:
        import httpx

        return httpx.AsyncClient(
            timeout=self._timeout, transport=self._transport, headers=self._headers
        )

    def _get_client(self) -> Any:
        return self._http.get()

    async def aclose(self) -> None:
        """Close the HTTP client (if one was created) on the current loop."""
        await self._http.aclose()

    async def _fetch(self, url: str, title: str = "") -> _CachedWebPage:
        response = await self._get_client().get(url)
        response.raise_for_status()
        html_text = str(response.text)
        page_title = title
        if not page_title:
            match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.S | re.I)
            page_title = match.group(1).strip() if match else url
        headers = response.headers
        content_type = str(headers.get("content-type", "")).split(";", 1)[0].strip()
        revision = str(
            headers.get("etag") or headers.get("last-modified") or ""
        ).strip()
        return _CachedWebPage(
            title=page_title or url,
            text=_html_to_text(html_text),
            raw=bytes(response.content),
            content_type=content_type,
            source_revision=revision,
        )

    def _slots(self) -> asyncio.Semaphore:
        """The fetch semaphore for the running loop (recreated on loop change)."""
        loop = asyncio.get_running_loop()
        if self._fetch_slots is None or self._fetch_loop is not loop:
            self._fetch_slots = asyncio.Semaphore(self.max_concurrency)
            self._fetch_loop = loop
        return self._fetch_slots

    async def _ensure(self, url: str, title: str = "") -> _CachedWebPage:
        """Fetches and caches page text + raw bytes if not cached yet.

        Fetches are bounded by `max_concurrency`; the double check after
        acquiring a slot means concurrent `asearch` calls for the same URL
        fetch it once.
        """
        if url not in self._cache:
            async with self._slots():
                if url not in self._cache:
                    self._cache[url] = await self._fetch(url, title)
        return self._cache[url]

    def search(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Keyword search over already-cached pages (§8 keyword, run on demand).

        Pages that have not been fetched yet are invisible here — call
        `asearch` for a live pass over the registered URLs.
        """
        results: list[SourceRef] = []
        for url, title in self._urls:
            entry = self._cache.get(url)
            if entry is None:
                continue
            text = entry.text
            score = _token_overlap_score(text, query)
            if score <= 0:
                continue
            results.append(
                SourceRef(
                    source_id=self.source_id,
                    locator=url,
                    score=round(score, 3),
                    title=entry.title or title,
                    excerpt=text[:220],
                )
            )
        results.sort(key=lambda r: r.score or 0.0, reverse=True)
        return results[:limit]

    async def asearch(self, query: str, limit: int = 10) -> list[SourceRef]:
        """Lazily fetches all registered URLs, then ranks them by relevance."""
        if self._urls:
            await asyncio.gather(*(self._ensure(url, t) for url, t in self._urls))
        return self.search(query, limit)

    async def resolve(self, ref: SourceRef) -> str:
        """Return the fetched text of the referenced URL."""
        page = await self._ensure(ref.locator, ref.title)
        return page.text

    async def resolve_captured(self, ref: SourceRef) -> ResolvedSource:
        """Return cleaned text plus raw response bytes/revision for capture."""
        page = await self._ensure(ref.locator, ref.title)
        return ResolvedSource(
            content=page.text,
            raw=page.raw,
            content_type=page.content_type,
            source_revision=page.source_revision,
            complete=True,
        )
