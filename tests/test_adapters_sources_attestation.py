"""Source, warehouse and attestation adapter coverage."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
from reactifact.capture import (
    Attestation,
    HmacAttestationVerifier,
    HttpAttestationVerifier,
    InMemoryCaptureStore,
    PostgresWarehouseSource,
    SQLiteWarehouseSource,
    attestation_signing_payload,
    verify_attestation,
    verify_table_snapshot,
)
from reactifact.sources import JSONSource, SourceRef, SQLiteSource


def test_json_source_search_resolve_and_capture(tmp_path: Path) -> None:
    (tmp_path / "refund.json").write_text(
        json.dumps({"policy": "refund within 30 days", "amount": 30}),
        encoding="utf-8",
    )
    source = JSONSource(str(tmp_path), source_id="json-docs")
    refs = source.search("refund policy")
    assert refs and refs[0].locator == "refund.json"
    assert refs[0].metadata == {"structured": True}
    assert asyncio.run(source.asearch("refund"))[0].locator == "refund.json"
    ref = SourceRef(source_id=source.source_id, locator="refund.json")
    assert asyncio.run(source.resolve(ref)) == {
        "policy": "refund within 30 days",
        "amount": 30,
    }
    captured = asyncio.run(source.resolve_captured(ref))
    assert captured.complete is True
    assert captured.content_type == "application/json"
    assert captured.raw == (tmp_path / "refund.json").read_bytes()
    with pytest.raises(FileNotFoundError):
        asyncio.run(source.resolve(SourceRef(source_id="json-docs", locator="no.json")))


def test_sqlite_source_searches_and_resolves_rows(tmp_path: Path) -> None:
    db = tmp_path / "docs.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE docs (id TEXT PRIMARY KEY, title TEXT, body TEXT, tenant TEXT)"
    )
    conn.executemany(
        "INSERT INTO docs VALUES (?, ?, ?, ?)",
        [
            ("a", "Refunds", "refund within 30 days", "acme"),
            ("b", "Security", "rotate API keys", "acme"),
            ("c", "Other", "refund policy for beta", "other"),
        ],
    )
    conn.commit()
    conn.close()
    source = SQLiteSource(
        db,
        table="docs",
        locator_column="id",
        text_columns=("title", "body"),
        title_column="title",
        where="tenant = 'acme'",
    )
    refs = source.search("refund")
    assert [ref.locator for ref in refs] == ["a"]
    assert refs[0].title == "Refunds"
    ref = SourceRef(source_id=source.source_id, locator="b")
    assert asyncio.run(source.resolve(ref))["body"] == "rotate API keys"
    with pytest.raises(FileNotFoundError):
        asyncio.run(
            source.resolve(SourceRef(source_id=source.source_id, locator="missing"))
        )
    with pytest.raises(ValueError, match="simple identifier"):
        SQLiteSource(db, table="bad name", text_columns=("body",))
    with pytest.raises(ValueError, match="at least one text column"):
        SQLiteSource(db, table="docs")


def test_hmac_attestation_verifier_sign_rotate_and_reject() -> None:
    verifier = HmacAttestationVerifier(
        {"k1": "secret-one", "k2": b"secret-two"}, key_id="k1"
    )
    att = verifier.sign(
        attestor_id="auditor",
        subject_sha256="subject-1",
        nonce="n1",
        output_sha256="out-1",
    )
    assert att.algorithm == "hmac-sha256" and att.key_id == "k1"
    assert verify_attestation(att, "subject-1", verifier.verify)
    assert not verifier.verify(att, "other-subject")
    tampered = att.model_copy(update={"signature": "0" * 64})
    assert not verifier.verify(tampered, "subject-1")
    wrong_algorithm = att.model_copy(update={"algorithm": "rsa"})
    assert not verifier.verify(wrong_algorithm, "subject-1")
    rotated = verifier.sign(
        attestor_id="auditor", subject_sha256="subject-1", key_id="k2"
    )
    assert rotated.key_id == "k2" and verifier.verify(rotated, "subject-1")
    assert not HmacAttestationVerifier("other-secret").verify(att, "subject-1")
    assert not HmacAttestationVerifier({"k9": "x"}).verify(att, "subject-1")
    with pytest.raises(ValueError, match="unknown attestation key_id"):
        verifier.sign(
            attestor_id="auditor", subject_sha256="subject-1", key_id="missing"
        )
    with pytest.raises(ValueError, match="non-empty key"):
        HmacAttestationVerifier({})
    payload = attestation_signing_payload(att, "subject-1")
    assert payload == attestation_signing_payload(att, "subject-1")
    assert payload != attestation_signing_payload(att, "other-subject")
    expected = hmac.new(b"secret-one", payload, hashlib.sha256).hexdigest()
    assert att.signature == expected


def test_http_attestation_verifier_contract_and_fail_closed() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if request.url.path == "/ok":
            return httpx.Response(200, json={"valid": True})
        if request.url.path == "/no":
            return httpx.Response(200, json={"valid": False})
        if request.url.path == "/500":
            return httpx.Response(500)
        return httpx.Response(200, content=b"not-json")

    transport = httpx.MockTransport(handler)
    att = Attestation(attestor_id="a", subject_sha256="s", signature="sig")
    ok = HttpAttestationVerifier(
        "https://verify.test/ok", transport=transport, headers={"X-Key": "k"}
    )
    assert ok.verify(att, "s") is True
    assert calls[0]["subject_sha256"] == "s"
    assert calls[0]["attestation"]["attestor_id"] == "a"
    assert (
        HttpAttestationVerifier("https://verify.test/no", transport=transport).verify(
            att, "s"
        )
        is False
    )
    assert (
        HttpAttestationVerifier("https://verify.test/500", transport=transport).verify(
            att, "s"
        )
        is False
    )
    assert (
        HttpAttestationVerifier("https://verify.test/bad", transport=transport).verify(
            att, "s"
        )
        is False
    )
    with pytest.raises(ValueError, match="url"):
        HttpAttestationVerifier("")


def test_sqlite_warehouse_source_reads_rows_and_environment(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refunds (amount TEXT, currency TEXT, day TEXT)")
    conn.execute("INSERT INTO refunds VALUES ('10.00', 'USD', '2026-12-26')")
    conn.commit()
    conn.close()
    source = SQLiteWarehouseSource(db, source_id="warehouse:sales")

    async def scenario() -> Any:
        return await source.capture(
            table="refunds",
            query="SELECT amount, currency FROM refunds WHERE day = :day",
            params={"day": "2026-12-26"},
            capture_store=InMemoryCaptureStore(),
        )

    snapshot = asyncio.run(scenario())
    assert snapshot.warehouse == "sqlite"
    assert snapshot.row_count == 1 and snapshot.raw_archived
    assert snapshot.columns == ["amount", "currency"]
    assert snapshot.environment["engine"] == "sqlite"
    check = verify_table_snapshot(
        snapshot, rows=[{"amount": "10.00", "currency": "USD"}]
    )
    assert check.status == "match"


def test_postgres_warehouse_source_reads_snapshot_identity_via_fake_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeCursor:
        def __init__(self, rows: list[tuple[Any, ...]], columns: list[str]) -> None:
            self.rows = rows
            self.description = [types.SimpleNamespace(name=c) for c in columns]

        def fetchone(self) -> tuple[Any, ...] | None:
            return self.rows[0] if self.rows else None

        def fetchall(self) -> list[tuple[Any, ...]]:
            return list(self.rows)

    class FakeConnection:
        def __init__(self) -> None:
            self.read_only = False

        def execute(self, sql: str, args: Any = None) -> FakeCursor:
            if sql.startswith("SELECT txid_current_snapshot"):
                return FakeCursor([("snap-tx:1:2", "2026-12-26T00:00:00Z")], ["s", "t"])
            if sql.startswith("SELECT current_setting"):
                return FakeCursor([("16.2",)], ["v"])
            assert "SELECT amount" in sql and args == {"day": "2026-12-26"}
            return FakeCursor([("10.00", "USD")], ["amount", "currency"])

        def close(self) -> None:
            return None

    class FakePsycopg:
        Error = RuntimeError

        @staticmethod
        def connect(dsn: str) -> FakeConnection:
            assert dsn == "postgresql://test/db"
            return FakeConnection()

    fake = types.ModuleType("psycopg")
    fake.connect = FakePsycopg.connect  # type: ignore[attr-defined]
    fake.Error = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    source = PostgresWarehouseSource("postgresql://test/db")
    snapshot = asyncio.run(
        source.capture(
            table="refunds",
            query="SELECT amount, currency FROM refunds WHERE day = %(day)s",
            params={"day": "2026-12-26"},
        )
    )
    assert snapshot.snapshot_id == "snap-tx:1:2"
    assert snapshot.as_of == "2026-12-26T00:00:00Z"
    assert snapshot.environment == {
        "engine": "postgres",
        "engine_version": "16.2",
    }
    assert snapshot.row_count == 1
    assert snapshot.columns == ["amount", "currency"]
