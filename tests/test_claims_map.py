"""Documented claims link to existing implementation files and tests.

Scans the claim-to-test tables in docs and the contract-test list in
`docs/en/scheduler-semantics.md` for backticked test names and
`tests/...py::test_...` references, then verifies each exists in the suite.
A renamed test therefore breaks the docs claim on CI instead of silently
leaving a stale reference.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_FILES = sorted((ROOT / "tests").rglob("*.py"))
DOCS = [
    ROOT / "docs" / "en" / "claims.md",
    ROOT / "docs" / "en" / "scheduler-semantics.md",
    ROOT / "examples" / "support" / "README.md",
]
_TEST_DEF = re.compile(r"^def (test_\w+)\s*\(", re.MULTILINE)
_PATH_REF = re.compile(r"`(tests/[A-Za-z0-9_./-]+\.py)(?:::(test_\w+))?`")
_TEST_TOKEN = re.compile(r"`(test_\w+)`")


def _all_test_defs() -> dict[str, set[str]]:
    """test function name -> files that define it."""
    found: dict[str, set[str]] = {}
    for path in TEST_FILES:
        text = path.read_text(encoding="utf-8")
        for name in _TEST_DEF.findall(text):
            found.setdefault(name, set()).add(str(path.relative_to(ROOT)))
    return found


def test_documented_claims_reference_existing_tests_and_files() -> None:
    defs = _all_test_defs()
    problems: list[str] = []
    for doc in DOCS:
        text = doc.read_text(encoding="utf-8")
        relative_doc = doc.relative_to(ROOT)
        for path_token, test_name in _PATH_REF.findall(text):
            path = ROOT / path_token
            if not path.is_file():
                problems.append(f"{relative_doc}: missing file {path_token}")
                continue
            if test_name:
                defined = set(_TEST_DEF.findall(path.read_text(encoding="utf-8")))
                if test_name not in defined:
                    problems.append(
                        f"{relative_doc}: {path_token} has no test {test_name}"
                    )
        for name in _TEST_TOKEN.findall(text):
            if name not in defs:
                problems.append(f"{relative_doc}: no test named {name}")
    assert not problems, "\n".join(problems)


def test_claims_page_covers_core_promises() -> None:
    text = (ROOT / "docs" / "en" / "claims.md").read_text(encoding="utf-8")
    for promise in (
        "typed `Flow`",
        "`verify_run`",
        "provenance",
        "canonical-json-v1",
        "Replay drift",
        "public API",
    ):
        assert promise in text
    assert text.count("| `tests/") >= 10
