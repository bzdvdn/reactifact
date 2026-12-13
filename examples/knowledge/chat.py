"""Console multi-source knowledge chat (a «reply from patches» demo).

The wiring lives in `examples/knowledge/assistant.py`; this file is only the
terminal loop.

Run:  .venv/bin/python examples/knowledge/chat.py
Without an LLM it works on deterministic fallbacks; for real generators:
  export OPENAI_BASE_URL=http://localhost:11434/v1 OPENAI_MODEL=qwen2.5:7b
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.knowledge.assistant import build_assistant, build_llm
from examples.knowledge.index import build_backend
from reactifact import SessionStore
from reactifact.checkpoints import FileKVBackend

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

SESSION_ID = "knowledge"


async def main() -> None:
    llm = build_llm()
    if llm is None:
        print("LLM not configured — demo runs on deterministic fallbacks.")
        print("For generation set OPENAI_BASE_URL / OPENAI_MODEL / OPENAI_API_KEY.\n")

    backend = build_backend()
    await backend.ensure_ready()
    store = SessionStore(FileKVBackend(str(ROOT / "sessions")))
    chat = build_assistant(store=store, llm=llm, backend=backend)
    history = await chat.history(SESSION_ID)
    print("Session restored\n" if history["messages"] else "New session\n")

    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"exit", "quit"}:
            break
        if text.lower() == "new":
            await store.delete_session(SESSION_ID)
            print("New session.\n")
            continue
        if not text:
            continue

        payload: dict[str, Any] = {}
        async for event in chat.stream(text, session_id=SESSION_ID):
            if event.kind == "status":
                print(f"   {event.message}")
            elif event.kind == "tool":
                print(f"   ⚙ {event.message}")
            elif event.kind == "message":
                payload = dict(event.payload or {})

        if payload.get("insufficient"):
            print("\n→", payload.get("reply"))
            continue
        print("\nAnswer:")
        print(payload.get("reply", "(failed to assemble an answer)"))
        sources = payload.get("sources") or []
        if sources:
            print("Sources:")
            for source in sources:
                print("  •", source)

    await backend.aclose()


if __name__ == "__main__":
    asyncio.run(main())
