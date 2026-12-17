"""Code-review agents: parse -> per-file review -> report."""

from reactifact.flow.legacy import Flow

from ..models import ChangedFile, FileReview, ReviewReport, ReviewRequest
from .parse import added_lines, parse_diff, split_diff
from .report import build_report, render_report
from .review import review_file

FLOW = Flow(
    name="code-review",
    allow_cycles=[ChangedFile, FileReview],
)
FLOW.node(parse_diff, on=ReviewRequest)
FLOW.node(review_file, on=ChangedFile)
FLOW.node(build_report, on=FileReview)
FLOW.start(parse_diff).finish(build_report)

__all__ = [
    "FLOW",
    "added_lines",
    "build_report",
    "parse_diff",
    "render_report",
    "review_file",
    "split_diff",
]
