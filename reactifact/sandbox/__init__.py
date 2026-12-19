"""Optional sandbox boundary for executing untrusted code/tools.

The package is backend-neutral: ``SandboxBackend`` opens a ``Sandbox`` session;
reactifact owns policy validation, lifecycle, tracing (``OperationRun`` kind
``sandbox``) and tool integration, while isolation is delegated to a concrete
backend (e.g. ``DockerSandboxBackend`` or a fake for tests). Core tools are
trusted in-process Python callables; use a sandbox for model-generated or
untrusted code. There is no fallback to in-process execution.
"""

from .docker import DockerSandbox, DockerSandboxBackend
from .errors import SandboxClosed, SandboxError, SandboxUnavailable
from .fake import FakeSandbox, FakeSandboxBackend
from .models import (
    DockerSandboxPolicy,
    E2BSandboxPolicy,
    SandboxPolicy,
    SandboxResult,
    normalize_command,
)
from .protocol import Sandbox, SandboxBackend
from .tool import SandboxTool, sandbox_resource

__all__ = [
    "DockerSandbox",
    "DockerSandboxBackend",
    "DockerSandboxPolicy",
    "E2BSandboxPolicy",
    "FakeSandbox",
    "FakeSandboxBackend",
    "Sandbox",
    "SandboxBackend",
    "SandboxClosed",
    "SandboxError",
    "SandboxPolicy",
    "SandboxResult",
    "SandboxTool",
    "SandboxUnavailable",
    "normalize_command",
    "sandbox_resource",
]
