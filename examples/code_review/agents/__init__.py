"""Code-review agents: parse -> per-file review -> report."""

from reactifact import Flow

from ..models import ChangedFile, FileReview, ReviewReport, ReviewRequest
from .parse import added_lines, parse_diff, split_diff
from .report import build_report, render_report
from .review import review_file

flow = Flow(name="code-review", allow_cycles=[ChangedFile, FileReview])
_request = flow.input(ReviewRequest)
_parsed = flow.node(
    parse_diff,
    inputs={"request": _request},
    name="parse_diff",
)
_reviewed = flow.node(
    review_file,
    inputs={"file": _parsed, "request": _request.readonly()},
    name="review_file",
)
_report = flow.node(
    build_report,
    inputs={"review": _reviewed, "reviews": _reviewed.readonly()},
    name="build_report",
)
flow.output(_report.case(ReviewReport))

#: The code-review flow (compatibility name used by the CLI and tests).
FLOW = flow

__all__ = [
    "FLOW",
    "added_lines",
    "build_report",
    "flow",
    "parse_diff",
    "render_report",
    "review_file",
    "split_diff",
]
