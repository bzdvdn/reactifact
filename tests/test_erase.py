from __future__ import annotations

import json

import pytest
from pydantic import BaseModel
from reactifact import ArtifactConflict, Context, Patch
from reactifact.commit import Commit
from reactifact.patches import Create


class EraseSecret(BaseModel):
    text: str


def test_erase_removes_payload_history_and_snapshots() -> None:
    context = Context()
    secret = EraseSecret(text="s3cr3t-token")
    context.apply_commit(
        Commit(
            author="test",
            message="add secret",
            operations=[
                Create(secret, id="secret:1", artifact_id="secret:1"),
            ],
        )
    )
    assert context.get("secret:1") is not None
    assert context.version_history("secret:1")

    tombstone = context.erase("secret:1", reason="gdpr")
    assert tombstone is not None
    assert tombstone.artifact_id == "secret:1"
    assert tombstone.content_hash
    assert tombstone.reason == "gdpr"
    assert context.get("secret:1") is None
    assert context.version_history("secret:1") == []
    assert context.find_versions(tombstone.content_hash or "") == []

    snapshot = context.to_dict()
    serialized = json.dumps(snapshot)
    assert "s3cr3t-token" not in serialized
    assert "secret:1" in serialized  # the tombstone still records the identity

    restored = Context.from_dict(snapshot)
    assert restored.get("secret:1") is None
    assert restored.get("tombstone:secret:1") is not None

    assert context.erase("missing") is None

    # Erasing the same id again after recreation updates the same tombstone.
    context.create(EraseSecret(text="new-secret"), id="secret:1")
    second = context.erase("secret:1")
    assert second is not None
    assert context.get("tombstone:secret:1") is not None
    assert "new-secret" not in json.dumps(context.to_dict())


def test_apply_patch_commits_atomically() -> None:
    context = Context()
    patch = (
        Patch()
        .create(EraseSecret(text="one"), id="a:1")
        .create(EraseSecret(text="two"), id="a:2")
    )
    commit = context.apply_patch(patch, author="test", message="import")
    assert context.version == 1
    assert commit.author == "test"
    assert commit.id
    assert context.get("a:1") is not None
    assert context.get("a:2") is not None
    assert {write.artifact_id for write in commit.writes} == {"a:1", "a:2"}

    with pytest.raises(ValueError):
        context.apply_patch(Patch())

    # Optimistic conflict leaves state untouched (no partial commit).
    conflict = Patch().update("a:1", EraseSecret(text="changed"), expected_version=9)
    with pytest.raises(ArtifactConflict):
        context.apply_patch(conflict)
    assert context.version == 1
    after = context.get("a:1")
    assert after is not None
    assert after.data.text == "one"
