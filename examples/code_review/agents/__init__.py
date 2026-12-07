"""Code-review agents: parse -> per-file review -> report."""

from reactifact import Group, Pipeline, StepReaction

from ..models import ChangedFile, FileReview, ReviewReport, ReviewRequest
from .parse import added_lines, parse_diff, split_diff
from .report import build_report, render_report
from .review import review_file

STEPS = [
    StepReaction(parse_diff, on=ReviewRequest),
    StepReaction(review_file, on=ChangedFile),
    StepReaction(build_report, on=FileReview),
]

#: The reusable definition: one agent, typed seed and answer.
PIPELINE = Pipeline(
    seed_type=ReviewRequest,
    answer_type=ReviewReport,
    name="code-review",
    allow_cycles=[ChangedFile, FileReview],
)
PIPELINE.on(
    [ReviewRequest, ChangedFile, FileReview],
    Group(steps=STEPS, name="review"),
)

__all__ = [
    "PIPELINE",
    "added_lines",
    "build_report",
    "parse_diff",
    "render_report",
    "review_file",
    "split_diff",
]
