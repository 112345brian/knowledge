"""What a build step reports: its `StepResult`, and the diagnostics it emits while it works.

Domain service ring: no I/O.

Output contract (tests/test_build_characterization.py pins today's text per step):

    * a warning raised while the step works goes to `Diagnostics.emit` at once, exactly where today's `print` is
      (so a step that fails later has still shown what it saw before failing);
    * everything printed after the step's last write (privacy-raised note, the `[step] ...` summary line, the
      indented detail lines) is `StepResult.lines`, in order; the caller prints them when the step returns.
"""

__arbor__ = {"ring": "domain_services"}

from dataclasses import dataclass
from typing import Mapping, Protocol, Tuple

class Diagnostics(Protocol):
    def emit(self, line: str) -> None:
        """One line of output, shown now (production: print; tests: collect)."""


@dataclass(frozen=True)
class StepResult:
    """What a step did. `lines` are the output lines in print order and contain exactly one summary line that
    starts with `[<step>] ` (the `[step] ...` line every step prints today); `counts` are the named tallies the
    lines are built from, so a lane can assert numbers without parsing text. `skipped` is True for a branch that
    returns before doing the step's work."""
    step: str
    lines: Tuple[str, ...]
    counts: Mapping[str, int]
    skipped: bool = False

    def __post_init__(self):
        headline = [ln for ln in self.lines if ln.startswith(f"[{self.step}] ")]
        if len(headline) != 1:
            raise ValueError(f"a StepResult for {self.step!r} needs exactly one '[{self.step}] ' line, got {len(headline)}")

    @property
    def headline(self) -> str:
        return next(ln for ln in self.lines if ln.startswith(f"[{self.step}] "))


class UnitOfWork(Protocol):
    def commit(self) -> None: ...
