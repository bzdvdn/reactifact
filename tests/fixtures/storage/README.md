# Storage compatibility fixtures (reactifact 0.40.0)

These files were written by the released **0.40.0** tree (`5248b3f`) using only
the public APIs, and are loaded by `tests/test_storage_compat.py`. They pin the
on-disk formats that 1.0 continues to read and, where needed, migrate:

| Fixture | Format | What it pins |
| --- | --- | --- |
| `sessions_040.sqlite3` | `SQLiteKVBackend` / `SessionStore` | context `format_version: 2`, committed commit log + pending trigger queue, resumable next generation |
| `sessions_file_040/` | `FileKVBackend` / `SessionStore` | full-blob session JSON (same committed + pending state) |
| `checkpoint_040.sqlite3` | `SQLiteBackend` / `Context.save_checkpoint` | checkpoint table single-blob context payload |
| `checkpoint_040.json` | `FileBackend` / `Context.save_checkpoint` | checkpoint JSON file envelope |
| `archive_040.sqlite3` | `SqliteDocumentArchive` | `archived_documents` rows with the 0.40 `metadata` column |
| `ledger_040.sqlite3` | `SqliteJobLedger` | finished (`ok`) job with stored `IngestReport` stats and a queued active job |
| `traces_040.sqlite3` | `TraceStore` | a real run trace with one agent span and the 0.40 trace schema |

The fixture payloads reference the stable models in
`tests/_storage_models.py` (module `tests._storage_models`): `Question`,
`Answer` and `ANSWER_GROUP`.

Regenerate only when cutting a new release by running the same scenario against
the tagged release in a clean venv — do not edit the binaries by hand. The
tests copy every fixture to `tmp_path` before loading, mutating, or resuming it.

## Contract decisions

- **Future context payloads are rejected.** A checkpoint or session carrying a
  `format_version` newer than the reader supports raises `ValueError` telling the
  caller to upgrade reactifact (covered for both SQLite and file backends).
- **Older context payloads migrate in place.** The existing
  `tests/fixtures/context_v1.json` plus the migration tests in
  `tests/test_session_append.py` cover v1 → v2; 0.38 SQLite archive and trace
  schemas are covered by their own migration tests.
- **PostgreSQL is a supported backend tier, not a file fixture.** Postgres
  schemas are exercised live in CI's `postgres` job (`pgvector/pgvector:pg16`
  service container, `TEST_PG_DSN`) against `PostgreSQLKVBackend` sessions,
  `PostgresStore` traces/annotations, `PostgresDocumentArchive`,
  `PostgresJobLedger` and `PgVectorIndex`. Locally those tests skip when
  `TEST_PG_DSN` is unset; the default suite needs no external service.
