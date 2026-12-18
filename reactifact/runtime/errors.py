"""Typed resolution errors used by the native scheduler and Runtime."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


class MissingInputError(TypeError):
    """A required typed artifact parameter has no matching artifact yet."""

    def __init__(
        self,
        parameter: str,
        expected: list[str],
        available: Iterable[str],
        *,
        step_name: str = "",
    ) -> None:
        self.parameter = parameter
        self.expected = expected
        self.available = sorted(set(available))
        self.step_name = step_name
        self.producers: dict[str, set[str]] = {}
        super().__init__(self._render())

    def annotate(self, producers: Mapping[str, Iterable[str]]) -> MissingInputError:
        wanted = set(self.expected)
        self.producers = {
            name: set(producers.get(name, ())) for name in wanted if producers.get(name)
        }
        self.args = (self._render(),)
        return self

    def _render(self) -> str:
        expected = ", ".join(self.expected) or "any artifact"
        step = f" in step {self.step_name!r}" if self.step_name else ""
        message = (
            f"Missing input{step}: parameter {self.parameter!r} expects {expected}, "
            "but no such artifact exists yet."
        )
        if self.available:
            shown = ", ".join(self.available[:12])
            more = "…" if len(self.available) > 12 else ""
            message += f" Available types: {shown}{more}."
        if self.producers:
            produced = "; ".join(
                f"{name} by {', '.join(sorted(groups))}"
                for name, groups in sorted(self.producers.items())
            )
            message += f" Produced by: {produced}."
            message += (
                " Typed parameters missing from an explicit consumes are "
                "already added as read-only inputs; seed or produce this type, "
                "or add Consume(T) if this step should also wait for it."
            )
        else:
            message += (
                " No step in this runtime produces it: add a producer or seed "
                "the artifact before running."
            )
        return message


class MissingResourceError(LookupError):
    """A required typed resource parameter is not registered."""

    def __init__(
        self, parameter: str, expected: type[Any], *, step_name: str = ""
    ) -> None:
        self.parameter = parameter
        self.expected = expected
        self.step_name = step_name
        name = getattr(expected, "__name__", str(expected))
        where = f" in step {step_name!r}" if step_name else ""
        super().__init__(
            f"Missing resource{where}: parameter {parameter!r} expects {name}, "
            "but it is not registered on RuntimeResources. Register it "
            "(resources.register(...)), inject RuntimeResources and call "
            "require(...), or annotate the parameter as T | None for an "
            "optional dependency."
        )


__all__ = ["MissingInputError", "MissingResourceError"]
