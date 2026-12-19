"""KV/checkpoint backend contracts beyond the session-store happy paths."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from reactifact.checkpoints import (
    AppendBackend,
    FileKVBackend,
    KVBackend,
    SQLiteBackend,
    SQLiteKVBackend,
)


def test_file_kv_backend_crud_and_atomic_create(tmp_path: Path) -> None:
    backend = FileKVBackend(str(tmp_path / "kv"))
    assert asyncio.run(backend.get("missing")) is None
    assert asyncio.run(backend.keys()) == []

    asyncio.run(backend.set("a/b", {"value": 1}))
    assert asyncio.run(backend.get("a/b")) == {"value": 1}
    assert asyncio.run(backend.keys()) == ["a/b"]

    assert asyncio.run(backend.set_if_absent("new", {"value": 2})) is True
    assert asyncio.run(backend.set_if_absent("new", {"value": 3})) is False
    assert asyncio.run(backend.get("new")) == {"value": 2}

    asyncio.run(backend.delete("new"))
    assert asyncio.run(backend.get("new")) is None
    asyncio.run(backend.delete("new"))  # idempotent
    assert asyncio.run(backend.keys()) == ["a/b"]


def test_sqlite_kv_backend_appends_entries_and_counts(tmp_path: Path) -> None:
    async def scenario() -> None:
        backend = SQLiteKVBackend(str(tmp_path / "kv.sqlite3"))
        try:
            await backend.set("s", {"v": 0})
            assert await backend.get("s") == {"v": 0}
            assert await backend.set_if_absent("s", {"v": 9}) is False
            assert await backend.set_if_absent("new", {"v": 1}) is True
            assert await backend.get("new") == {"v": 1}
            assert sorted(await backend.keys()) == ["new", "s"]

            await backend.append("s", {"commit": 1})
            await backend.append("s", {"commit": 2})
            assert await backend.entries("s") == [{"commit": 1}, {"commit": 2}]
            assert await backend.entry_count("s") == 2
            await backend.clear_entries("s")
            assert await backend.entries("s") == []
            assert await backend.entry_count("s") == 0

            await backend.delete("s")
            await backend.delete("new")
            assert await backend.get("s") is None
            assert await backend.keys() == []
        finally:
            await backend.aclose()

    asyncio.run(scenario())


def test_sqlite_checkpoint_backend_roundtrip_and_missing(tmp_path: Path) -> None:
    async def scenario() -> None:
        backend = SQLiteBackend(str(tmp_path / "checkpoint.sqlite3"))
        try:
            with pytest.raises(ValueError, match="Checkpoint not found"):
                await backend.load()
            await backend.save({"hello": "world"})
            assert await backend.load() == {"hello": "world"}
            await backend.save({"hello": "again"})
            assert await backend.load() == {"hello": "again"}
        finally:
            await backend.aclose()

    asyncio.run(scenario())


def test_kv_and_append_backend_default_fallbacks() -> None:
    class MemoryKV(KVBackend):
        def __init__(self) -> None:
            self.data: dict[str, dict[str, Any]] = {}

        async def set(self, key: str, data: dict[str, Any]) -> None:
            self.data[key] = data

        async def get(self, key: str) -> dict[str, Any] | None:
            return self.data.get(key)

        async def delete(self, key: str) -> None:
            self.data.pop(key, None)

        async def keys(self) -> list[str]:
            return list(self.data)

    class MemoryAppend(AppendBackend):
        def __init__(self) -> None:
            self.data: dict[str, dict[str, Any]] = {}
            self.log: dict[str, list[dict[str, Any]]] = {}

        async def set(self, key: str, data: dict[str, Any]) -> None:
            self.data[key] = data

        async def get(self, key: str) -> dict[str, Any] | None:
            return self.data.get(key)

        async def delete(self, key: str) -> None:
            self.data.pop(key, None)

        async def keys(self) -> list[str]:
            return list(self.data)

        async def append(self, key: str, entry: dict[str, Any]) -> None:
            self.log.setdefault(key, []).append(entry)

        async def entries(self, key: str) -> list[dict[str, Any]]:
            return list(self.log.get(key, []))

        async def clear_entries(self, key: str) -> None:
            self.log.pop(key, None)

    async def scenario() -> None:
        kv = MemoryKV()
        assert await kv.set_if_absent("k", {"a": 1}) is True
        assert await kv.set_if_absent("k", {"a": 2}) is False
        assert await kv.get("k") == {"a": 1}

        append = MemoryAppend()
        await append.append("k", {"x": 1})
        await append.append("k", {"x": 2})
        assert await append.entry_count("k") == 2

    asyncio.run(scenario())
