"""Entity and data kinds for this domain.

`StrEnum` is a `str`, so it drops straight into `kind=` and policy keys, while a
typo becomes an `AttributeError` at import instead of a silent
``[[PERSOn:…]]`` and a policy miss. Lowercase snake_case, singular.
"""

from __future__ import annotations

from enum import StrEnum


class Kind(StrEnum):
    PERSON = "person"
    EMAIL = "email"
    PHONE = "phone"
    #: Matches the `us_ssn` pattern name in `reactifact.redaction`.
    SSN = "us_ssn"
    #: Business dimensions the analysis needs — kept visible on purpose.
    DEPARTMENT = "department"
    PROJECT = "project"


__all__ = ["Kind"]
