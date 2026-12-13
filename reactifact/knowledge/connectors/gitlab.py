"""GitLab repository connector — read projects or a group subtree without a mirror."""

from __future__ import annotations

import asyncio
import fnmatch
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from ..errors import SourceError
from ..models import DocumentMeta, RawDocument
from ._util import content_type_for

_PAGE_SIZE = 100


@dataclass(frozen=True, slots=True)
class _Entry:
    project: str
    path: str
    uri: str
    fingerprint: str
    updated_at: datetime | None = None


class GitLabConnector:
    """A `ListingConnector` over one project or a whole GitLab group.

    The tree API gives a blob SHA per file, which is the incremental
    fingerprint; ``fetch(uris=...)`` reads raw file content at the configured
    ref. No local mirror is written: useful when Qdrant/Postgres is the
    runtime store and the repository remains the authoring source.

    Pass ``project=`` for one repository or ``group=`` to traverse its
    projects. ``globs``/``exclude_globs`` select files (``**`` follows the
    usual ``fnmatch`` rules; a leading ``**/`` also matches a root file);
    ``project_include_globs``/``project_exclude_globs`` narrow a group.
    ``uri`` is the human blob URL, so two projects with the same ``README.md``
    never collide.

    ``api_base`` is the full API root (``https://gitlab.com/api/v4``); a
    self-hosted GitLab usually needs ``https://git.example.com/api/v4``.
    """

    def __init__(
        self,
        project: str | None = None,
        *,
        group: str | None = None,
        api_base: str = "https://gitlab.com/api/v4",
        ref: str = "main",
        path: str = "",
        token: str | None = None,
        source_id: str | None = None,
        extensions: Sequence[str] = (".md", ".txt"),
        include_last_commit: bool = False,
        globs: Sequence[str] | None = None,
        exclude_globs: Sequence[str] | None = None,
        project_include_globs: Sequence[str] | None = None,
        project_exclude_globs: Sequence[str] | None = None,
        exclude_names: Sequence[str] = (),
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        verify: bool | str = True,
        max_concurrency: int = 8,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
        web_url: str | None = None,
    ) -> None:
        if not project and not group:
            raise ValueError("GitLabConnector needs project= or group=")
        self.project = project.strip() if project else None
        self.group = group.strip("/") if group else None
        self.api_base = api_base.rstrip("/")
        self.ref = ref
        self.path = path.strip("/")
        self.source_id = source_id or f"gitlab:{self.project or self.group}"
        self.extensions = tuple(extension.lower() for extension in extensions)
        self.include_last_commit = include_last_commit
        self.globs = tuple(globs) if globs else None
        self.exclude_globs = tuple(exclude_globs) if exclude_globs else None
        self.project_include_globs = (
            tuple(project_include_globs) if project_include_globs else None
        )
        self.project_exclude_globs = (
            tuple(project_exclude_globs) if project_exclude_globs else None
        )
        self.exclude_names = {name.lower() for name in exclude_names}
        self.timeout = timeout
        self.verify = verify
        self.max_concurrency = max(1, max_concurrency)
        self.transport = transport
        self._web_url = (web_url or _web_root(self.api_base)).rstrip("/")
        self._headers = {
            "User-Agent": "reactifact-knowledge/0.1",
            **dict(headers or {}),
        }
        if token:
            self._headers["PRIVATE-TOKEN"] = token
        self._client = client
        self._owns_client = client is None
        self._listed: list[DocumentMeta] | None = None
        self._entries_by_uri: dict[str, _Entry] = {}

    async def aclose(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def list_documents(self) -> list[DocumentMeta]:
        """List blobs in the selected projects with their current blob SHA."""
        if self._listed is not None:
            return self._listed
        entries = await self._entries()
        self._entries_by_uri = {entry.uri: entry for entry in entries}
        self._listed = [
            DocumentMeta(
                uri=entry.uri,
                step_id=f"{entry.project}::{entry.path}",
                fingerprint=entry.fingerprint,
                content_type=content_type_for(entry.path),
                updated_at=entry.updated_at,
            )
            for entry in entries
        ]
        return self._listed

    async def fetch(self, *, uris: set[str] | None = None) -> list[RawDocument]:
        """Fetch the requested blob URLs (or every selected blob)."""
        if self._listed is None:
            await self.list_documents()
        if uris is None:
            entries = list(self._entries_by_uri.values())
        else:
            entries = [
                self._entries_by_uri[uri]
                for uri in sorted(uris)
                if uri in self._entries_by_uri
            ]
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def one(entry: _Entry) -> RawDocument:
            async with semaphore:
                return await self._file(entry)

        return list(await asyncio.gather(*(one(entry) for entry in entries)))

    async def _projects(self) -> list[str]:
        if self.project:
            return [self.project]
        assert self.group is not None
        projects: list[str] = []
        page = 1
        while True:
            response = await self._request(
                "GET",
                f"{self._api}/groups/{_segment(self.group)}/projects",
                params={"per_page": _PAGE_SIZE, "page": page},
            )
            payload = response.json()
            if not isinstance(payload, list):
                raise SourceError("GitLab group projects response is not a JSON array")
            batch = [
                str(item["path_with_namespace"])
                for item in payload
                if isinstance(item, dict) and item.get("path_with_namespace")
            ]
            projects.extend(
                project for project in batch if self._project_wanted(project)
            )
            next_page = response.headers.get("x-next-page", "").strip()
            if next_page.isdigit():
                page = int(next_page)
                continue
            if len(payload) < _PAGE_SIZE:
                break
            page += 1
        return projects

    async def _tree_with_last_commit(
        self, project: str
    ) -> list[tuple[dict[str, object], datetime | None]]:
        """Blob entries plus their last commit date.

        GitLab's tree API exposes `last_commit` only when `with_last_commit` is
        used, and that flag cannot be combined with `recursive`, so directories
        are traversed breadth-first. Older self-hosted versions that reject the
        flag fall back to one commits request per file.
        """
        try:
            return await self._tree_with_last_commit_bfs(project)
        except SourceError as exc:
            if exc.status_code not in (400, 404):
                raise
            return await self._tree_with_commit_fallback(project)

    async def _tree_with_last_commit_bfs(
        self, project: str
    ) -> list[tuple[dict[str, object], datetime | None]]:
        queue = [self.path] if self.path else [""]
        found: list[tuple[dict[str, object], datetime | None]] = []
        while queue:
            directory = queue.pop(0)
            page = 1
            while True:
                params: dict[str, str | int] = {
                    "ref": self.ref,
                    "per_page": _PAGE_SIZE,
                    "page": page,
                    "with_last_commit": "true",
                }
                if directory:
                    params["path"] = directory
                response = await self._request(
                    "GET",
                    f"{self._api}/projects/{_segment(project)}/repository/tree",
                    params=params,
                )
                payload = response.json()
                if not isinstance(payload, list):
                    raise SourceError("GitLab tree response is not a JSON array")
                for item in payload:
                    if not isinstance(item, dict):
                        continue
                    path = str(item.get("path") or "")
                    if item.get("type") == "tree":
                        queue.append(path)
                    elif item.get("type") == "blob" and self._wanted(path):
                        found.append((item, _parse_last_commit(item)))
                next_page = response.headers.get("x-next-page", "").strip()
                if next_page.isdigit():
                    page = int(next_page)
                    continue
                if len(payload) < _PAGE_SIZE:
                    break
                page += 1
        return found

    async def _tree_with_commit_fallback(
        self, project: str
    ) -> list[tuple[dict[str, object], datetime | None]]:
        items = await self._tree(project)
        semaphore = asyncio.Semaphore(self.max_concurrency)

        async def one(
            item: dict[str, object],
        ) -> tuple[dict[str, object], datetime | None]:
            path = str(item.get("path") or "")
            async with semaphore:
                return item, await self._last_commit_date(project, path)

        return list(await asyncio.gather(*(one(item) for item in items)))

    async def _last_commit_date(self, project: str, path: str) -> datetime | None:
        try:
            response = await self._request(
                "GET",
                f"{self._api}/projects/{_segment(project)}/repository/commits",
                params={"path": path, "ref": self.ref, "per_page": 1},
            )
        except SourceError as exc:
            if exc.status_code == 404:
                return None
            raise
        payload = response.json()
        if not isinstance(payload, list) or not payload:
            return None
        first = payload[0]
        return (
            _parse_last_commit({"last_commit": first})
            if isinstance(first, dict)
            else None
        )

    async def _tree(self, project: str) -> list[dict[str, object]]:
        page = 1
        items: list[dict[str, object]] = []
        while True:
            params: dict[str, str | int] = {
                "ref": self.ref,
                "recursive": "true",
                "per_page": _PAGE_SIZE,
                "page": page,
            }
            if self.path:
                params["path"] = self.path
            response = await self._request(
                "GET",
                f"{self._api}/projects/{_segment(project)}/repository/tree",
                params=params,
            )
            payload = response.json()
            if not isinstance(payload, list):
                raise SourceError("GitLab tree response is not a JSON array")
            items.extend(
                item
                for item in payload
                if isinstance(item, dict)
                and item.get("type") == "blob"
                and self._wanted(str(item.get("path") or ""))
            )
            next_page = response.headers.get("x-next-page", "").strip()
            if next_page.isdigit():
                page = int(next_page)
                continue
            if len(payload) < _PAGE_SIZE:
                break
            page += 1
        return items

    async def _entries(self) -> list[_Entry]:
        entries: list[_Entry] = []
        for project in await self._projects():
            tree = (
                await self._tree_with_last_commit(project)
                if self.include_last_commit
                else [(item, None) for item in await self._tree(project)]
            )
            for item, updated_at in tree:
                path = str(item.get("path") or "")
                entries.append(
                    _Entry(
                        project=project,
                        path=path,
                        uri=self._uri(project, path),
                        fingerprint=str(item.get("id") or item.get("checksum") or path),
                        updated_at=updated_at,
                    )
                )
        return sorted(entries, key=lambda entry: entry.uri)

    async def _file(self, entry: _Entry) -> RawDocument:
        response = await self._request(
            "GET",
            f"{self._api}/projects/{_segment(entry.project)}"
            f"/repository/files/{quote(entry.path, safe='')}/raw",
            params={"ref": self.ref},
        )
        metadata: dict[str, object] = {
            "sourceUrl": entry.uri,
            "project": entry.project,
            "path": entry.path,
            "title": Path(entry.path).stem,
        }
        if entry.updated_at is not None:
            updated_at = entry.updated_at.isoformat()
            metadata["updated_at"] = updated_at
            metadata["last_commit_date"] = updated_at
        return RawDocument(
            step_id=f"{entry.project}::{entry.path}",
            uri=entry.uri,
            content_type=content_type_for(entry.path),
            data=response.content,
            metadata=metadata,
        )

    def _uri(self, project: str, path: str) -> str:
        return f"{self._web_url}/{project}/-/blob/{self.ref}/{path}"

    def _project_wanted(self, project: str) -> bool:
        if self.project_include_globs and not _matches_any(
            project, self.project_include_globs
        ):
            return False
        return not (
            self.project_exclude_globs
            and _matches_any(project, self.project_exclude_globs)
        )

    def _wanted(self, uri: str) -> bool:
        if self.exclude_names and Path(uri).name.lower() in self.exclude_names:
            return False
        if self.globs:
            return _matches_any(uri, self.globs) and not (
                self.exclude_globs and _matches_any(uri, self.exclude_globs)
            )
        if self.exclude_globs and _matches_any(uri, self.exclude_globs):
            return False
        return not self.extensions or uri.lower().endswith(self.extensions)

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
            raise SourceError(f"GitLab {method} {url} failed: {exc}") from exc
        if response.status_code >= 400:
            raise SourceError(
                f"GitLab {method} {url} returned {response.status_code}",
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
        return self.api_base


def _segment(value: str) -> str:
    return quote(value, safe="")


def _matches_any(path: str, globs: Sequence[str]) -> bool:
    return any(
        fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(f"/{path}", glob)
        for glob in globs
    )


def _web_root(api_base: str) -> str:
    parsed = urlparse(api_base)
    if not parsed.scheme or not parsed.netloc:
        return "https://gitlab.com"
    return f"{parsed.scheme}://{parsed.netloc}"


def _parse_last_commit(item: dict[str, object]) -> datetime | None:
    commit = item.get("last_commit")
    if not isinstance(commit, dict):
        return None
    value = commit.get("committed_date") or commit.get("created_at")
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = ["GitLabConnector"]
