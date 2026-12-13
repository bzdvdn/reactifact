"""Console repair assistant on CTXSPACE (a port of REPAIR_AI_CHAT).

The wiring lives in `examples/repair/assistant.py`; this file is only the
terminal loop.

Run:  .venv/bin/python examples/repair/chat.py

Keys are taken from .env (see examples/repair/.env.example):
  OPENROUTER_API_KEY / OPENROUTER_MODEL — chat via OpenRouter·DeepSeek.
Pipeline: collect → design_choice → plan → estimate → final_approval → assistant.
The estimate is deterministic from price.csv (no LLM and no embedders).
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):  # run as a script — add src to sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
from examples.repair.assistant import build_assistant, build_llm
from reactifact import SessionStore
from reactifact.checkpoints import SQLiteKVBackend

load_dotenv()

ROOT = Path(__file__).resolve().parent
SESSION_ID = "repair"


async def main() -> None:
    llm = build_llm()
    if llm is None:
        print("LLM не настроен: задайте OPENROUTER_API_KEY в .env.\n")

    # SQLite implements AppendBackend (snapshot + append-only commit log).
    sessions_dir = ROOT / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    store = SessionStore(SQLiteKVBackend(str(sessions_dir / "sessions.db")))
    chat = build_assistant(store=store, llm=llm)
    history = await chat.history(SESSION_ID)
    print("Ремонтный ассистент. Опишите комнату (тип, площадь, бюджет).\n")
    if history["messages"]:
        print("[Сессия восстановлена]\n")

    while True:
        try:
            text = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"exit", "quit"}:
            break
        if text.lower() == "new":
            await store.delete_session(SESSION_ID)
            print("Новая сессия.\n")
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

        if payload.get("waiting"):
            print("\n" + str(payload.get("reply", "")))
            print("Жду вашего ответа…")
            continue

        print("\n→", payload.get("reply", "(продолжаю…)"))
        images = payload.get("images") or []
        if images:
            print("Превью:")
            for image in images:
                print("  •", image)


if __name__ == "__main__":
    asyncio.run(main())
