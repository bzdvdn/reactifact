"""Environment switches shared across the runtime."""

from __future__ import annotations

import os


def dev_mode() -> bool:
    """Whether development warnings are enabled.

    Opt in with `REACTIFACT_DEV=1` (or `REACTIFACT_ENV=dev`); production runs
    stay quiet.
    """
    raw = os.getenv("REACTIFACT_DEV")
    if raw is not None:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return os.getenv("REACTIFACT_ENV", "").strip().lower() in {
        "dev",
        "development",
        "local",
    }


__all__ = ["dev_mode"]
