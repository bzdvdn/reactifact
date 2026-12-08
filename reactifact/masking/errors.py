"""Masking errors: policy blocks and limits, never a sensitive value."""

from __future__ import annotations


class MaskingError(Exception):
    """A detector or vault cannot mask safely (a bug, not a policy decision)."""


class MaskBlocked(Exception):
    """The policy blocked a span before the request was sent.

    Deliberately carries no value: `kind` and `detector` are enough to route
    the error, and an exception message ends up in logs and traces.
    """

    def __init__(self, kind: str, detector: str, scope_hash: str = ""):
        self.kind = kind
        self.detector = detector
        self.scope_hash = scope_hash
        super().__init__(f"masking policy blocked {kind!r} (detector {detector!r})")


class MaskLimitExceeded(Exception):
    """A configured masking limit was reached; nothing was masked silently."""

    def __init__(self, what: str, limit: int):
        self.what = what
        self.limit = limit
        super().__init__(f"masking limit exceeded: {what} > {limit}")


__all__ = ["MaskBlocked", "MaskLimitExceeded", "MaskingError"]
