"""Candidate assessment: fit to a criteria card, candidate-to-candidate comparison, grounded summary.

The core never calls a model. It builds a task for the model (rules, the expected JSON and the source texts)
and strictly checks the JSON that comes back: the structure, the exact set of criteria, every quote against
the source. The score is computed by the code (recruiter.core.scorecard), never taken from the model.
"""


class Rejected(ValueError):
    """The input or the model's answer cannot be used. `code` is stable for programs; `reasons` are short
    English lines the model can act on when it retries."""

    def __init__(self, code: str, reasons: list[str] | str):
        self.code = code
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__(f"{code}: " + "; ".join(self.reasons))
