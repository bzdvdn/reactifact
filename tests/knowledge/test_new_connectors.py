from __future__ import annotations

import asyncio

import httpx
import pytest
from reactifact.knowledge import ConfluenceConnector, GitLabConnector, SourceError


def _gitlab_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["private-token"] == "secret"
        if request.url.path.endswith("/repository/tree"):
            if request.url.params.get("page") == "1":
                return httpx.Response(
                    200,
                    headers={"X-Next-Page": "2"},
                    json=[
                        {"id": "blob-a", "type": "blob", "path": "docs/a.md"},
                        {"id": "blob-b", "type": "blob", "path": "docs/b.txt"},
                        {"id": "blob-c", "type": "blob", "path": "docs/_sidebar.md"},
                        {"id": "blob-d", "type": "blob", "path": "docs/logo.png"},
                        {"id": "tree", "type": "tree", "path": "docs/sub"},
                    ],
                )
            return httpx.Response(
                200,
                json=[{"id": "blob-e", "type": "blob", "path": "docs/sub/c.md"}],
            )
        if request.url.path.endswith("/raw"):
            return httpx.Response(200, content=b"# GitLab page\n\nbody")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_gitlab_lists_blobs_and_fetches_raw_files() -> None:
    connector = GitLabConnector(
        "team/docs",
        api_base="https://gitlab.example/api/v4",
        ref="main",
        path="docs",
        token="secret",
        exclude_names=("_sidebar.md",),
        transport=_gitlab_transport(),
    )

    listing = asyncio.run(connector.list_documents())
    assert [meta.uri for meta in listing] == [
        "https://gitlab.example/team/docs/-/blob/main/docs/a.md",
        "https://gitlab.example/team/docs/-/blob/main/docs/b.txt",
        "https://gitlab.example/team/docs/-/blob/main/docs/sub/c.md",
    ]
    assert listing[0].fingerprint == "blob-a"
    assert listing[0].content_type == "text/markdown"

    uri = listing[0].uri
    documents = asyncio.run(connector.fetch(uris={uri}))
    assert len(documents) == 1
    assert documents[0].data == b"# GitLab page\n\nbody"
    assert documents[0].metadata["sourceUrl"] == uri


def test_gitlab_wraps_http_failures_as_source_errors() -> None:
    connector = GitLabConnector(
        "team/docs",
        api_base="https://gitlab.example/api/v4",
        transport=httpx.MockTransport(lambda request: httpx.Response(403)),
    )
    with pytest.raises(SourceError, match="403"):
        asyncio.run(connector.list_documents())


def _confluence_transport(full: bool = False) -> httpx.MockTransport:
    page = {
        "id": "1",
        "title": "Refund policy",
        "version": {"number": 7},
        "space": {"key": "DOCS", "name": "Docs"},
        "body": {"storage": {"value": "<h1>Window</h1><p>Refunds within 30 days.</p>"}},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer token"
        if request.url.path.endswith("/rest/api/content"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "1",
                            "title": "Refund policy",
                            "version": {"number": 7},
                            "space": {"key": "DOCS", "name": "Docs"},
                        },
                        {
                            "id": "2",
                            "title": "Private page",
                            "version": {"number": 1},
                            "space": {"key": "PRIVATE", "name": "Private"},
                        },
                    ]
                },
            )
        if request.url.path.endswith("/rest/api/content/1"):
            return httpx.Response(200, json=page)
        if request.url.path.endswith("/rest/api/content/2"):
            return httpx.Response(
                200,
                json={
                    "id": "2",
                    "title": "Private page",
                    "version": {"number": 1},
                    "space": {"key": "PRIVATE", "name": "Private"},
                    "body": {"storage": {"value": "<p>secret</p>"}},
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_confluence_lists_allowed_spaces_and_builds_cards() -> None:
    connector = ConfluenceConnector(
        "https://wiki.example/wiki",
        token="token",
        spaces=["DOCS"],
        transport=_confluence_transport(),
    )

    listing = asyncio.run(connector.list_documents())
    assert [meta.uri for meta in listing] == ["confluence://1"]
    assert listing[0].fingerprint == "7"
    assert listing[0].content_type == "text/markdown"

    documents = asyncio.run(connector.fetch(uris={"confluence://1"}))
    assert len(documents) == 1
    text = documents[0].data.decode()
    assert "# Refund policy" in text
    assert "Refunds within 30 days." in text
    assert "Window" in text
    assert documents[0].metadata["sourceUrl"].endswith("pageId=1")


def test_confluence_full_mode_returns_storage_html() -> None:
    connector = ConfluenceConnector(
        "https://wiki.example/wiki",
        token="token",
        page_ids=["1"],
        mode="full",
        transport=_confluence_transport(full=True),
    )

    documents = asyncio.run(connector.fetch(uris={"confluence://1"}))
    assert documents[0].content_type == "text/html"
    assert b"<h1>Window</h1>" in documents[0].data


def test_confluence_allowed_spaces_filters_explicit_page_ids() -> None:
    connector = ConfluenceConnector(
        "https://wiki.example/wiki",
        token="token",
        page_ids=["1", "2"],
        allowed_spaces=["DOCS"],
        transport=_confluence_transport(),
    )

    listing = asyncio.run(connector.list_documents())

    assert [meta.uri for meta in listing] == ["confluence://1"]


def _confluence_children_transport(
    storage: str, calls: list[str]
) -> httpx.MockTransport:
    page = {
        "id": "1",
        "title": "Refund policy",
        "version": {"number": 7},
        "space": {"key": "DOCS", "name": "Docs"},
        "body": {"storage": {"value": storage}},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/rest/api/content/1"):
            return httpx.Response(200, json=page)
        if request.url.path.endswith("/rest/api/content/1/child/page"):
            return httpx.Response(
                200, json={"results": [{"id": "2", "title": "Child"}]}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_confluence_include_children_auto_fetches_only_with_a_macro() -> None:
    with_macro = []
    connector = ConfluenceConnector(
        "https://wiki.example/wiki",
        token="token",
        page_ids=["1"],
        include_children="auto",
        transport=_confluence_children_transport(
            '<ac:structured-macro ac:name="children"/>', with_macro
        ),
    )
    documents = asyncio.run(connector.fetch(uris={"confluence://1"}))
    assert "Child pages" in documents[0].data.decode()
    assert any(path.endswith("/child/page") for path in with_macro)

    without_macro = []
    connector = ConfluenceConnector(
        "https://wiki.example/wiki",
        token="token",
        page_ids=["1"],
        include_children="auto",
        transport=_confluence_children_transport("<p>plain</p>", without_macro),
    )
    asyncio.run(connector.fetch(uris={"confluence://1"}))
    assert not any(path.endswith("/child/page") for path in without_macro)


def test_confluence_include_children_rejects_an_unknown_mode() -> None:
    with pytest.raises(ValueError, match="include_children"):
        ConfluenceConnector(
            "https://wiki.example/wiki",
            page_ids=["1"],
            include_children="always",  # type: ignore[arg-type]
        )


def test_confluence_requires_a_selector() -> None:
    with pytest.raises(ValueError, match="spaces=|page_ids="):
        ConfluenceConnector("https://wiki.example/wiki")


def _gitlab_group_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/groups/" in request.url.path and request.url.path.endswith("/projects"):
            return httpx.Response(
                200,
                json=[
                    {"path_with_namespace": "team/docs/alpha"},
                    {"path_with_namespace": "team/docs/skip-me"},
                ],
            )
        if request.url.path.endswith("/repository/tree"):
            project = "alpha" if "alpha" in request.url.path else "skip-me"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": f"blob-{project}-readme",
                        "type": "blob",
                        "path": "README.md",
                    },
                    {
                        "id": f"blob-{project}-values",
                        "type": "blob",
                        "path": "values.yaml",
                    },
                ],
            )
        if request.url.path.endswith("/raw"):
            return httpx.Response(200, content=b"# Group page")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_gitlab_group_traverses_projects_and_applies_globs() -> None:
    connector = GitLabConnector(
        group="team/docs",
        api_base="https://gitlab.example/api/v4",
        globs=["**/*.md"],
        project_exclude_globs=["team/docs/skip-me"],
        transport=_gitlab_group_transport(),
    )

    listing = asyncio.run(connector.list_documents())
    assert [meta.uri for meta in listing] == [
        "https://gitlab.example/team/docs/alpha/-/blob/main/README.md"
    ]
    assert listing[0].step_id == "team/docs/alpha::README.md"

    documents = asyncio.run(connector.fetch(uris={listing[0].uri}))
    assert documents[0].metadata["project"] == "team/docs/alpha"
    assert documents[0].metadata["path"] == "README.md"


def _gitlab_last_commit_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/repository/tree"):
            assert request.url.params.get("with_last_commit") == "true"
            assert request.url.params.get("recursive") is None
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "blob-a",
                        "type": "blob",
                        "path": "docs/a.md",
                        "last_commit": {"committed_date": "2026-12-10T10:00:00+00:00"},
                    }
                ],
            )
        if request.url.path.endswith("/raw"):
            return httpx.Response(200, content=b"# A")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_gitlab_last_commit_date_reaches_listing_and_metadata() -> None:
    connector = GitLabConnector(
        "team/docs",
        api_base="https://gitlab.example/api/v4",
        path="docs",
        include_last_commit=True,
        transport=_gitlab_last_commit_transport(),
    )

    listing = asyncio.run(connector.list_documents())
    assert listing[0].updated_at is not None
    assert listing[0].updated_at.isoformat() == "2026-12-10T10:00:00+00:00"

    documents = asyncio.run(connector.fetch(uris={listing[0].uri}))
    assert documents[0].metadata["updated_at"] == "2026-12-10T10:00:00+00:00"
    assert documents[0].metadata["last_commit_date"] == "2026-12-10T10:00:00+00:00"


def test_gitlab_last_commit_falls_back_to_the_commits_api() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/repository/tree"):
            if request.url.params.get("with_last_commit") == "true":
                return httpx.Response(400, json={"message": "unknown parameter"})
            return httpx.Response(
                200,
                json=[{"id": "blob-a", "type": "blob", "path": "docs/a.md"}],
            )
        if request.url.path.endswith("/repository/commits"):
            return httpx.Response(
                200,
                json=[{"committed_date": "2026-12-09T09:00:00+00:00"}],
            )
        return httpx.Response(404)

    connector = GitLabConnector(
        "team/docs",
        api_base="https://gitlab.example/api/v4",
        path="docs",
        include_last_commit=True,
        transport=httpx.MockTransport(handler),
    )

    listing = asyncio.run(connector.list_documents())
    assert listing[0].updated_at is not None
    assert listing[0].updated_at.isoformat() == "2026-12-09T09:00:00+00:00"
    assert any(path.endswith("/repository/commits") for path in calls)
