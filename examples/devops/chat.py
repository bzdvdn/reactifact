"""Console devops assistant (k8s / GitLab / Ansible via LLM + tools).

The chat wiring (HITL resume, guardrails, memory dispatch) lives in
`examples/devops/assistant.py`; this file is only the terminal loop.

Run:  .venv/bin/python examples/devops/chat.py
Without OPENROUTER_API_KEY there is no LLM — agents honestly say «Could not reach a decision».
"""

import asyncio
import os
import sys
from pathlib import Path

if __package__ in (None, ""):  # running as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.devops.assistant import build_assistant, build_llm
from examples.devops.resources import build_resources
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


async def main() -> None:
    llm = build_llm()
    user = os.getenv("DEVOPS_USER", "admin1")
    if llm is None:
        print(
            "LLM is not configured — agents won't be able to answer. Set OPENROUTER_API_KEY."
        )

    store = SessionStore(FileKVBackend(str(ROOT / "sessions")))
    session_id = f"{user}:cli"
    chat = build_assistant(
        store=store,
        resources=lambda _ctx: build_resources(llm, user),
    )
    history = await chat.history(session_id)
    print(f"User: {user} · session: {session_id}")
    print("Session restored" if history["messages"] else "New session")
    print(
        "I'll help with k8s, GitLab, Ansible. For example: «why is the pod crashing?»\n"
    )

    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"exit", "quit"}:
            break
        if text.lower() == "new":
            await store.delete_session(session_id)
            print("New session.\n")
            continue
        if not text:
            continue

        payload: dict[str, object] = {}
        async for event in chat.stream(text, session_id=session_id):
            if event.kind == "status":
                print(f"   {event.message}")
            elif event.kind == "tool":
                print(f"   ⚙ {event.message}")
            elif event.kind == "message":
                payload = dict(event.payload or {})

        reply = str(payload.get("reply", "") or "(failed to assemble the answer)")
        print(f"\n{reply}\n")


if __name__ == "__main__":
    asyncio.run(main())
