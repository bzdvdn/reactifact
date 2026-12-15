from __future__ import annotations

import asyncio

from reactifact.checkpoints import InMemoryKVBackend
from reactifact.recipes import MemoryStore, record_hash


def test_memory_metadata_export_import_and_record_hash() -> None:
    async def run() -> None:
        backend = InMemoryKVBackend()
        store = MemoryStore(backend, namespace="user:alice")
        record = await store.remember(
            "Alice prefers citations",
            key="tone",
            tags={"kind": "preference"},
            metadata={"source": "mnemora", "leaf_hash": "sha256:" + "b" * 64},
        )
        assert record.metadata["source"] == "mnemora"
        fingerprint = record_hash(record)

        exported = await store.export_namespace()
        assert len(exported) == 1
        assert record_hash(exported[0]) == fingerprint

        other_backend = InMemoryKVBackend()
        target = MemoryStore(other_backend, namespace="user:bob")
        assert await target.import_namespace(exported, dry_run=True) == 1
        assert await target.list() == []
        assert await target.import_namespace(exported) == 1
        imported = await target.get("tone")
        assert imported is not None
        assert imported.text == "Alice prefers citations"
        assert imported.tags == {"kind": "preference"}
        assert imported.metadata["source"] == "mnemora"
        assert record_hash(imported) == fingerprint

        # A touched timestamp does not change the content fingerprint.
        await target.put("tone", imported.value, text=imported.text)
        touched = await target.get("tone")
        assert touched is not None
        assert record_hash(touched) == fingerprint

    asyncio.run(run())
