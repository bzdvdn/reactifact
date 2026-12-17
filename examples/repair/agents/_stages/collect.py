"""collect stage — extract facts; once complete, propose design options."""

from __future__ import annotations

from reactifact import Artifact, Injected, LLMProvider, Progress
from reactifact.flow.nodes import BaseNode

from ...models import ChatReply, Project, UserMsg
from ...services.facts import FACT_LABELS, REQUIRED_FACTS
from ...services.fast import fast_reply
from ...services.geometry import ensure_geometry
from ...services.images import ImageRenderSettings
from ..common import _extract_info, _reply
from ..design import _make_design_options


async def _collect_stage(
    user: Artifact[UserMsg],
    project: Artifact[Project] | None,
    progress: Progress,
    llm: LLMProvider | None,
    previews: Injected[ImageRenderSettings],
) -> (
    Project
    | Artifact[Project]
    | Artifact[ChatReply]
    | tuple[Artifact[Project], Artifact[ChatReply]]
    | None
):
    """Extracts facts; once all the required ones are present — designs and design_choice."""
    if project is None:
        return Project()
    data = project.data
    if data.stage != "collect":
        return None
    if user.id == data.handled_msg:
        return None
    progress("Думаю…")
    fast = fast_reply(user.data.text)
    if fast is not None:
        return (
            Artifact(
                data.model_copy(update={"handled_msg": user.id}),
                id=project.id,
            ),
            Artifact(_reply(user.id, fast), id=f"reply:{user.id}"),
        )

    info = ensure_geometry(
        await _extract_info(llm, progress, user.data.text, data.info)
    )
    missing = [f for f in REQUIRED_FACTS if getattr(info, f) is None]
    if missing:
        labeled = ", ".join(FACT_LABELS[f] for f in missing)
        return (
            Artifact(
                data.model_copy(update={"info": info, "handled_msg": user.id}),
                id=project.id,
            ),
            Artifact(
                _reply(user.id, f"Уточните, пожалуйста: {labeled}."),
                id=f"reply:{user.id}",
            ),
        )

    options = await _make_design_options(
        info, llm=llm, progress=progress, previews=previews
    )
    if options is None:
        return (
            Artifact(
                data.model_copy(update={"info": info, "handled_msg": user.id}),
                id=project.id,
            ),
            Artifact(
                _reply(
                    user.id,
                    "Не удалось подобрать варианты дизайна. Попробуйте ещё "
                    "раз или сформулируйте иначе (например, «предложи "
                    "варианты»).",
                ),
                id=f"reply:{user.id}",
            ),
        )
    previews_text = "\n".join(
        f"{i + 1}. {o.name} — {o.description}" for i, o in enumerate(options)
    )
    return (
        Artifact(
            data.model_copy(
                update={
                    "info": info,
                    "design_options": options,
                    "stage": "design_choice",
                    "handled_msg": user.id,
                }
            ),
            id=project.id,
        ),
        Artifact(
            _reply(
                user.id,
                f"Выберите вариант:\n{previews_text}",
                images=[o.preview for o in options if o.preview],
            ),
            id=f"reply:{user.id}",
        ),
    )


collect_stage = BaseNode.from_callable(_collect_stage, name="collect_stage")

__all__ = ["collect_stage"]
