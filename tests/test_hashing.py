from __future__ import annotations

from typing import ClassVar

import pytest
from pydantic import BaseModel
from reactifact import hashing
from reactifact.artifacts import artifact_content_hash
from reactifact.commit import Commit, compute_commit_id
from reactifact.patches import Create


class HashNote(BaseModel):
    TYPE_ID: ClassVar[str] = "test.hashing_note"
    text: str


def test_canonical_json_and_content_hash() -> None:
    assert hashing.canonical_json({"b": 1, "a": [2, 3]}) == '{"a":[2,3],"b":1}'
    assert hashing.canonical_json({"text": "привет"}) == '{"text":"привет"}'

    plain = hashing.content_hash({"a": 1})
    assert len(plain) == 64
    assert plain == hashing.sha256_hex('{"a":1}')
    assert artifact_content_hash(HashNote(text="x")) == hashing.content_hash(
        HashNote(text="x").model_dump(mode="json")
    )
    assert artifact_content_hash(HashNote(text="x")) == hashing.content_hash(
        {"text": "x"}
    )

    with pytest.raises(ValueError):
        hashing.canonical_json({"value": float("nan")})


def test_domain_hash_and_verification() -> None:
    digest = hashing.domain_hash("domain-a", {"a": 1})
    assert digest.startswith("sha256:")
    assert digest != hashing.domain_hash("domain-b", {"a": 1})
    assert digest != f"sha256:{hashing.content_hash({'a': 1})}"
    assert hashing.verify_domain_hash(digest, "domain-a", {"a": 1})
    assert not hashing.verify_domain_hash(digest, "domain-b", {"a": 1})
    assert not hashing.verify_domain_hash("sha256:" + "0" * 64, "domain-a", {"a": 1})


def test_commit_id_uses_the_shared_canonical_hash() -> None:
    commit = Commit(
        author="test",
        message="msg",
        operations=[Create(HashNote(text="x"), id="note:1", artifact_id="note:1")],
    )
    expected = hashing.content_hash(
        {
            "parents": [],
            "author": "test",
            "message": "msg",
            "operations": [op.to_dict() for op in commit.operations],
            "reads": [],
            "writes": [],
        }
    )
    assert compute_commit_id(commit) == expected
