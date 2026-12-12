from __future__ import annotations

from argparse import Namespace
from pathlib import Path

from reactifact.cli.knowledge import cmd_jobs, cmd_sync


def _write_registry(tmp_path: Path) -> None:
    (tmp_path / "kreg.py").write_text(
        "from reactifact.knowledge import IngestReport\n"
        "class Pipeline:\n"
        "    async def run(self, **kwargs):\n"
        '        return IngestReport(1, 2, source_id="docs")\n'
        "    async def aclose(self):\n"
        "        pass\n"
        'REGISTRY = {"docs": lambda: Pipeline()}\n',
        encoding="utf-8",
    )


def _sync_args(tmp_path: Path) -> Namespace:
    return Namespace(
        registry="kreg:REGISTRY",
        source=["docs"],
        incremental=True,
        full=False,
        state=str(tmp_path / "state.json"),
        jobs_db=str(tmp_path / "jobs.sqlite3"),
        dsn=None,
        no_ledger=False,
        worker="test",
        json=True,
        cron=None,
        tz=None,
    )


def test_cli_sync_records_a_job(tmp_path: Path, monkeypatch, capsys) -> None:
    _write_registry(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))

    assert cmd_sync(_sync_args(tmp_path)) == 0
    output = capsys.readouterr().out
    assert '"source_id": "docs"' in output

    jobs = Namespace(
        source=None,
        status=None,
        limit=10,
        jobs_db=str(tmp_path / "jobs.sqlite3"),
        dsn=None,
        json=True,
    )
    assert cmd_jobs(jobs) == 0
    assert "docs" in capsys.readouterr().out


def test_cli_reports_a_bad_registry(tmp_path: Path, capsys) -> None:
    args = _sync_args(tmp_path)
    args.registry = "no_such_module:REGISTRY"
    assert cmd_sync(args) == 2
    assert "error:" in capsys.readouterr().err
