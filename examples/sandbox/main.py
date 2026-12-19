"""Run a Python task in an isolated Docker/Podman sandbox.

python -m examples.sandbox.main
python -m examples.sandbox.main --runtime podman --image python:3.12-slim
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from reactifact.sandbox import (
    DockerSandboxBackend,
    DockerSandboxPolicy,
    SandboxError,
    SandboxUnavailable,
)
from reactifact.tracing import Tracer, TraceStore

from .models import CodeResult
from .pipeline import DEFAULT_TASK, run_task


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Python code in an isolated Docker/Podman sandbox."
    )
    parser.add_argument("--runtime", default="docker", help="docker or podman")
    parser.add_argument(
        "--image",
        default="python:3.12-slim",
        help="container image used by the sandbox",
    )
    parser.add_argument("--json", action="store_true", help="print the artifact JSON")
    args = parser.parse_args(argv)

    backend = DockerSandboxBackend(
        runtime=args.runtime,
        default_policy=DockerSandboxPolicy(image=args.image, timeout=30.0),
    )
    store = TraceStore(":memory:")
    try:
        try:
            result = run_task(
                DEFAULT_TASK,
                backend=backend,
                tracer=Tracer(store=store),
            )
        except SandboxUnavailable as exc:
            print(
                f"Sandbox unavailable: {exc}\n"
                "Start Docker/Podman (or pass --runtime) and ensure the image "
                f"({args.image!r}) can be pulled.",
                file=sys.stderr,
            )
            return 2
        except SandboxError as exc:
            print(f"Sandbox failed: {exc}", file=sys.stderr)
            return 1
        artifact = result.latest(CodeResult)
        if artifact is None:
            print("The flow produced no CodeResult.", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(artifact.data.model_dump(mode="json"), indent=2))
            return 0 if artifact.data.exit_code == 0 else 1
        print(f"task: {artifact.data.title}")
        print(f"exit_code: {artifact.data.exit_code}")
        print(f"stdout: {artifact.data.stdout.strip()}")
        if artifact.data.stderr.strip():
            print(f"stderr: {artifact.data.stderr.strip()}")
        if artifact.data.output is not None:
            print(f"output: {artifact.data.output}")
        items = asyncio.run(store.query())["items"]
        if items:
            trace = asyncio.run(store.get(items[0]["id"]))
            kinds = (
                sorted(
                    {
                        op.kind
                        for span in (trace.spans if trace is not None else ())
                        for op in span.operations
                    }
                )
                if trace is not None
                else []
            )
            if kinds:
                print("trace operations:", ", ".join(kinds))
        return 0 if artifact.data.exit_code == 0 else 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
