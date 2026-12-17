"""Artifact models for the workspaces example."""

from __future__ import annotations

from pydantic import BaseModel


class ResearchQuestion(BaseModel):
    """A user question seeded into the research workspace."""

    text: str
    session_id: str = ""


class ResearchReply(BaseModel):
    """The research workspace's answer artifact."""

    text: str


class WorkspaceCard(BaseModel):
    """A row on the landing page."""

    prefix: str
    workspace_id: str
    title: str
    blurb: str
