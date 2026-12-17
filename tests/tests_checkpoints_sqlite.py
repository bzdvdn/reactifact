import asyncio
import os
import tempfile

from pydantic import BaseModel
from reactifact import Context
from reactifact.checkpoints import SQLiteBackend


class Doc(BaseModel):
    title: str
    content: str


def test_sqlite_checkpoint_roundtrip():
    asyncio.run(_test_sqlite_checkpoint_roundtrip())


async def _test_sqlite_checkpoint_roundtrip():
    ws = Context()
    doc = ws.create(Doc(title="Test", content="Hello"))
    ws.update(doc.id, Doc(title="Test", content="Updated"))

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "state.db")
        backend = SQLiteBackend(db_path)

        await ws.save_checkpoint(backend)

        # Load into a new Workspace
        ws2 = await Context.load_checkpoint(backend)
        await backend.aclose()

    # Verify that the artifact was restored
    assert len(ws2.list_artifacts(Doc)) == 1
    restored_doc = ws2.list_artifacts(Doc)[0]
    assert restored_doc.id == doc.id
    assert restored_doc.data.content == "Updated"
    versions = ws2.version_history(restored_doc.id)
    assert len(versions) == 2
    assert versions[0].data.content == "Hello"
