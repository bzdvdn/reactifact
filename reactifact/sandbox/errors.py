"""Typed errors for optional sandbox execution."""

from __future__ import annotations


class SandboxError(RuntimeError):
    """Base error raised by sandbox backends."""


class SandboxUnavailable(SandboxError):
    """The configured sandbox backend cannot be reached or started."""


class SandboxClosed(SandboxError):
    """The sandbox session was already closed."""


__all__ = ["SandboxClosed", "SandboxError", "SandboxUnavailable"]
