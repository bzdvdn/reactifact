"""Optional live Docker/Podman sandbox integration test.

Run with `TEST_SANDBOX_RUNTIME=docker` (or `podman`) and optionally
`TEST_SANDBOX_IMAGE=python:3.12-slim`.
"""

from __future__ import annotations

import asyncio
import os

import pytest
from reactifact.sandbox import DockerSandboxBackend, DockerSandboxPolicy

RUNTIME = os.environ.get("TEST_SANDBOX_RUNTIME")
IMAGE = os.environ.get("TEST_SANDBOX_IMAGE", "python:3.12-slim")

pytestmark = pytest.mark.skipif(
    not RUNTIME,
    reason="TEST_SANDBOX_RUNTIME is not set (live Docker/Podman sandbox test)",
)


def test_live_sandbox_isolation_timeout_and_cleanup() -> None:
    assert RUNTIME is not None

    async def scenario() -> None:
        backend = DockerSandboxBackend(
            runtime=RUNTIME,
            default_policy=DockerSandboxPolicy(image=IMAGE, timeout=60.0),
        )
        check = """\
import os, socket, sys
assert os.getuid() == 1000, os.getuid()
try:
    open('/etc/reactifact-live-write', 'w')
except OSError:
    root_read_only = True
else:
    root_read_only = False
sock = socket.socket()
sock.settimeout(0.5)
try:
    sock.connect(('1.1.1.1', 53))
except OSError:
    network_blocked = True
else:
    network_blocked = False
finally:
    sock.close()
print(f'uid={os.getuid()} ro={root_read_only} net_blocked={network_blocked}')
"""
        name = ""
        async with await backend.open() as box:
            name = box.id
            result = await box.run(["python", "-c", check], timeout=30.0)
            assert result.exit_code == 0, (result.stdout, result.stderr)
            assert "uid=1000 ro=True net_blocked=True" in result.stdout
            await box.write_file("/workspace/live.txt", "hello")
            assert await box.read_file("/workspace/live.txt") == b"hello"
        assert box.closed is True
        code, stdout, _ = await backend._run_cli(
            ["ps", "-a", "--filter", f"name={name}", "--format", "{{.Names}}"]
        )
        assert code == 0
        assert name not in stdout.decode("utf-8", "replace").splitlines()

        # A timed-out command is killed and its container is removed.
        box2 = await backend.open()
        timed = await box2.run(["sleep", "5"], timeout=0.2)
        assert timed.timed_out is True
        assert box2.closed is True
        code, stdout, _ = await backend._run_cli(
            ["ps", "-a", "--filter", f"name={box2.id}", "--format", "{{.Names}}"]
        )
        assert code == 0
        assert box2.id not in stdout.decode("utf-8", "replace").splitlines()

        # Excessive output is killed, flagged, and the container is removed.
        limited = DockerSandboxBackend(
            runtime=RUNTIME,
            default_policy=DockerSandboxPolicy(
                image=IMAGE, timeout=30.0, max_output_bytes=128
            ),
        )
        box3 = await limited.open()
        noisy = await box3.run(["python", "-c", "print('x' * 5000)"], timeout=20.0)
        assert noisy.output_limit_exceeded is True
        assert noisy.exit_code == 137
        assert box3.closed is True
        code, stdout, _ = await limited._run_cli(
            ["ps", "-a", "--filter", f"name={box3.id}", "--format", "{{.Names}}"]
        )
        assert code == 0
        assert box3.id not in stdout.decode("utf-8", "replace").splitlines()

    asyncio.run(scenario())
