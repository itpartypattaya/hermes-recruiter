"""Candidate assessment without a score: candidate-to-candidate comparison and a grounded summary.

The core never calls a model. It builds a task for the model (rules, the expected JSON and the source texts)
and strictly checks the JSON that comes back: the structure, every quote against the source. Neither tool scores
a candidate.
"""


class Rejected(ValueError):
    """The input or the model's answer cannot be used. `code` is stable for programs; `reasons` are short
    English lines the model can act on when it retries."""

    def __init__(self, code: str, reasons: list[str] | str):
        self.code = code
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__(f"{code}: " + "; ".join(self.reasons))
